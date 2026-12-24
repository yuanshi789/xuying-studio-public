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
import org.mockito.ArgumentCaptor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.LocalDateTime;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.ArgumentMatchers.nullable;
import static org.mockito.ArgumentMatchers.startsWith;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.inOrder;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class OutlineWorkflowStoreTests {
    private static final String LOCK_JOB = "SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE";
    private static final String GET_JOB = "SELECT * FROM afv_outline_job WHERE id=?";
    private static final String LOCK_PROJECT = "SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE";
    private static final String EXPIRED = "SELECT * FROM afv_outline_job WHERE status='running' AND lease_until<NOW(3) FOR UPDATE SKIP LOCKED";
    private static final String BUSY_KIND = "SELECT id FROM afv_outline_job WHERE kind=? AND status IN ('running','stopping') LIMIT 1";
    private static final String QUEUED_KIND = "SELECT * FROM afv_outline_job WHERE kind=? AND status='queued' AND JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.codexNativeVideoProfile.id')) IN ('original-native-gpt-delivery-source-flow-v1','replacement-native-canonical-hybrid-v1') ORDER BY created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED";
    private static final String AUTOMATIC_REVIEWS = "SELECT j.* FROM afv_outline_job j WHERE j.status='needs_review' "
            + "AND JSON_UNQUOTE(JSON_EXTRACT(j.payload_json,'$.executionEngine'))='codex-v1' "
            + "AND JSON_UNQUOTE(JSON_EXTRACT(j.payload_json,'$.codexNativeVideoProfile.id')) IN ('original-native-gpt-delivery-source-flow-v1','replacement-native-canonical-hybrid-v1') "
            + "AND EXISTS (SELECT 1 FROM afv_outline_workflow w WHERE w.project_id=j.project_id "
            + "AND (w.active_job_id IS NULL OR w.active_job_id=j.id) "
            + "AND ((j.kind='original' AND w.original_job_id=j.id) OR (j.kind='replacement' AND w.replacement_job_id=j.id)) "
            + "AND (j.source_job_id IS NULL OR j.source_job_id=w.original_job_id)) "
            + "ORDER BY j.updated_at,j.id LIMIT 8 FOR UPDATE SKIP LOCKED";
    private static final String AUTOMATIC_FAILURES = "SELECT j.* FROM afv_outline_job j WHERE j.status='failed' "
            + "AND JSON_UNQUOTE(JSON_EXTRACT(j.payload_json,'$.executionEngine'))='codex-v1' "
            + "AND EXISTS (SELECT 1 FROM afv_outline_workflow w WHERE w.project_id=j.project_id "
            + "AND (w.active_job_id IS NULL OR w.active_job_id=j.id) "
            + "AND ((j.kind='original' AND w.original_job_id=j.id) OR (j.kind='replacement' AND w.replacement_job_id=j.id)) "
            + "AND (j.source_job_id IS NULL OR j.source_job_id=w.original_job_id)) "
            + "ORDER BY j.updated_at,j.id LIMIT 8 FOR UPDATE SKIP LOCKED";
    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final PlatformTransactionManager manager = mock(PlatformTransactionManager.class);
    private final ObjectMapper mapper = new ObjectMapper();
    private final ProjectService projects = mock(ProjectService.class);
    private final OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
    private final OutlineWorkflowStore store = new OutlineWorkflowStore(jdbc, new TransactionTemplate(manager), mapper, projects, files);
    private final AtomicReference<OutlineJob> persisted = new AtomicReference<>();
    private final Map<String, Object> project = new HashMap<>();

    @BeforeEach
    void transactionAndCurrentRows() {
        when(manager.getTransaction(any())).thenAnswer(invocation -> new SimpleTransactionStatus());
        when(jdbc.query(eq(LOCK_JOB), anyJobMapper(), eq("job"))).thenAnswer(invocation -> List.of(persisted.get()));
        when(jdbc.query(eq(GET_JOB), anyJobMapper(), eq("job"))).thenAnswer(invocation -> List.of(persisted.get()));
        project.put("original_job_id", "job");
        when(jdbc.queryForMap(LOCK_PROJECT, 11L)).thenReturn(project);
        persisted.set(job("needs_review", mapper.createObjectNode().put("kind", "original"), "lease-token"));
    }

    @Test
    void unsupportedKindCannotClaimAnyTask() {
        assertThatThrownBy(() -> store.claim("unknown")).isInstanceOf(IllegalArgumentException.class);
        verify(manager, never()).getTransaction(any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"original", "replacement"})
    void runningOrStoppingOldWorkerOccupiesItsKindUntilRecoveryOrStopFinishes(String kind) {
        when(jdbc.queryForList(BUSY_KIND, String.class, kind)).thenReturn(List.of("old-worker-job"));

        assertThat(store.claim(kind)).isNull();

        verify(jdbc, never()).query(eq(QUEUED_KIND), anyJobMapper(), eq(kind));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='running'"), any(Object[].class));
        verify(manager).commit(any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"original", "replacement"})
    void freeKindClaimsItsOwnOldestQueuedJobAndIssuesANewLease(String kind) {
        OutlineJob base = persisted.get();
        currentNative((ObjectNode) base.payload(), kind);
        OutlineJob queued = new OutlineJob(base.id(), base.projectId(), base.userId(), kind, "queued", "", null,
                base.sourceJobId(), base.modelId(), base.payload(), base.result(), base.mapping(), base.fileUrl(), null, base.updatedAt());
        persisted.set(queued);
        when(jdbc.query(eq(QUEUED_KIND), anyJobMapper(), eq(kind))).thenReturn(List.of(queued));
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status='running'"), anyString(), eq("job")))
                .thenAnswer(call -> {
                    persisted.set(new OutlineJob(queued.id(), queued.projectId(), queued.userId(), kind, "running", "", null,
                            queued.sourceJobId(), queued.modelId(), queued.payload(), queued.result(), queued.mapping(), queued.fileUrl(),
                            call.getArgument(1), queued.updatedAt()));
                    return 1;
                });

        OutlineJob claimed = store.claim(kind);

        assertThat(claimed.kind()).isEqualTo(kind);
        assertThat(claimed.status()).isEqualTo("running");
        assertThat(claimed.workerToken()).matches("[a-f0-9]{32}");
        var order = inOrder(jdbc);
        order.verify(jdbc).queryForList(BUSY_KIND, String.class, kind);
        order.verify(jdbc).query(eq(QUEUED_KIND), anyJobMapper(), eq(kind));
        order.verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='running'"), eq(claimed.workerToken()), eq("job"));
        verify(manager).commit(any());
    }

    @Test
    void staleOrTamperedNativeCandidateCannotReceiveWorkerLease() {
        OutlineJob base = persisted.get();
        ObjectNode historical = mapper.createObjectNode().put("executionEngine", "codex-v1")
                .put("codexModel", "gpt-6.1-sol").put("codexEffort", "ultra");
        OutlineCodexNativeVideoProfile.freeze(historical, "original",
                OutlineCodexNativeVideoProfile.LEGACY_EVIDENCE_FLOW_PROFILE, "a".repeat(64));
        OutlineJob old = new OutlineJob(base.id(), base.projectId(), base.userId(), "original", "queued", "", null,
                null, base.modelId(), historical, base.result(), base.mapping(), base.fileUrl(), null, base.updatedAt());
        when(jdbc.query(eq(QUEUED_KIND), anyJobMapper(), eq("original"))).thenReturn(List.of(old));
        assertThat(store.claim("original")).isNull();
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='running'"), anyString(), anyString());
        assertThat(QUEUED_KIND).doesNotContain(OutlineCodexNativeVideoProfile.LEGACY_EVIDENCE_FLOW_PROFILE);
        assertThat(AUTOMATIC_REVIEWS).doesNotContain(OutlineCodexNativeVideoProfile.LEGACY_EVIDENCE_FLOW_PROFILE);
    }

    @Test
    void lengthRetryPreservesDraftRevisionAndAdvancesRepairRevisionOnlyOnce() throws Exception {
        OutlineJob original = persisted.get();
        stubQueueMutation();

        OutlineJob first = store.enqueue("job", List.of("failed", "needs_review"), null);
        OutlineJob second = store.enqueue("job", List.of("failed", "needs_review"), null);

        assertThat(first.status()).isEqualTo("queued");
        assertThat(first.payload().path("revision").asInt()).isEqualTo(4);
        assertThat(first.payload().path("lengthRevision").asInt()).isEqualTo(1);
        assertThat(second.payload().path("revision").asInt()).isEqualTo(4);
        assertThat(second.payload().path("lengthRevision").asInt()).isEqualTo(1);
        assertThat(original.payload().path("revision").asInt()).isEqualTo(4);
        ArgumentCaptor<String> savedPayload = ArgumentCaptor.forClass(String.class);
        verify(jdbc, times(1)).update(startsWith("UPDATE afv_outline_job SET status='queued'"),
                nullable(String.class), savedPayload.capture(), eq("job"));
        assertThat(mapper.readTree(savedPayload.getValue()).path("revision").asInt()).isEqualTo(4);
        assertThat(mapper.readTree(savedPayload.getValue()).path("lengthRevision").asInt()).isEqualTo(1);
        verify(jdbc, times(1)).queryForMap(LOCK_PROJECT, 11L);
        verify(manager, times(2)).commit(any());
        verify(manager, never()).rollback(any());
    }

    @Test
    void codexNeedsReviewIsAutomaticallyRequeuedAndMappingIsRecomputed() throws Exception {
        ObjectNode payload = OutlineCodexRetryAccountingTests.replacementFixture().payload().deepCopy();
        payload.put("codexRevision", 1);
        ObjectNode request = (ObjectNode) payload.path("codexExecution").path("request");
        request.put("revision", 1);
        String runId = OutlineCodexHashes.runId(request);
        ObjectNode execution = (ObjectNode) payload.path("codexExecution");
        execution.put("runId", runId);
        execution.set("lastState", OutlineCodexRetryAccountingTests.proof(request, 120.998,
                OutlineCodexRetryAccountingTests.START).put("status", "needs_review"));
        ObjectNode mapping = mapper.createObjectNode().put("kind", "mapping");
        mapping.putArray("rows").addObject().put("type", "rule").put("confidence", "ambiguous");
        OutlineJob replacement = new OutlineJob("job", 11, 7, "replacement", "needs_review", "", null,
                "original-job", 3L, payload, null, mapping, null, null, LocalDateTime.now());
        persisted.set(replacement);
        project.put("original_job_id", "original-job");
        project.put("replacement_job_id", "job");
        when(jdbc.query(eq(AUTOMATIC_REVIEWS), anyJobMapper())).thenReturn(List.of(replacement));
        AtomicReference<String> savedPayload = new AtomicReference<>();
        AtomicReference<Object> savedMapping = new AtomicReference<>();
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status='queued'"), any(Object[].class)))
                .thenAnswer(invocation -> {
                    savedMapping.set(invocation.getArgument(2));
                    savedPayload.set(invocation.getArgument(3));
                    return 1;
                });

        assertThat(store.requeueAutomaticReviews()).isEqualTo(1);

        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='queued'"), any(Object[].class));
        assertThat(savedMapping.get()).isNull();
        ObjectNode saved = (ObjectNode) mapper.readTree(savedPayload.get());
        assertThat(saved.path("automaticReviewRetries").asInt()).isEqualTo(1);
        assertThat(saved.path("codexRevision").asInt()).isEqualTo(2);
        assertThat(saved.has("codexExecution")).isFalse();
        assertThat(saved.path("codexResumeFromRunId").asText()).isEqualTo(runId);
        verify(jdbc).update("UPDATE afv_outline_workflow SET active_job_id=? WHERE project_id=?", "job", 11L);
        verify(manager).commit(any());
    }

    @Test
    void transientFailedNativeRunIsRequeuedWithTheSameLineageAndBoundedState() throws Exception {
        OutlineJob base = OutlineCodexRetryAccountingTests.gptDeliveryFixture();
        OutlineJob failed = new OutlineJob(base.id(), base.projectId(), base.userId(), base.kind(), "failed", base.progress(),
                "Codex 执行器请求未完成（HTTP 503），任务检查点已保留", base.sourceJobId(), base.modelId(), base.payload(),
                base.result(), base.mapping(), base.fileUrl(), null, base.updatedAt());
        persisted.set(failed);
        project.put("original_job_id", "job");
        project.put("active_job_id", null);
        when(jdbc.query(eq(AUTOMATIC_FAILURES), anyJobMapper())).thenReturn(List.of(failed));
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status='queued'"), anyString(), anyString(), eq("job")))
                .thenReturn(1);

        assertThat(store.requeueAutomaticFailures()).isEqualTo(1);

        ArgumentCaptor<String> persistedPayload = ArgumentCaptor.forClass(String.class);
        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='queued'"),
                eq("后台自动恢复第1/3次，已保存内容将继续处理"), persistedPayload.capture(), eq("job"));
        ObjectNode saved = (ObjectNode) mapper.readTree(persistedPayload.getValue());
        assertThat(saved.path("automaticFailureRecovery").path("attempts").asInt()).isEqualTo(1);
        assertThat(saved.path("automaticFailureRecovery").path("previousRunId").asText()).isNotBlank();
        assertThat(saved.path("codexResumeFromRunId").asText()).isEqualTo(base.payload().path("codexExecution").path("runId").asText());
        assertThat(saved.has("codexExecution")).isFalse();
        verify(jdbc).update("UPDATE afv_outline_workflow SET active_job_id=? WHERE project_id=?", "job", 11L);
        verify(manager).commit(any());
    }

    @Test
    void contentBlockedFailureIsNeverAutomaticallyRequeued() {
        OutlineJob base = OutlineCodexRetryAccountingTests.gptDeliveryFixture();
        OutlineJob failed = new OutlineJob(base.id(), base.projectId(), base.userId(), base.kind(), "failed", base.progress(),
                "PROVIDER_CONTENT_BLOCKED / PROHIBITED_CONTENT", base.sourceJobId(), base.modelId(), base.payload(),
                base.result(), base.mapping(), base.fileUrl(), null, base.updatedAt());
        persisted.set(failed);
        project.put("original_job_id", "job");
        when(jdbc.query(eq(AUTOMATIC_FAILURES), anyJobMapper())).thenReturn(List.of(failed));

        assertThat(store.requeueAutomaticFailures()).isZero();

        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='queued'"), any(Object[].class));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_workflow SET active_job_id=?"), any(Object[].class));
    }

    @Test
    void codexAutomaticReviewStopsAfterBoundedRetries() {
        ObjectNode payload = (ObjectNode) job("needs_review", null, "lease-token").payload();
        currentNative(payload, "original");
        payload.put("executionEngine", "codex-v1").put("automaticReviewRetries", 5);
        OutlineJob current = new OutlineJob("job", 11, 7, "original", "needs_review", "", null, null,
                3L, payload, null, null, null, "lease-token", LocalDateTime.now());
        persisted.set(current);
        project.put("active_job_id", "job");
        when(jdbc.query(eq(AUTOMATIC_REVIEWS), anyJobMapper())).thenReturn(List.of(current));
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status='failed'"), any(Object[].class)))
                .thenReturn(1);

        assertThat(store.requeueAutomaticReviews()).isEqualTo(1);

        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='failed'"),
                eq("自动修订未通过，可重新提交"),
                eq("自动修订已重试5次仍未通过，任务已停止；无需人工核对，请重新提交输入"), anyString(), eq("job"));
        verify(jdbc).update("UPDATE afv_outline_workflow SET active_job_id=NULL WHERE project_id=? AND active_job_id=?",
                11L, "job");
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='queued'"), any(Object[].class));
        verify(manager).commit(any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"other-active-job", "new-original-job"})
    void automaticReviewRechecksProjectOwnershipUnderLock(String concurrentChange) {
        OutlineJob pending = job("needs_review", null, null);
        currentNative((ObjectNode) pending.payload(), "original");
        ((ObjectNode) pending.payload()).put("executionEngine", "codex-v1");
        when(jdbc.query(eq(AUTOMATIC_REVIEWS), anyJobMapper())).thenReturn(List.of(pending));
        if (concurrentChange.equals("other-active-job")) project.put("active_job_id", concurrentChange);
        else project.put("original_job_id", concurrentChange);

        assertThat(store.requeueAutomaticReviews()).isZero();

        verify(jdbc, never()).update(anyString(), any(Object[].class));
    }

    @Test
    void pendingReviewStopIsPersistentAndCannotBeAutomaticallyReopened() {
        OutlineJob pending = job("needs_review", mapper.createObjectNode().put("saved", true), null);
        ((ObjectNode) pending.payload()).put("executionEngine", "codex-v1");
        pending.payload().withObject("/codexExecution").putObject("request").put("jobId", "job");
        persisted.set(pending);
        project.put("active_job_id", "job");
        when(jdbc.update(eq("UPDATE afv_outline_job SET status=?,progress=?,error=NULL,updated_at=NOW(3) WHERE id=?"),
                eq("stopped"), anyString(), eq("job"))).thenAnswer(invocation -> {
                    OutlineJob before = persisted.get();
                    persisted.set(new OutlineJob(before.id(), before.projectId(), before.userId(), before.kind(), "stopped",
                            invocation.getArgument(2), null, before.sourceJobId(), before.modelId(), before.payload(), before.result(),
                            before.mapping(), before.fileUrl(), null, before.updatedAt()));
                    return 1;
                });
        when(jdbc.query(eq(AUTOMATIC_REVIEWS), anyJobMapper())).thenAnswer(invocation ->
                persisted.get().status().equals("needs_review") ? List.of(persisted.get()) : List.of());

        OutlineJob stopped = store.stop("job");
        assertThat(stopped.status()).isEqualTo("stopped");
        assertThat(stopped.result()).isEqualTo(pending.result());
        assertThat(stopped.payload()).isEqualTo(pending.payload());
        assertThat(store.requeueAutomaticReviews()).isZero();
        verify(jdbc).update("UPDATE afv_outline_workflow SET active_job_id=NULL WHERE project_id=? AND active_job_id=?", 11L, "job");
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='queued'"), any(Object[].class));
    }

    @Test
    void interruptedJobWithoutCompletedResultRetainsCheckpointRevision() {
        persisted.set(job("failed", null, "lease-token"));
        stubQueueMutation();
        assertThat(store.enqueue("job", List.of("failed", "needs_review"), null).payload().path("revision").asInt()).isEqualTo(4);
        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='queued'"), nullable(String.class), anyString(), eq("job"));
    }

    @Test
    void interruptedLengthRetryRetainsItsRepairRevisionAndAlreadyCompletedCheckpoints() {
        OutlineJob interrupted = job("failed", mapper.createObjectNode().put("kind", "original"), "lease-token");
        ((ObjectNode) interrupted.payload()).put("lengthRevision", 2);
        persisted.set(interrupted);
        stubQueueMutation();

        OutlineJob queued = store.enqueue("job", List.of("failed", "needs_review"), null);

        assertThat(queued.payload().path("revision").asInt()).isEqualTo(4);
        assertThat(queued.payload().path("lengthRevision").asInt()).isEqualTo(2);
        assertThat(queued.result()).isEqualTo(interrupted.result());
    }

    @ParameterizedTest
    @ValueSource(strings = {"queued", "running", "completed"})
    void alreadyActiveOrCompletedJobDoesNotAdvanceRevisionOrWriteAgain(String status) {
        OutlineJob current = job(status, mapper.createObjectNode(), "lease-token");
        persisted.set(current);
        assertThat(store.enqueue("job", List.of("failed", "needs_review"), null)).isSameAs(current);
        verify(jdbc, never()).queryForMap(anyString(), any(Object[].class));
        verify(jdbc, never()).update(anyString(), any(Object[].class));
    }

    @Test
    void rejectsReplacementIfItsSourceVersionIsNoLongerCurrent() {
        OutlineJob old = persisted.get();
        persisted.set(new OutlineJob(old.id(), old.projectId(), old.userId(), "replacement", old.status(), old.progress(), old.error(),
                "source-old", old.modelId(), old.payload(), old.result(), old.mapping(), old.fileUrl(), old.workerToken(), old.updatedAt()));
        project.put("original_job_id", "source-new");
        project.put("replacement_job_id", "job");
        assertThatThrownBy(() -> store.enqueue("job", List.of("failed", "needs_review"), null))
                .isInstanceOf(BusinessException.class).hasMessageContaining("原稿版本已变化");
        verify(jdbc, never()).update(anyString(), any(Object[].class));
        verify(manager).rollback(any());
    }

    @Test
    void rejectsRetryOfNoncurrentJobAndOtherActiveProjectWork() {
        project.put("original_job_id", "new-job");
        assertThatThrownBy(() -> store.enqueue("job", List.of("failed", "needs_review"), null)).hasMessageContaining("当前版本");
        project.put("original_job_id", "job");
        project.put("active_job_id", "other-job");
        assertThatThrownBy(() -> store.enqueue("job", List.of("failed", "needs_review"), null)).hasMessageContaining("其他任务");
        verify(jdbc, never()).update(anyString(), any(Object[].class));
        verify(manager, times(2)).rollback(any());
    }

    @Test
    void staleWorkerCannotWriteProgressMappingOrFinishAndClearActivePointer() {
        OutlineJob stale = job("running", null, "old-token");
        JsonNode mapping = mapper.createObjectNode().put("kind", "mapping");
        assertThatThrownBy(() -> store.progress(stale, "继续处理")).hasMessageContaining("执行权已变更");
        assertThatThrownBy(() -> store.saveMapping(stale, mapping)).hasMessageContaining("执行权已变更");
        assertThatThrownBy(() -> store.finish(stale, "completed", null, mapper.createObjectNode(), mapping, "/media/result.xlsx"))
                .hasMessageContaining("执行权已变更");
        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET progress="), eq("继续处理"), eq("job"), eq("old-token"));
        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET mapping_json="), eq(mapping.toString()), eq("job"), eq("old-token"));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_workflow SET active_job_id=NULL"), any(Object[].class));
        verify(manager).rollback(any());
    }

    @Test
    void successfulFinishUsesLeaseTokenAndOnlyClearsItsOwnProjectPointer() {
        OutlineJob running = job("running", null, "current-token");
        JsonNode result = mapper.createObjectNode().put("kind", "original");
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status=?"), any(Object[].class))).thenReturn(1);
        store.finish(running, "completed", null, result, null, "/media/result.xlsx");
        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status=?"), eq("completed"), eq("已完成"),
                isNull(), eq(result.toString()), isNull(), eq("/media/result.xlsx"), eq("job"), eq("current-token"));
        verify(jdbc).update("UPDATE afv_outline_workflow SET active_job_id=NULL WHERE project_id=? AND active_job_id=?", 11L, "job");
        verify(manager).commit(any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"当前模型阶段超过时间预算", "任务达到时间预算，已保存完成阶段", "TURN_TIMEOUT", "模型请求超时"})
    void extractionTimeoutIsNotReportedAsAReplacementMappingProblem(String error) {
        assertFinishProgress(job("running", null, "current-token"), "needs_review", error, null, null,
                "原文提取超时，可重试");
    }

    @Test
    void extractionFailureWithoutDraftRetainsTheActualError() {
        assertFinishProgress(job("running", null, "current-token"), "failed", "视频读取失败", null, null,
                "原文提取失败，可重试");
    }

    @Test
    void unfinishedExtractionReviewDoesNotRequestReplacementRules() {
        assertFinishProgress(job("running", null, "current-token"), "needs_review", "字幕证据不足", null, null,
                "原文提取未完成，请查看问题后重试");
    }

    @Test
    void ambiguousReplacementMappingKeepsItsMappingReviewLabel() {
        ObjectNode mapping = mapper.createObjectNode().put("kind", "mapping");
        mapping.putArray("rows").addObject().put("type", "rule").put("confidence", "ambiguous");
        assertFinishProgress(replacementJob(), "needs_review", "替换表存在无法明确对应的规则，请核对集数后继续",
                null, mapping, "替换对应关系需要核对");
    }

    @Test
    void replacementRunnerFailureDoesNotBlameAnExistingAmbiguousMapping() {
        ObjectNode mapping = mapper.createObjectNode().put("kind", "mapping");
        mapping.putArray("rows").addObject().put("type", "rule").put("confidence", "ambiguous");
        assertFinishProgress(replacementJob(), "needs_review", "Codex 执行进程意外退出，可接续已保存会话",
                null, mapping, "替换处理未完成，请查看问题后重试");
    }

    @Test
    void replacementTimeoutIsReportedAsReplacementProcessing() {
        assertFinishProgress(replacementJob(), "needs_review", "当前模型阶段超过时间预算", null, null,
                "替换处理超时，可重试");
    }

    @Test
    void manuscriptReviewRetainsNotesAndDoesNotPromoteItsStatus() {
        ObjectNode result = mapper.createObjectNode().put("kind", "original");
        result.putArray("notes").add("人物归属仍需核对");
        String original = result.toString();
        assertFinishProgress(job("running", null, "current-token"), "needs_review", "人物归属仍需核对",
                result, null, "稿件内容需要审阅");
        assertThat(result.toString()).isEqualTo(original);
        assertThat(result.has("passed")).isFalse();
    }

    private void assertFinishProgress(OutlineJob running, String status, String error, JsonNode result, JsonNode mapping,
            String progress) {
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status=?"), any(Object[].class))).thenReturn(1);
        store.finish(running, status, error, result, mapping, null);
        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status=?"), eq(status), eq(progress), eq(error),
                eq(result == null ? null : result.toString()), eq(mapping == null ? null : mapping.toString()),
                isNull(), eq("job"), eq("current-token"));
        verify(jdbc).update("UPDATE afv_outline_workflow SET active_job_id=NULL WHERE project_id=? AND active_job_id=?", 11L, "job");
        verify(manager).commit(any());
    }

    private OutlineJob replacementJob() {
        OutlineJob source = job("running", null, "current-token");
        return new OutlineJob(source.id(), source.projectId(), source.userId(), "replacement", source.status(), source.progress(),
                source.error(), "original-job", source.modelId(), source.payload(), source.result(), source.mapping(),
                source.fileUrl(), source.workerToken(), source.updatedAt());
    }

    @Test
    void phaseCheckpointRequiresMatchingCurrentRunningLease() {
        OutlineJob stale = job("running", null, "old-token");
        persisted.set(job("running", null, "new-token"));
        assertThatThrownBy(() -> store.saveStep(stale, "original-1", "conversation", "completed", mapper.createObjectNode()))
                .hasMessageContaining("执行权已变更");
        persisted.set(job("completed", null, "old-token"));
        assertThatThrownBy(() -> store.saveStep(stale, "original-1", "conversation", "completed", mapper.createObjectNode()))
                .hasMessageContaining("执行权已变更");
        verify(jdbc, never()).update(startsWith("INSERT INTO afv_outline_step"), any(Object[].class));
        verify(manager, times(2)).rollback(any());
    }

    @Test
    void phaseCheckpointForCurrentLeaseIsSavedUnderJobLock() {
        OutlineJob running = job("running", null, "current-token");
        persisted.set(running);
        JsonNode result = mapper.createObjectNode().put("kind", "original");
        store.saveStep(running, "original-1", "conversation", "completed", result);
        verify(jdbc).query(eq(LOCK_JOB), anyJobMapper(), eq("job"));
        verify(jdbc).update(startsWith("INSERT INTO afv_outline_step"), eq("job"), eq("original-1"),
                eq("conversation"), eq("completed"), eq(result.toString()));
        verify(manager).commit(any());
    }

    @Test
    void newRunningStageRegistersTemporaryHistoryWithoutAuthorizingCleanup() {
        OutlineJob running = job("running", null, "current-token");
        persisted.set(running);
        store.saveStep(running, "stage", "new-conversation", "running", null);
        verify(jdbc).update(startsWith("INSERT IGNORE INTO afv_outline_agent_history_cleanup"),
                eq("new-conversation"), eq("job"), eq("stage"), eq(7L));
        verify(jdbc, never()).update(startsWith("INSERT IGNORE INTO afv_outline_agent_state_tombstone"), any(Object[].class));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_agent_history_cleanup"), any(Object[].class));
    }

    @Test
    void savedResultAndCleanupRequestCommitTogetherAfterCheckpointWrite() {
        OutlineJob running = job("running", null, "current-token");
        persisted.set(running);
        when(jdbc.query(eq("SELECT * FROM afv_outline_step WHERE job_id=? AND step_key=?"),
                anyStepMapper(), eq("job"), eq("stage")))
                .thenReturn(List.of(new OutlineWorkflowStore.Step("conversation", "running", null)));
        JsonNode result = mapper.createObjectNode().put("saved", true);
        store.saveStep(running, "stage", "conversation", "completed", result);
        var order = inOrder(jdbc, manager);
        order.verify(jdbc).update(startsWith("INSERT INTO afv_outline_step"), eq("job"), eq("stage"),
                eq("conversation"), eq("completed"), eq(result.toString()));
        order.verify(jdbc).update(startsWith("UPDATE afv_outline_agent_history_cleanup"), eq("conversation"));
        order.verify(manager).commit(any());
        verify(jdbc, never()).update(startsWith("INSERT IGNORE INTO afv_outline_agent_history_cleanup"), any(Object[].class));
    }

    @Test
    void checkpointFailureRollsBackWithoutReleasingHistory() {
        OutlineJob running = job("running", null, "current-token");
        persisted.set(running);
        when(jdbc.update(startsWith("INSERT INTO afv_outline_step"), any(Object[].class)))
                .thenThrow(new IllegalStateException("database write failed"));
        assertThatThrownBy(() -> store.saveStep(running, "stage", "conversation", "completed", mapper.createObjectNode()))
                .hasMessageContaining("database write failed");
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_agent_history_cleanup"), any(Object[].class));
        verify(manager).rollback(any());
        verify(manager, never()).commit(any());
    }

    @Test
    void resumedExistingStageDoesNotOptOldHistoryIntoCleanup() {
        OutlineJob running = job("running", null, "current-token");
        persisted.set(running);
        when(jdbc.query(eq("SELECT * FROM afv_outline_step WHERE job_id=? AND step_key=?"),
                anyStepMapper(), eq("job"), eq("stage")))
                .thenReturn(List.of(new OutlineWorkflowStore.Step("existing", "running", null)));
        store.saveStep(running, "stage", "existing", "running", null);
        verify(jdbc, never()).update(startsWith("INSERT IGNORE INTO afv_outline_agent_history_cleanup"), any(Object[].class));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_agent_history_cleanup"), any(Object[].class));
    }

    @Test
    void replacedFailedConversationCanBeCleanedWithoutDiscardingItsNewAttempt() {
        OutlineJob running = job("running", null, "current-token");
        persisted.set(running);
        when(jdbc.query(eq("SELECT * FROM afv_outline_step WHERE job_id=? AND step_key=?"),
                anyStepMapper(), eq("job"), eq("stage")))
                .thenReturn(List.of(new OutlineWorkflowStore.Step("old", "failed", null)));
        store.saveStep(running, "stage", "new", "running", null);
        verify(jdbc).update(startsWith("UPDATE afv_outline_agent_history_cleanup"), eq("old"));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_agent_history_cleanup"), eq("new"));
        verify(jdbc).update(startsWith("INSERT IGNORE INTO afv_outline_agent_history_cleanup"),
                eq("new"), eq("job"), eq("stage"), eq(7L));
        verify(manager).commit(any());
    }

    @Test
    void heartbeatReportsLostLeaseInsteadOfPretendingItWasRenewed() {
        OutlineJob stale = job("running", null, "old-token");
        assertThat(store.heartbeat(stale)).isFalse();
        verify(jdbc).update("UPDATE afv_outline_job SET lease_until=DATE_ADD(NOW(3),INTERVAL 120 SECOND) WHERE id=? AND status='running' AND worker_token=?",
                "job", "old-token");
    }

    @Test
    void expiredCurrentJobAutomaticallyQueuesWithInputsAndRevisionsPreserved() throws Exception {
        OutlineJob expired = job("running", mapper.createObjectNode().put("saved", true), "expired-lease");
        currentNative((ObjectNode) expired.payload(), "original");
        JsonNode before = expired.payload().deepCopy();
        when(jdbc.query(eq(EXPIRED), anyJobMapper())).thenReturn(List.of(expired));
        project.put("active_job_id", "job");

        store.recoverExpired();

        ArgumentCaptor<String> payload = ArgumentCaptor.forClass(String.class);
        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='queued'"), eq("后台中断，正在自动接续（第1/3次）"),
                payload.capture(), eq("job"), eq("expired-lease"));
        ObjectNode saved = (ObjectNode) mapper.readTree(payload.getValue());
        assertThat(saved.remove("automaticRecoveries").asInt()).isEqualTo(1);
        assertThat(saved).isEqualTo(before);
        assertThat(expired.payload()).isEqualTo(before);
        verify(jdbc, never()).update(startsWith("INSERT INTO afv_outline_step"), any(Object[].class));
        verify(manager, times(2)).commit(any());
    }

    @Test
    void expiredJobStopsAutomaticRecoveryAfterThreeAttempts() {
        OutlineJob expired = job("running", mapper.createObjectNode().put("saved", true), "expired-lease");
        ((ObjectNode) expired.payload()).put("automaticRecoveries", 3);
        when(jdbc.query(eq(EXPIRED), anyJobMapper())).thenReturn(List.of(expired));
        project.put("active_job_id", "job");

        store.recoverExpired();

        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='failed'"),
                eq("历史旧执行器已停用，任务仅可查看，原文件和结果已保留"), eq("job"), eq("expired-lease"));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='queued'"), any(Object[].class));
    }

    @ParameterizedTest
    @ValueSource(strings = {"original", "replacement"})
    void detachedCodexLeaseRecoveryRetainsRemoteIdentityAndDoesNotCreateANewRevision(String kind) throws Exception {
        OutlineJob base = job("running", null, "expired-lease");
        ObjectNode payload = (ObjectNode) base.payload();
        currentNative(payload, kind);
        payload.put("executionEngine", "codex-v1").put("codexRevision", 2);
        payload.putObject("codexExecution").put("runId", "existing-remote-run").put("workerToken", "expired-lease")
                .putObject("request").put("inputFingerprint", "unchanged-input").put("revision", 2);
        OutlineJob expired = new OutlineJob(base.id(), base.projectId(), base.userId(), kind, "running", "", null,
                kind.equals("replacement") ? "source-original" : null, base.modelId(), payload, null, null, null,
                base.workerToken(), base.updatedAt());
        JsonNode before = payload.deepCopy();
        project.put("active_job_id", "job");
        project.put(kind + "_job_id", "job");
        if (kind.equals("replacement")) project.put("original_job_id", "source-original");
        when(jdbc.query(eq(EXPIRED), anyJobMapper())).thenReturn(List.of(expired));

        store.recoverExpired();

        ArgumentCaptor<String> persistedPayload = ArgumentCaptor.forClass(String.class);
        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='queued'"),
                eq("后台中断，正在自动接续（第1/3次）"), persistedPayload.capture(), eq("job"), eq("expired-lease"));
        ObjectNode saved = (ObjectNode) mapper.readTree(persistedPayload.getValue());
        assertThat(saved.remove("automaticRecoveries").asInt()).isEqualTo(1);
        assertThat(saved).isEqualTo(before);
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='stopping'"), any(Object[].class));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='failed'"), any(Object[].class));
    }

    @ParameterizedTest
    @ValueSource(strings = {"original_job_id", "active_job_id"})
    void expiredSupersededJobCannotBecomeActiveAgain(String changedPointer) {
        when(jdbc.query(eq(EXPIRED), anyJobMapper())).thenReturn(List.of(job("running", null, "expired-lease")));
        project.put("active_job_id", "job");
        project.put(changedPointer, "newer-job");

        store.recoverExpired();

        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='failed'"),
                eq("历史旧执行器已停用，任务仅可查看，原文件和结果已保留"), eq("job"), eq("expired-lease"));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='queued'"), any(Object[].class));
    }

    @Test
    void recoveryDoesNotRestartStoppedOrUnexpiredJobs() {
        when(jdbc.query(eq(EXPIRED), anyJobMapper())).thenReturn(List.of());

        store.recoverExpired();

        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job"), any(Object[].class));
        verify(jdbc, never()).queryForMap(eq(LOCK_PROJECT), any(Object[].class));
    }

    @Test
    void historicalCodexWithoutSnapshotIsNeverAutomaticallyRequeued() {
        OutlineJob legacy = job("needs_review", null, null);
        ((ObjectNode) legacy.payload()).put("executionEngine", "codex-v1");
        when(jdbc.query(eq(AUTOMATIC_REVIEWS), anyJobMapper())).thenReturn(List.of(legacy));

        assertThat(store.requeueAutomaticReviews()).isZero();

        verify(jdbc, never()).update(anyString(), any(Object[].class));
    }

    @Test
    void expiredHistoricalCodexWithoutSnapshotFailsWithoutRestartingTheRunner() {
        OutlineJob legacy = job("running", null, "expired-lease");
        ((ObjectNode) legacy.payload()).put("executionEngine", "codex-v1");
        when(jdbc.query(eq(EXPIRED), anyJobMapper())).thenReturn(List.of(legacy));
        project.put("active_job_id", "job");

        store.recoverExpired();

        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='failed'"),
                eq("历史旧执行器已停用，任务仅可查看，原文件和结果已保留"), eq("job"), eq("expired-lease"));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='queued'"), any(Object[].class));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='stopping'"), any(Object[].class));
    }

    @Test
    void expiredReplacementCannotResumeAgainstANewerOriginal() {
        OutlineJob original = job("running", null, "expired-lease");
        OutlineJob replacement = new OutlineJob(original.id(), original.projectId(), original.userId(), "replacement",
                original.status(), original.progress(), original.error(), "old-original", original.modelId(), original.payload(),
                original.result(), original.mapping(), original.fileUrl(), original.workerToken(), original.updatedAt());
        when(jdbc.query(eq(EXPIRED), anyJobMapper())).thenReturn(List.of(replacement));
        project.put("active_job_id", "job");
        project.put("replacement_job_id", "job");
        project.put("original_job_id", "new-original");

        store.recoverExpired();

        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='failed'"),
                eq("历史旧执行器已停用，任务仅可查看，原文件和结果已保留"), eq("job"), eq("expired-lease"));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='queued'"), any(Object[].class));
    }

    @Test
    void explicitResumeResetsTheAutomaticRecoveryBudget() {
        OutlineJob stopped = job("stopped", null, null);
        ((ObjectNode) stopped.payload()).put("automaticRecoveries", 3);
        persisted.set(stopped);
        stubQueueMutation();

        OutlineJob queued = store.enqueue("job", List.of("stopped"), null);

        assertThat(queued.payload().has("automaticRecoveries")).isFalse();
        assertThat(stopped.payload().path("automaticRecoveries").asInt()).isEqualTo(3);
    }

    @ParameterizedTest
    @ValueSource(strings = {"stopping", "stopped", "completed", "failed"})
    void stopIsIdempotentAndDoesNotOverwriteTerminalResults(String status) {
        OutlineJob current = job(status, mapper.createObjectNode().put("saved", true), "lease");
        persisted.set(current);
        assertThat(store.stop("job")).isSameAs(current);
        verify(jdbc, never()).update(anyString(), any(Object[].class));
    }

    @ParameterizedTest
    @ValueSource(strings = {"queued", "running"})
    void stopLocksAgainstClaimAndRetainsAllInputsCheckpointsAndResults(String status) {
        persisted.set(job(status, mapper.createObjectNode().put("saved", true), "lease"));
        store.stop("job");
        verify(jdbc).query(eq(LOCK_JOB), anyJobMapper(), eq("job"));
        verify(jdbc).update("UPDATE afv_outline_job SET status=?,progress=?,error=NULL,updated_at=NOW(3) WHERE id=?",
                status.equals("queued") ? "stopped" : "stopping",
                status.equals("queued") ? "已停止，已完成内容保留，可继续" : "正在停止当前处理，已完成内容会保留", "job");
        if (status.equals("running")) verify(jdbc, never()).update(startsWith("UPDATE afv_outline_workflow SET active_job_id=NULL"), any(Object[].class));
        else verify(jdbc).update("UPDATE afv_outline_workflow SET active_job_id=NULL WHERE project_id=? AND active_job_id=?", 11L, "job");
        verify(jdbc, never()).update(startsWith("INSERT INTO afv_outline_step"), any(Object[].class));
    }

    @ParameterizedTest
    @ValueSource(strings = {"stopping", "stopped"})
    void lateModelCompletionCannotReplaceAnyCheckpointAfterStop(String status) {
        OutlineJob original = job("running", null, "lease");
        persisted.set(job(status, null, "lease"));
        assertThatThrownBy(() -> store.saveStep(original, "evidence-1-1", "conversation", "completed", mapper.createObjectNode()))
                .hasMessageContaining("执行权已变更");
        verify(jdbc, never()).update(startsWith("INSERT INTO afv_outline_step"), any(Object[].class));
    }

    @Test
    void cannotResumeUntilStopHasFinishedAndStoppedResumePreservesCheckpoints() {
        persisted.set(job("stopping", null, "lease"));
        assertThatThrownBy(() -> store.enqueue("job", List.of("stopped"), null)).hasMessageContaining("当前状态");
        persisted.set(job("stopped", mapper.createObjectNode().put("saved", true), null));
        stubQueueMutation();
        OutlineJob queued = store.enqueue("job", List.of("stopped"), null);
        assertThat(queued.status()).isEqualTo("queued");
        assertThat(queued.payload().path("revision").asInt()).isEqualTo(4);
        assertThat(queued.result().path("saved").asBoolean()).isTrue();
        verify(jdbc, never()).update(startsWith("INSERT INTO afv_outline_step"), any(Object[].class));
    }

    @Test
    void finalStopRequiresItsWorkerTokenAndCannotClearAnotherJobsActivePointer() {
        OutlineJob stopping = job("stopping", null, "lease");
        store.finishStop(stopping, true);
        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='stopped'"), eq("job"), eq("lease"), eq(true));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_workflow SET active_job_id=NULL"), any(Object[].class));
    }

    @Test
    void stoppedOrSupersededWorkerCannotPublishAMediaCheckpoint() {
        OutlineJob original = job("running", null, "lease");
        Runnable publish = mock(Runnable.class);
        persisted.set(job("stopping", null, "lease"));
        assertThatThrownBy(() -> store.saveMediaCheckpoint(original, publish)).hasMessageContaining("执行权已变更");
        persisted.set(job("running", null, "new-lease"));
        assertThatThrownBy(() -> store.saveMediaCheckpoint(original, publish)).hasMessageContaining("执行权已变更");
        verify(publish, never()).run();
        persisted.set(original);
        store.saveMediaCheckpoint(original, publish);
        verify(publish).run();
    }

    @Test
    void stoppedCodexRetryGetsNewRevisionAndPriorFingerprintWithoutReusingCancelledRun() {
        OutlineJob fixture = OutlineCodexRetryAccountingTests.geminiFixture();
        ObjectNode payload = fixture.payload().deepCopy();
        payload.put("codexRevision", 2);
        ObjectNode execution = (ObjectNode) payload.path("codexExecution");
        ObjectNode request = (ObjectNode) execution.path("request");
        request.put("revision", 2);
        String runId = OutlineCodexHashes.runId(request);
        execution.put("runId", runId);
        execution.set("lastState", OutlineCodexRetryAccountingTests.proof(request, 120.998,
                OutlineCodexRetryAccountingTests.START).put("status", "stopped"));
        OutlineJob stopped = new OutlineJob("job", 11, 7, "original", "stopped", "", null, null, 3L,
                payload, null, null, null, null, LocalDateTime.now());
        persisted.set(stopped); stubQueueMutation();
        OutlineJob queued = store.enqueue("job", List.of("stopped"), null);
        assertThat(queued.payload().path("codexRevision").asInt()).isEqualTo(3);
        assertThat(queued.payload().path("codexResumeFromRunId").asText()).isEqualTo(runId);
        assertThat(queued.payload().path("codexPreviousInputFingerprint")).isEqualTo(request.path("inputFingerprint"));
        assertThat(queued.payload().has("codexExecution")).isFalse();
        assertThat(stopped.payload().path("codexRevision").asInt()).isEqualTo(2);
    }

    @Test
    void queuedCodexWithRemoteRequestCannotBeMarkedStoppedBeforeRemoteExit() {
        OutlineJob queued = job("queued", null, null);
        ObjectNode payload = (ObjectNode) queued.payload();
        payload.put("executionEngine", "codex-v1").putObject("codexExecution").putObject("request").put("jobId", "job");
        persisted.set(queued);
        store.stop("job");
        verify(jdbc).update("UPDATE afv_outline_job SET status=?,progress=?,error=NULL,updated_at=NOW(3) WHERE id=?",
                "stopping", "正在停止当前处理，已完成内容会保留", "job");
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_workflow SET active_job_id=NULL"), any(Object[].class));
    }

    @Test
    void exhaustedCodexLeaseRecoveryMustQuiesceRemoteBeforeReleasingProject() {
        OutlineJob expired = job("running", null, "expired-lease");
        currentNative((ObjectNode) expired.payload(), "original");
        ((ObjectNode) expired.payload()).put("executionEngine", "codex-v1").put("automaticRecoveries", 3);
        when(jdbc.query(eq(EXPIRED), anyJobMapper())).thenReturn(List.of(expired));
        project.put("active_job_id", "job");
        store.recoverExpired();
        verify(jdbc).update(startsWith("UPDATE afv_outline_job SET status='stopping'"),
                eq("后台连续中断，已达到自动接续上限，检查点已保留"), eq("job"), eq("expired-lease"));
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET status='failed'"), any(Object[].class));
    }

    private void stubQueueMutation() {
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status='queued'"), nullable(String.class), anyString(), eq("job")))
                .thenAnswer(invocation -> {
                    OutlineJob current = persisted.get();
                    JsonNode payload = mapper.readTree(invocation.getArgument(2, String.class));
                    String mapping = invocation.getArgument(1, String.class);
                    OutlineJob queued = new OutlineJob(current.id(), current.projectId(), current.userId(), current.kind(), "queued",
                            "等待后台处理", null, current.sourceJobId(), current.modelId(), payload, current.result(),
                            mapping == null ? null : mapper.readTree(mapping), current.fileUrl(), null, current.updatedAt());
                    persisted.set(queued);
                    return 1;
                });
    }

    private OutlineJob job(String status, JsonNode result, String token) {
        ObjectNode payload = mapper.createObjectNode().put("title", "测试剧名").put("revision", 4);
        payload.putArray("expectedEpisodes").add(1);
        payload.putObject("videos").putObject("1").put("path", "job/video.mp4");
        return new OutlineJob("job", 11, 7, "original", status, "", null, null, 3L,
                payload, result, null, "/media/result.xlsx", token, LocalDateTime.of(2026, 9, 23, 12, 0));
    }

    private void currentNative(ObjectNode payload, String kind) {
        payload.put("executionEngine", "codex-v1").put("codexModel", "gpt-6.1-sol")
                .put("codexEffort", "max").put("codexConfigVersion", "codex-outline-v1");
        OutlineCodexNativeVideoProfile.freeze(payload, kind,
                "replacement".equals(kind) ? OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE
                        : OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE,
                "e".repeat(64));
    }

    private RowMapper<OutlineWorkflowStore.Step> anyStepMapper() {
        return any();
    }

    private RowMapper<OutlineJob> anyJobMapper() {
        return any();
    }
}
