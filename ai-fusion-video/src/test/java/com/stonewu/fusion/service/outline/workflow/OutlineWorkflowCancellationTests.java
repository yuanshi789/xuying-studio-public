package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.enums.ai.AgentRunStatus;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import com.stonewu.fusion.service.ai.run.model.StartedAgentRun;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;
import reactor.core.publisher.Mono;
import reactor.core.publisher.Sinks;

import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyBoolean;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineWorkflowCancellationTests {
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final CancellationCoordinator coordinator = mock(CancellationCoordinator.class);
    private final OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, coordinator);
    private final OutlineJob running = job("job", "running", "lease");
    private final OutlineJob stopping = job("job", "stopping", "lease");
    private final AtomicReference<OutlineJob> current = new AtomicReference<>(running);
    private final AtomicBoolean rootActive = new AtomicBoolean();

    @BeforeEach
    void durableState() {
        when(store.get("job")).thenAnswer(invocation -> current.get());
        when(store.stop("job")).thenAnswer(invocation -> { current.set(stopping); return stopping; });
        when(store.stopping()).thenAnswer(invocation -> current.get().status().equals("stopping") ? List.of(stopping) : List.of());
        when(store.activeRunIds(stopping)).thenAnswer(invocation -> rootActive.get() ? List.of("root") : List.of());
        doAnswer(invocation -> {
            OutlineJob job = invocation.getArgument(0);
            if (job.id().equals("job") && !current.get().status().equals("running")) throw new BusinessException(409, "后台任务已停止");
            return null;
        }).when(store).requireRunning(any());
    }

    @Test
    void interruptedAdmissionIsRetainedAndCancelledOnlyAfterItsHandleIsRegistered() throws Exception {
        Sinks.One<StartedAgentRun> admission = Sinks.one();
        AtomicBoolean admissionCancelled = new AtomicBoolean();
        CountDownLatch subscribed = new CountDownLatch(1);
        Thread thread = Thread.ofVirtual().start(() -> {
            try (var scope = cancellation.enter(running)) {
                cancellation.start(running, () -> admission.asMono()
                        .doOnSubscribe(subscription -> subscribed.countDown())
                        .doOnCancel(() -> admissionCancelled.set(true))).block();
            } catch (RuntimeException interrupted) { /* expected caller interruption */ }
        });
        assertThat(subscribed.await(5, TimeUnit.SECONDS)).isTrue();
        rootActive.set(true); // root 入库，但 start 尚未完成 handle 登记。
        cancellation.stop("job");
        thread.join(5000);
        assertThat(thread.isAlive()).isFalse();
        assertThat(admissionCancelled).isFalse();
        cancellation.reconcile();
        verifyNoInteractions(coordinator);
        verify(store, never()).finishStop(any(), anyBoolean());
        AtomicBoolean newLaunch = new AtomicBoolean();
        assertThatThrownBy(() -> cancellation.start(running, () -> {
            newLaunch.set(true); return Mono.empty();
        })).hasMessageContaining("已停止");
        assertThat(newLaunch).isFalse();

        admission.tryEmitValue(mock(StartedAgentRun.class));
        when(coordinator.cancel("root", 7L)).thenAnswer(invocation -> {
            rootActive.set(false); return Mono.just(AgentRunStatus.CANCELLED);
        });
        cancellation.reconcile();
        verify(coordinator).cancel("root", 7L);
        verify(store).finishStop(stopping, true);
    }

    @Test
    void stopsAllConcurrentEvidenceThreadsWithoutInterruptingAnotherJob() throws Exception {
        CountDownLatch entered = new CountDownLatch(4), releaseOther = new CountDownLatch(1);
        AtomicBoolean otherInterrupted = new AtomicBoolean();
        List<Thread> evidence = IntStream.range(0, 3).mapToObj(index -> Thread.ofVirtual().start(() -> {
            try (var scope = cancellation.enter(running)) {
                entered.countDown();
                new CountDownLatch(1).await();
            } catch (InterruptedException expected) { Thread.currentThread().interrupt(); }
        })).toList();
        Thread other = Thread.ofVirtual().start(() -> {
            try (var scope = cancellation.enter(job("other", "running", "other-lease"))) {
                entered.countDown(); releaseOther.await();
            } catch (InterruptedException failure) { otherInterrupted.set(true); }
        });
        try {
            assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
            cancellation.stop("job");
            for (Thread thread : evidence) { thread.join(5000); assertThat(thread.isAlive()).isFalse(); }
            assertThat(other.isAlive()).isTrue();
            assertThat(otherInterrupted).isFalse();
        } finally { releaseOther.countDown(); other.join(5000); }
    }

    @Test
    void cancellationRequestAloneDoesNotMeanTheModelHasStopped() {
        try (var scope = cancellation.enter(running)) { /* local execution left */ }
        cancellation.stop("job");
        rootActive.set(true);
        when(coordinator.cancel("root", 7L)).thenReturn(Mono.just(AgentRunStatus.CANCEL_REQUESTED));
        cancellation.reconcile();
        verify(store, never()).finishStop(any(), anyBoolean());
        assertThat(current.get().status()).isEqualTo("stopping");
    }

    @Test
    void restartStillCancelsDurableRootsAndRequiresTheOldWorkerLeaseToExpire() {
        cancellation.stop("job");
        rootActive.set(true);
        when(coordinator.cancel("root", 7L)).thenAnswer(invocation -> {
            rootActive.set(false); return Mono.just(AgentRunStatus.CANCELLED);
        });
        cancellation.reconcile();
        verify(coordinator).cancel("root", 7L);
        verify(store).finishStop(stopping, false);
    }

    @Test
    void cancellationFailureLeavesAVisibleStoppingStateForTheNextReconciliation() {
        cancellation.stop("job");
        rootActive.set(true);
        when(coordinator.cancel("root", 7L)).thenReturn(Mono.error(new IllegalStateException("unavailable")));
        cancellation.reconcile();
        verify(store, never()).finishStop(any(), anyBoolean());
        assertThat(current.get().status()).isEqualTo("stopping");
    }

    @Test
    void failureCleanupWaitsForALateRootAdmissionBeforeCancellingAndReturning() throws Exception {
        Sinks.One<StartedAgentRun> admission = Sinks.one();
        cancellation.start(running, admission::asMono);
        when(store.activeRunIds(running)).thenAnswer(invocation -> rootActive.get() ? List.of("root") : List.of());
        when(coordinator.cancel("root", 7L)).thenAnswer(invocation -> {
            rootActive.set(false); return Mono.just(AgentRunStatus.CANCELLED);
        });
        var caller = Executors.newSingleThreadExecutor();
        try {
            var cleanup = caller.submit(() -> cancellation.quiesceForFailure(running));
            rootActive.set(true);
            assertThatThrownBy(() -> cleanup.get(200, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            verifyNoInteractions(coordinator);
            admission.tryEmitValue(mock(StartedAgentRun.class));
            cleanup.get(5, TimeUnit.SECONDS);
            verify(coordinator).cancel("root", 7L);
            assertThat(rootActive).isFalse();
        } finally { caller.shutdownNow(); }
    }

    @Test
    void failureCleanupRetriesCancellationErrorsAndDoesNotTreatRequestedAsTerminal() throws Exception {
        rootActive.set(true);
        when(store.activeRunIds(running)).thenAnswer(invocation -> rootActive.get() ? List.of("root") : List.of());
        CountDownLatch requested = new CountDownLatch(1);
        AtomicInteger attempts = new AtomicInteger();
        when(coordinator.cancel("root", 7L)).thenAnswer(invocation -> {
            if (attempts.incrementAndGet() == 1) return Mono.error(new IllegalStateException("cancel service unavailable"));
            requested.countDown();
            return Mono.just(AgentRunStatus.CANCEL_REQUESTED);
        });
        var caller = Executors.newSingleThreadExecutor();
        try {
            var cleanup = caller.submit(() -> cancellation.quiesceForFailure(running));
            assertThat(requested.await(5, TimeUnit.SECONDS)).isTrue();
            assertThatThrownBy(() -> cleanup.get(100, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            rootActive.set(false); // 真实执行随后确认退出。
            cleanup.get(5, TimeUnit.SECONDS);
            assertThat(attempts.get()).isGreaterThanOrEqualTo(2);
        } finally { caller.shutdownNow(); }
    }

    @Test
    void userStopOrTokenChangeInterruptsFailureCleanupWithoutPublishingFailed() throws Exception {
        rootActive.set(true);
        when(store.activeRunIds(running)).thenReturn(List.of("root"));
        CountDownLatch requested = new CountDownLatch(1);
        when(coordinator.cancel("root", 7L)).thenAnswer(invocation -> {
            requested.countDown(); return Mono.just(AgentRunStatus.CANCEL_REQUESTED);
        });
        var caller = Executors.newSingleThreadExecutor();
        try {
            var cleanup = caller.submit(() -> cancellation.quiesceForFailure(running));
            assertThat(requested.await(5, TimeUnit.SECONDS)).isTrue();
            cancellation.stop("job");
            assertThatThrownBy(() -> cleanup.get(5, TimeUnit.SECONDS)).hasCauseInstanceOf(BusinessException.class);
            verify(store, never()).finishStop(any(), anyBoolean());
        } finally { caller.shutdownNow(); }
    }

    @Test
    void oldCodexMarkerWithoutSnapshotDoesNotLoopOnANativeRouteDuringFailureCleanup() {
        OutlineCodexClient codex = mock(OutlineCodexClient.class);
        ReflectionTestUtils.setField(cancellation, "codex", codex);
        running.payload().withObject("").put("executionEngine", "codex-v1");
        when(store.activeRunIds(running)).thenReturn(List.of());

        cancellation.quiesceForFailure(running);

        verifyNoInteractions(codex);
    }

    @Test
    void historicalValidNativeSnapshotStillRequiresRunnerQuiescenceBeforeStopCompletes() {
        OutlineCodexClient codex = mock(OutlineCodexClient.class);
        ReflectionTestUtils.setField(cancellation, "codex", codex);
        var payload = stopping.payload().withObject("");
        payload.put("executionEngine", "codex-v1").put("codexModel", "gpt-6.1-sol").put("codexEffort", "ultra");
        OutlineCodexNativeVideoProfile.freeze(payload, "original", OutlineCodexNativeVideoProfile.PROFILE,
                "a".repeat(64));
        current.set(stopping);
        when(codex.quiesce(stopping)).thenReturn(false);

        cancellation.reconcile();

        verify(codex).quiesce(stopping);
        verify(store, never()).finishStop(any(), anyBoolean());
    }

    private OutlineJob job(String id, String status, String token) {
        return new OutlineJob(id, 11, 7, "original", status, "", null, null, 3L,
                new ObjectMapper().createObjectNode(), null, null, null, token, LocalDateTime.now());
    }
}
