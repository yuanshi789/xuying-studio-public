package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.project.ProjectService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.data.Offset.offset;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.nullable;
import static org.mockito.ArgumentMatchers.startsWith;
import static org.mockito.Mockito.inOrder;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class OutlineRetryAccountingStoreTests {
    private static final String LOCK_JOB = "SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE";
    private static final String GET_JOB = "SELECT * FROM afv_outline_job WHERE id=?";
    private static final String LOCK_PROJECT = "SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE";
    private static final String UPDATE = "UPDATE afv_outline_job SET status='queued',progress='等待后台处理',error=NULL,"
            + "mapping_json=?,payload_json=?,worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=?";
    private static final String ACTIVATE = "UPDATE afv_outline_workflow SET active_job_id=? WHERE project_id=?";
    private static final String AUTOMATIC_REVIEWS = "SELECT j.* FROM afv_outline_job j WHERE j.status='needs_review' ";
    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final PlatformTransactionManager transactions = mock(PlatformTransactionManager.class);
    private final ObjectMapper mapper = new ObjectMapper();
    private final ProjectService projects = mock(ProjectService.class);
    private final OutlineWorkflowStore store = new OutlineWorkflowStore(jdbc, new TransactionTemplate(transactions),
            mapper, projects, mock(OutlineWorkflowFiles.class));
    private OutlineJob observed;
    private final AtomicReference<OutlineJob> current = new AtomicReference<>();
    private final Map<String, Object> workflow = new HashMap<>();

    @BeforeEach
    void setup() {
        observed = OutlineCodexRetryAccountingTests.gptDeliveryFixture();
        current.set(observed);
        when(transactions.getTransaction(any())).thenAnswer(call -> new SimpleTransactionStatus());
        when(jdbc.query(eq(LOCK_JOB), anyJobMapper(), eq("job"))).thenAnswer(call -> List.of(current.get()));
        when(jdbc.query(eq(GET_JOB), anyJobMapper(), eq("job"))).thenAnswer(call -> List.of(current.get()));
        workflow.put("original_job_id", "job");
        when(jdbc.queryForMap(LOCK_PROJECT, 35L)).thenReturn(workflow);
        when(projects.canAccessProject(35L, 7L)).thenReturn(true);
        when(jdbc.update(eq(UPDATE), nullable(String.class), anyString(), eq("job"))).thenAnswer(call -> {
            OutlineJob old = current.get();
            JsonNode payload = mapper.readTree(call.getArgument(2, String.class));
            JsonNode mapping = call.getArgument(1) == null ? null : mapper.readTree(call.getArgument(1, String.class));
            current.set(new OutlineJob(old.id(), old.projectId(), old.userId(), old.kind(), "queued", "等待后台处理", null,
                    old.sourceJobId(), old.modelId(), payload, old.result(), mapping, old.fileUrl(), null, old.updatedAt()));
            return 1;
        });
    }

    @SuppressWarnings("unchecked")
    private RowMapper<OutlineJob> anyJobMapper() { return any(RowMapper.class); }

    private OutlineJob retry() {
        return store.retryWithProof(observed, OutlineCodexRetryAccountingTests.proof(observed), null,
                OutlineCodexRetryAccountingTests.NOW, 7L);
    }

    @Test
    void queuesSameJobAfterProofAndLocksAndAccountsElapsedBeforeRemovingExecution() {
        JsonNode oldPayload = observed.payload().deepCopy();
        OutlineJob queued = retry();
        assertThat(queued.id()).isEqualTo(observed.id());
        assertThat(queued.projectId()).isEqualTo(observed.projectId());
        assertThat(queued.status()).isEqualTo("queued");
        assertThat(queued.result()).isEqualTo(observed.result());
        assertThat(queued.mapping()).isEqualTo(observed.mapping());
        assertThat(queued.fileUrl()).isEqualTo(observed.fileUrl());
        assertThat(queued.payload().path("codexRevision").asInt()).isEqualTo(1);
        assertThat(queued.payload().has("codexExecution")).isFalse();
        assertThat(queued.payload().path("codexResumeFromRunId").asText()).isEqualTo(OutlineCodexRetryAccounting.runId(observed));
        assertThat(queued.payload().path("codexRuntimeElapsedBeforeSeconds").asDouble()).isEqualTo(801.272);
        assertThat(queued.payload().path(OutlineCodexRetryAccounting.HISTORY).get(0).path("priorResult")).isEqualTo(observed.result());
        assertThat(queued.payload().path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD)).isEqualTo(oldPayload.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD));
        assertThat(queued.payload().path("videos")).isEqualTo(oldPayload.path("videos"));
        assertThat(observed.payload()).isEqualTo(oldPayload);
        var ordered = inOrder(jdbc, projects);
        ordered.verify(jdbc).query(eq(LOCK_JOB), anyJobMapper(), eq("job"));
        ordered.verify(projects).canAccessProject(35L, 7L);
        ordered.verify(jdbc).queryForMap(LOCK_PROJECT, 35L);
        ordered.verify(jdbc).update(eq(UPDATE), nullable(String.class), anyString(), eq("job"));
        ordered.verify(jdbc).update(ACTIVATE, "job", 35L);
        verify(transactions).commit(any());
        verify(jdbc, never()).update(startsWith("INSERT"), any(Object[].class));
    }

    @Test
    void authenticatedPredecessorRepairAndNextRevisionCommitTogether() {
        observed = OutlineCodexRetryAccountingTests.withMissingPredecessor(OutlineCodexRetryAccountingTests.geminiFixture());
        current.set(observed);
        ObjectNode state = OutlineCodexRetryAccountingTests.proof(observed);
        OutlineCodexRetryAccountingTests.roles(state, OutlineCodexRetryAccounting.request(observed));
        OutlineJob queued = store.retryWithProof(observed, state, OutlineCodexRetryAccountingTests.predecessorProof(observed),
                OutlineCodexRetryAccountingTests.NOW, 7L);
        assertThat(queued.payload().path("codexRevision").asInt()).isEqualTo(7);
        assertThat(queued.payload().path("codexRuntimeElapsedBeforeSeconds").asDouble()).isCloseTo(2312.169844, offset(0.0000001));
        assertThat(queued.payload().path(OutlineCodexRetryAccounting.HISTORY)).hasSize(2);
        assertThat(queued.payload().path("codexFirstStartedAt").asText()).isEqualTo("2026-10-09T10:00:00+00:00");
        verify(jdbc, times(1)).update(eq(UPDATE), nullable(String.class), anyString(), eq("job"));
        verify(transactions).commit(any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"stopped", "needs_review"})
    void terminalRetryStatesRetainPartialContentAndAdvanceOneRevision(String status) {
        observed = OutlineCodexRetryAccountingTests.changed(observed, status, null, observed.payload());
        current.set(observed);
        ObjectNode state = OutlineCodexRetryAccountingTests.proof(observed).put("status", status);
        OutlineJob queued = store.retryWithProof(observed, state, null, OutlineCodexRetryAccountingTests.NOW, 7L);
        assertThat(queued.payload().path("codexRevision").asInt()).isEqualTo(1);
        assertThat(queued.result()).isEqualTo(observed.result());
        assertThat(queued.payload().path("lengthRevision").asInt()).isEqualTo(status.equals("needs_review") ? 1 : 0);
    }

    @Test
    void repeatHttpRequestDoesNotCountElapsedOrAdvanceRevisionTwice() {
        OutlineJob first = retry();
        JsonNode saved = first.payload().deepCopy();
        OutlineJob second = retry();
        assertThat(second).isEqualTo(first);
        assertThat(second.payload()).isEqualTo(saved);
        assertThat(second.payload().path(OutlineCodexRetryAccounting.HISTORY)).hasSize(1);
        verify(jdbc, times(1)).update(eq(UPDATE), nullable(String.class), anyString(), eq("job"));
        verify(jdbc, times(1)).update(ACTIVATE, "job", 35L);
    }

    @ParameterizedTest
    @ValueSource(strings = {"queued", "running", "completed"})
    void alreadyActiveOrCompletedJobsReturnCurrentStateWithoutReplayingOldProof(String status) {
        OutlineJob existing = OutlineCodexRetryAccountingTests.changed(observed, status, "new-worker", observed.payload());
        current.set(existing);
        assertThat(retry()).isEqualTo(existing);
        verify(jdbc, never()).update(anyString(), any(Object[].class));
        verify(jdbc, never()).queryForMap(LOCK_PROJECT, 35L);
        verify(transactions).commit(any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"status", "worker", "payload", "result", "mapping", "fileUrl", "error"})
    void staleHttpObservationCannotOverwriteAnyConcurrentTerminalChange(String field) {
        ObjectNode payload = observed.payload().deepCopy();
        if (field.equals("payload")) payload.put("concurrentChange", true);
        current.set(new OutlineJob(observed.id(), observed.projectId(), observed.userId(), observed.kind(),
                field.equals("status") ? "stopped" : observed.status(), observed.progress(),
                field.equals("error") ? "new-error" : observed.error(), observed.sourceJobId(), observed.modelId(), payload,
                field.equals("result") ? mapper.createObjectNode() : observed.result(),
                field.equals("mapping") ? mapper.createObjectNode() : observed.mapping(),
                field.equals("fileUrl") ? "/new.xlsx" : observed.fileUrl(), field.equals("worker") ? "new-worker" : null,
                observed.updatedAt()));
        assertThatThrownBy(this::retry).isInstanceOf(BusinessException.class).hasMessageContaining("核验期间发生变化");
        verify(jdbc, never()).update(anyString(), any(Object[].class));
        verify(transactions).rollback(any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"old-current", "other-active", "lost-access"})
    void rechecksProjectVersionActiveWorkAndActorAuthorizationUnderLock(String conflict) {
        if (conflict.equals("old-current")) workflow.put("original_job_id", "new-job");
        if (conflict.equals("other-active")) workflow.put("active_job_id", "other-job");
        if (conflict.equals("lost-access")) when(projects.canAccessProject(35L, 7L)).thenReturn(false);
        assertThatThrownBy(this::retry).isInstanceOf(BusinessException.class);
        verify(jdbc, never()).update(anyString(), any(Object[].class));
        verify(transactions).rollback(any());
    }

    @Test
    void invalidCurrentProofCannotRemoveExecutionOrWriteAnything() {
        ObjectNode state = OutlineCodexRetryAccountingTests.proof(observed).put("ownedProcessCount", 1);
        JsonNode original = observed.payload().deepCopy();
        assertThatThrownBy(() -> store.retryWithProof(observed, state, null, OutlineCodexRetryAccountingTests.NOW, 7L))
                .isInstanceOf(BusinessException.class);
        assertThat(current.get().payload()).isEqualTo(original);
        verify(jdbc, never()).update(anyString(), any(Object[].class));
        verify(transactions).rollback(any());
    }

    @Test
    void missingPredecessorProofCannotPartiallySaveCurrentAccounting() {
        observed = OutlineCodexRetryAccountingTests.withMissingPredecessor();
        current.set(observed);
        JsonNode original = observed.payload().deepCopy();
        assertThatThrownBy(this::retry).isInstanceOf(BusinessException.class);
        assertThat(current.get().payload()).isEqualTo(original);
        verify(jdbc, never()).update(anyString(), any(Object[].class));
        verify(transactions).rollback(any());
    }

    @Test
    void failedJobMutationDoesNotActivateProjectAndRollsBack() {
        when(jdbc.update(eq(UPDATE), nullable(String.class), anyString(), eq("job"))).thenReturn(0);
        assertThatThrownBy(this::retry).isInstanceOf(BusinessException.class);
        verify(jdbc, never()).update(ACTIVATE, "job", 35L);
        verify(transactions).rollback(any());
    }

    @Test
    void invalidAutomaticCandidateDoesNotBlockAValidLaterCandidate() throws Exception {
        OutlineJob valid = OutlineCodexRetryAccountingTests.changed(observed, "needs_review", null, observed.payload());
        ((ObjectNode) valid.payload().path("codexExecution").path("lastState")).put("status", "needs_review");
        ObjectNode badPayload = valid.payload().deepCopy();
        ObjectNode badRequest = (ObjectNode) badPayload.path("codexExecution").path("request");
        badRequest.put("jobId", "bad-job");
        ObjectNode badExecution = (ObjectNode) badPayload.path("codexExecution");
        badExecution.put("runId", OutlineCodexHashes.runId(badRequest));
        badExecution.set("lastState", OutlineCodexRetryAccountingTests.proof(badRequest, 20, "2026-10-09T12:00:00Z")
                .put("status", "needs_review").put("ownedProcessCount", 1));
        OutlineJob bad = new OutlineJob("bad-job", 36, valid.userId(), "original", "needs_review", "", null, null,
                valid.modelId(), badPayload, valid.result(), valid.mapping(), valid.fileUrl(), null, valid.updatedAt());
        current.set(valid);
        when(jdbc.query(startsWith(AUTOMATIC_REVIEWS), anyJobMapper())).thenReturn(List.of(bad, valid));
        when(jdbc.queryForMap(LOCK_PROJECT, 36L)).thenReturn(Map.of("original_job_id", "bad-job"));
        AtomicReference<JsonNode> saved = new AtomicReference<>();
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status='queued',progress=?"), any(Object[].class)))
                .thenAnswer(call -> {
                    assertThat(call.getArgument(4, String.class)).isEqualTo("job");
                    saved.set(mapper.readTree(call.getArgument(3, String.class)));
                    return 1;
                });
        assertThat(store.requeueAutomaticReviews()).isEqualTo(1);
        assertThat(saved.get()).isNotNull();
        assertThat(saved.get().path("codexRuntimeElapsedBeforeSeconds").asDouble()).isEqualTo(801.272);
        assertThat(saved.get().path("codexRevision").asInt()).isEqualTo(1);
        assertThat(saved.get().has("codexExecution")).isFalse();
        assertThat(saved.get().path("automaticReviewRetries").asInt()).isEqualTo(1);
        assertThat(saved.get().path(OutlineCodexRetryAccounting.HISTORY)).hasSize(1);
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='queued',progress=?"),
                anyString(), nullable(String.class), anyString(), eq("bad-job"));
        verify(jdbc, never()).update(ACTIVATE, "bad-job", 36L);
        verify(jdbc).update(ACTIVATE, "job", 35L);
        verify(transactions).commit(any());
        verify(transactions, never()).rollback(any());
    }
}
