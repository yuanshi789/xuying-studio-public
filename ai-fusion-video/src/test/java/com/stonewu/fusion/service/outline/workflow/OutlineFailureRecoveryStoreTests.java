package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.service.project.ProjectService;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.*;
import static org.awaitility.Awaitility.await;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class OutlineFailureRecoveryStoreTests {
    private final ObjectMapper mapper = new ObjectMapper();
    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final PlatformTransactionManager manager = mock(PlatformTransactionManager.class);
    private final OutlineCodexClient client = mock(OutlineCodexClient.class);
    private final OutlineWorkflowStore store = new OutlineWorkflowStore(jdbc, new TransactionTemplate(manager), mapper,
            mock(ProjectService.class), mock(OutlineWorkflowFiles.class));
    private final AtomicReference<OutlineJob> current = new AtomicReference<>(OutlineTransportRecoveryTests.fixture("failed", OutlineTransportRecoveryTests.unavailable().getMessage()));

    OutlineFailureRecoveryStoreTests() {
        ReflectionTestUtils.setField(store, "workbookRecoveryClient", client);
        ReflectionTestUtils.setField(store, "nativeRecoveryRuntimeFingerprint", OutlineTransportRecoveryTests.FINGERPRINT);
        ReflectionTestUtils.setField(store, "nextAutomaticFailureProbeAt", Instant.MAX);
        when(manager.getTransaction(any())).thenReturn(new SimpleTransactionStatus());
        when(jdbc.query(startsWith("SELECT j.* FROM afv_outline_job j WHERE j.status='failed'"), anyMapper(), anyString(), anyString()))
                .thenAnswer(call -> "failed".equals(current.get().status()) ? List.of(current.get()) : List.of());
        when(jdbc.query(eq("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE"), anyMapper(), eq("job")))
                .thenAnswer(call -> List.of(current.get()));
        when(jdbc.query(eq("SELECT * FROM afv_outline_job WHERE id=?"), anyMapper(), eq("job")))
                .thenAnswer(call -> List.of(current.get()));
        when(jdbc.queryForMap(contains("FROM afv_outline_workflow"), eq(70L)))
                .thenReturn(Map.of("original_job_id", "job", "active_job_id", "job"));
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET payload_json="), anyString(), eq("job")))
                .thenAnswer(call -> { current.set(copy("failed", mapper.readTree(call.getArgument(1, String.class)))); return 1; });
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status='queued'"), anyString(), anyString(), eq("job")))
                .thenAnswer(call -> { current.set(copy("queued", mapper.readTree(call.getArgument(2, String.class)))); return 1; });
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status=?,progress=?"), anyString(), anyString(), eq("job")))
                .thenAnswer(call -> { current.set(copy(call.getArgument(1), current.get().payload())); return 1; });
    }
    @SuppressWarnings("unchecked") private static RowMapper<OutlineJob> anyMapper() { return any(RowMapper.class); }
    private OutlineJob copy(String status, JsonNode payload) {
        OutlineJob j = current.get(); return new OutlineJob(j.id(), j.projectId(), j.userId(), j.kind(), status, j.progress(),
                j.error(), j.sourceJobId(), j.modelId(), payload, j.result(), j.mapping(), j.fileUrl(), j.workerToken(), j.updatedAt());
    }
    private JsonNode request() { return current.get().payload().path("codexExecution").path("request"); }
    private void terminal() {
        ObjectNode execution = (ObjectNode) current.get().payload().path("codexExecution");
        execution.set("lastState", OutlineTransportRecoveryTests.terminal(request(), "stopped")); execution.put("failureCleanupObserved", true);
    }
    private void probe() { ReflectionTestUtils.invokeMethod(store, "refreshAutomaticFailureStates"); }

    @Test void historicalStaleFailureIsReadOnlyProbedThenSameJobQueuesWithCompletedEpisodesAndLineage() {
        JsonNode oldRequest = request().deepCopy(); String oldRun = current.get().payload().path("codexExecution").path("runId").asText();
        JsonNode oldResult = current.get().result().deepCopy();
        when(client.findControl(any())).thenReturn(OutlineTransportRecoveryTests.terminal(oldRequest, "stopped"));
        probe();
        assertThat(current.get().payload().path("codexExecution").path("lastState").path("status").asText()).isEqualTo("stopped");
        assertThat(store.requeueAutomaticFailures()).isEqualTo(1);
        assertThat(current.get().id()).isEqualTo("job"); assertThat(current.get().status()).isEqualTo("queued");
        assertThat(current.get().payload().path("codexResumeFromRunId").asText()).isEqualTo(oldRun);
        assertThat(current.get().payload().path("codexPreviousInputFingerprint")).isEqualTo(oldRequest.path("inputFingerprint"));
        assertThat(current.get().payload().path("codexRevision").asInt()).isEqualTo(1);
        assertThat(current.get().payload().path("automaticFailureRecovery").path("attempts").asInt()).isEqualTo(1);
        assertThat(current.get().result()).isEqualTo(oldResult);
        verify(client, never()).create(any()); verify(client, never()).quiesce(any());
    }

    @Test void changedDeploymentFingerprintNeverProbesOrQueuesOldSnapshot() {
        ReflectionTestUtils.setField(store, "nativeRecoveryRuntimeFingerprint", "f".repeat(64));
        probe(); terminal(); assertThat(store.requeueAutomaticFailures()).isZero();
        assertThat(current.get().status()).isEqualTo("failed"); verifyNoInteractions(client);
    }

    @Test void delayedProbeCannotUndoUserStop() {
        when(client.findControl(any())).thenAnswer(call -> {
            JsonNode state = OutlineTransportRecoveryTests.terminal(request(), "stopped");
            current.set(copy("stopping", current.get().payload())); return state;
        });
        probe(); assertThat(current.get().status()).isEqualTo("stopping");
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET payload_json="), anyString(), anyString());
        assertThat(store.requeueAutomaticFailures()).isZero();
    }

    @Test void failedTaskStopWaitsForRealQuiescenceWhenSnapshotIsStale() {
        assertThat(store.stop("job").status()).isEqualTo("stopping");
        assertThat(store.requeueAutomaticFailures()).isZero();
    }

    @Test void stoppingAConfirmedTerminalFailurePersistsUserVeto() {
        terminal(); assertThat(store.stop("job").status()).isEqualTo("stopped");
        assertThat(store.requeueAutomaticFailures()).isZero();
    }

    @Test void retryBudgetAndCooldownSurviveNewStoreInstance() {
        terminal(); ObjectNode payload = (ObjectNode) current.get().payload();
        payload.putObject("automaticFailureRecovery").put("attempts", 3);
        assertThat(store.requeueAutomaticFailures()).isZero();
        payload.withObject("/automaticFailureRecovery").put("attempts", 1).put("nextAttemptAt", Instant.now().plusSeconds(600).toString());
        assertThat(store.requeueAutomaticFailures()).isZero(); verifyNoInteractions(client);
    }

    @Test void unreachableRunnerDoesNotBlockOtherDramaDispatchOrStartParallelProbes() throws Exception {
        ReflectionTestUtils.setField(store, "nextAutomaticFailureProbeAt", Instant.EPOCH);
        CountDownLatch entered = new CountDownLatch(1), release = new CountDownLatch(1);
        when(client.findControl(any())).thenAnswer(call -> { entered.countDown(); release.await(3, TimeUnit.SECONDS); throw OutlineTransportRecoveryTests.unavailable(); });
        try {
            long started = System.nanoTime(); assertThat(store.requeueAutomaticFailures()).isZero();
            assertThat(Duration.ofNanos(System.nanoTime() - started)).isLessThan(Duration.ofSeconds(1));
            assertThat(entered.await(2, TimeUnit.SECONDS)).isTrue();
            store.requeueAutomaticFailures(); store.requeueAutomaticFailures();
            verify(client, times(1)).findControl(any());
        } finally { release.countDown(); }
        await().atMost(Duration.ofSeconds(3)).until(() -> !(boolean) ReflectionTestUtils.getField(store, "automaticFailureProbeRunning"));
        store.requeueAutomaticFailures(); verify(client, times(1)).findControl(any());
    }
}
