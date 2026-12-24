package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.test.util.ReflectionTestUtils;

import java.time.LocalDateTime;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.*;
import static org.junit.jupiter.api.Assertions.assertTimeoutPreemptively;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class OutlineTransportRecoveryTests {
    static final ObjectMapper JSON = new ObjectMapper();
    static final String FINGERPRINT = "a".repeat(64);
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineCodexClient client = mock(OutlineCodexClient.class);
    private final OutlineCodexEngine engine = new OutlineCodexEngine(store, null, null, null, client, null, JSON);

    static OutlineJob fixture(String status, String error) {
        ObjectNode payload = JSON.createObjectNode().put("executionEngine", "codex-v1")
                .put("codexModel", "gpt-6.1-sol").put("codexEffort", "ultra").put("codexRevision", 0);
        OutlineCodexNativeVideoProfile.freeze(payload, "original", OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE, FINGERPRINT);
        ObjectNode request = JSON.createObjectNode().put("jobId", "job").put("kind", "original").put("revision", 0)
                .put("inputFingerprint", "b".repeat(64)).put("workerToken", "lease")
                .put("model", "gpt-6.1-sol").put("effort", "ultra").put("configVersion", "codex-outline-v1");
        OutlineCodexNativeVideoProfile.copyToRequest(payload, "original", request);
        ObjectNode execution = payload.putObject("codexExecution").put("runId", OutlineCodexHashes.runId(request)).put("workerToken", "lease");
        execution.set("request", request);
        execution.set("lastState", terminal(request, "running").put("quiescent", false).put("ownedProcessCount", 1));
        ObjectNode result = JSON.createObjectNode(); result.putArray("episodes").addObject().put("episode", 1).put("content", "已完成正文");
        return new OutlineJob("job", 70, 7, "original", status, "", error, null, 1L, payload, result, null, null, "lease", LocalDateTime.now());
    }
    static ObjectNode terminal(JsonNode request, String status) {
        ObjectNode state = JSON.createObjectNode().put("runId", OutlineCodexHashes.runId(request)).put("status", status)
                .put("quiescent", true).put("ownedProcessCount", 0)
                .put("runtimeFingerprint", FINGERPRINT).put("runtimeVersion", "codex-outline-v1");
        for (String field : List.of("jobId", "revision", "inputFingerprint")) state.set(field, request.path(field));
        return state;
    }
    private JsonNode poll(OutlineJob job) {
        return ReflectionTestUtils.invokeMethod(engine, "pollProgress", job, client, "same-run");
    }
    static BusinessException unavailable() { return new BusinessException(502, "Codex 执行器暂时不可达，任务检查点已保留"); }

    @Test void twoConsecutiveDisconnectsReconnectSameRunWithoutCreateResumeOrStopping() {
        OutlineJob job = fixture("running", null);
        ObjectNode state = JSON.createObjectNode().put("status", "running");
        when(client.attachProgress("same-run", "lease", "lease", false)).thenThrow(unavailable(), unavailable()).thenReturn(state);
        assertThat(poll(job)).isSameAs(state);
        verify(client, times(3)).attachProgress("same-run", "lease", "lease", false);
        verify(client, never()).create(any()); verify(client, never()).quiesce(any());
        verify(store, times(4)).requireRunning(job);
    }

    @Test void transportFailuresHaveFourAttemptBound() {
        OutlineJob job = fixture("running", null);
        when(client.attachProgress(anyString(), anyString(), anyString(), eq(false))).thenThrow(unavailable());
        assertThatThrownBy(() -> poll(job)).isInstanceOf(BusinessException.class).hasMessageContaining("不可达");
        verify(client, times(4)).attachProgress("same-run", "lease", "lease", false);
    }

    @Test void userStopBeforeRetryPreventsFurtherRemoteRequests() {
        OutlineJob job = fixture("running", null);
        when(client.attachProgress(anyString(), anyString(), anyString(), eq(false))).thenThrow(unavailable());
        doThrow(new BusinessException(409, "用户停止")).when(store).requireRunning(job);
        assertThatThrownBy(() -> poll(job)).hasMessageContaining("用户停止");
        verify(client).attachProgress("same-run", "lease", "lease", false);
    }

    @Test void userStopDuringBackoffCancelsRetry() throws Exception {
        OutlineJob job = fixture("running", null); CountDownLatch waiting = new CountDownLatch(1);
        when(client.attachProgress(anyString(), anyString(), anyString(), eq(false))).thenThrow(unavailable());
        doAnswer(call -> { waiting.countDown(); return null; }).when(store).progress(eq(job), anyString());
        AtomicReference<Throwable> failure = new AtomicReference<>();
        Thread worker = Thread.ofVirtual().start(() -> { try { poll(job); } catch (Throwable caught) { failure.set(caught); } });
        assertThat(waiting.await(2, TimeUnit.SECONDS)).isTrue(); worker.interrupt(); worker.join(2000);
        assertThat(worker.isAlive()).isFalse(); assertThat(failure.get()).isNotNull();
        verify(client).attachProgress("same-run", "lease", "lease", false);
    }

    @ParameterizedTest @ValueSource(strings = {"401", "403", "409", "422"})
    void nonTransientHttpErrorsDoNotRetry(String code) {
        OutlineJob job = fixture("running", null);
        when(client.attachProgress(anyString(), anyString(), anyString(), eq(false)))
                .thenThrow(new BusinessException(502, "Codex 执行器请求未完成（HTTP " + code + "），任务检查点已保留"));
        assertThatThrownBy(() -> poll(job)).isInstanceOf(BusinessException.class);
        verify(client).attachProgress("same-run", "lease", "lease", false);
    }

    @Test void cleanupPersistsAuthenticatedTrueTerminalBeforePublishingFailure() {
        OutlineJob job = fixture("running", null); JsonNode request = job.payload().path("codexExecution").path("request");
        ObjectNode state = terminal(request, "stopped"); state.put("stopRequested", true);
        OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class));
        ReflectionTestUtils.setField(cancellation, "codex", client);
        when(store.get(job.id())).thenReturn(job); when(store.activeRunIds(job)).thenReturn(List.of());
        when(client.quiesce(job)).thenReturn(true); when(client.findControl(request)).thenReturn(state);
        cancellation.quiesceForFailure(job);
        verify(store).saveCodexState(eq(job), argThat(saved -> saved.path("failureCleanupObserved").asBoolean()
                && saved.path("lastState").path("status").asText().equals("stopped")
                && saved.path("lastState").path("quiescent").asBoolean()), isNull(), isNull());
        assertThat(job.result().path("episodes").get(0).path("content").asText()).isEqualTo("已完成正文");
    }

    @Test void failureCleanupAcceptsStoppedRunnerFromNewerCodeWhileStrictRecoveryRejectsIt() {
        OutlineJob job = fixture("running", null);
        JsonNode request = job.payload().path("codexExecution").path("request");
        ObjectNode state = terminal(request, "stopped").put("runtimeFingerprint", "c".repeat(64));
        OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class));
        ReflectionTestUtils.setField(cancellation, "codex", client);
        when(store.get(job.id())).thenReturn(job); when(store.activeRunIds(job)).thenReturn(List.of());
        when(client.quiesce(job)).thenReturn(true); when(client.findControl(request)).thenReturn(state);
        assertTimeoutPreemptively(Duration.ofSeconds(2), () -> cancellation.quiesceForFailure(job));
        verify(store).saveCodexState(eq(job), argThat(saved -> saved.path("lastState").path("runtimeFingerprint")
                .asText().equals("c".repeat(64)) && saved.path("failureCleanupObserved").asBoolean()), isNull(), isNull());
        assertThat(OutlineAutomaticFailureRecovery.terminalMatches(request, state)).isFalse();
        assertThat(OutlineAutomaticFailureRecovery.failureCleanupMatches(request, state)).isTrue();
    }


    @ParameterizedTest @ValueSource(strings = {"foreignRun", "foreignInput", "foreignRevision", "foreignJob", "runtime", "nonterminal", "liveProcess", "unknownProcess", "stringQuiescent"})
    void invalidTerminalEvidenceNeverEnablesRecovery(String mutation) {
        OutlineJob job = fixture("failed", unavailable().getMessage()); JsonNode request = job.payload().path("codexExecution").path("request");
        ObjectNode state = terminal(request, "stopped");
        switch (mutation) {
            case "foreignRun" -> state.put("runId", "foreign");
            case "foreignInput" -> state.put("inputFingerprint", "c".repeat(64));
            case "foreignRevision" -> state.put("revision", 2);
            case "foreignJob" -> state.put("jobId", "other");
            case "runtime" -> state.put("runtimeFingerprint", "c".repeat(64));
            case "nonterminal" -> state.put("status", "running");
            case "liveProcess" -> state.put("ownedProcessCount", 1);
            case "unknownProcess" -> state.remove("ownedProcessCount");
            case "stringQuiescent" -> state.put("quiescent", "true");
        }
        assertThat(OutlineAutomaticFailureRecovery.terminalMatches(request, state)).isFalse();
    }

    @Test void onlyFailedJobWithObservedCleanupCanResumeStoppedRunner() {
        OutlineJob failed = fixture("failed", unavailable().getMessage()); ObjectNode execution = (ObjectNode) failed.payload().path("codexExecution");
        ObjectNode terminal = terminal(execution.path("request"), "stopped"); execution.set("lastState", terminal);
        assertThat(OutlineAutomaticFailureRecovery.eligible(failed)).isFalse();
        execution.put("failureCleanupObserved", true);
        assertThat(OutlineAutomaticFailureRecovery.eligible(failed)).isTrue();
        OutlineJob stopped = fixture("stopped", unavailable().getMessage());
        ((ObjectNode) stopped.payload()).set("codexExecution", execution);
        assertThat(OutlineAutomaticFailureRecovery.eligible(stopped)).isFalse();
    }

    @Test void mixedUnverifiedFailureVetoOverridesVerifiedTransportTimeout() {
        String verified = "TURN_TIMEOUT: 直接独审总阶段达到时间预算；RemoteDisconnected（0响应）";
        assertThat(OutlineAutomaticFailureRecovery.retryable(verified)).isTrue();
        assertThat(OutlineAutomaticFailureRecovery.retryable(
                "自动恢复未授权：存在非通信或未证实的失败；" + verified + "；其他集核心表尚未完成")).isFalse();
        assertThat(OutlineAutomaticFailureRecovery.retryable(
                "自动恢复未授权：存在非通信或未证实的失败；HTTP 503；总阶段达到时间预算")).isFalse();
    }

    @Test void permanentBudgetAndContentFailuresStayTerminalButTransportStageDeadlineIsRetryable() {
        assertThat(OutlineAutomaticFailureRecovery.retryable("TURN_TIMEOUT: 直接独审总阶段达到时间预算；RemoteDisconnected；0响应")).isTrue();
        for (String error : List.of("总任务预算耗尽 timeout", "模型调用次数达到上限 timeout", "TURN_TIMEOUT: 总阶段达到时间预算",
                "阶段执行失败", "正文净字数不达标", "核心表尚未完成", "source_time", "响应结构无效", "HTTP 403 请求未完成", "PROVIDER_CONTENT_BLOCKED timeout", "用户停止 timeout")) {
            assertThat(OutlineAutomaticFailureRecovery.retryable(error)).as(error).isFalse();
        }
    }
}
