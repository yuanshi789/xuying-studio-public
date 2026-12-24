package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Supplier;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyBoolean;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class OutlineQualityReviewPairTests {
    private final ObjectMapper mapper = new ObjectMapper();

    @Test
    void bothReviewsActuallyOverlapAndResultsKeepFactualThenNarrativeOrder() {
        CountDownLatch entered = new CountDownLatch(2);
        JsonNode factual = mapper.createObjectNode().put("source", "factual");
        JsonNode narrative = mapper.createObjectNode().put("source", "narrative");
        Thread caller = Thread.currentThread();

        var result = OutlineQualityReviewPair.run(() -> {
            assertThat(Thread.currentThread()).isNotSameAs(caller);
            entered.countDown(); await(entered); return factual;
        }, () -> {
            assertThat(Thread.currentThread()).isNotSameAs(caller);
            entered.countDown(); await(entered); return narrative;
        });

        assertThat(result.factual()).isSameAs(factual);
        assertThat(result.narrative()).isSameAs(narrative);
    }

    @ParameterizedTest
    @ValueSource(booleans = {true, false})
    void ordinaryFailureWaitsForTheOtherReviewToSaveAndExit(boolean factualFails) throws Exception {
        CountDownLatch entered = new CountDownLatch(2), failed = new CountDownLatch(1), release = new CountDownLatch(1);
        AtomicBoolean saved = new AtomicBoolean(), interrupted = new AtomicBoolean();
        AtomicReference<Thread> successfulThread = new AtomicReference<>();
        BusinessException failure = new BusinessException(502, "一个审核失败");
        Supplier<JsonNode> bad = () -> {
            entered.countDown(); await(entered); failed.countDown(); throw failure;
        };
        Supplier<JsonNode> good = () -> {
            successfulThread.set(Thread.currentThread()); entered.countDown(); await(entered);
            try { await(release); }
            catch (CancellationException stopped) { interrupted.set(true); throw stopped; }
            saved.set(true); return mapper.createObjectNode();
        };
        var caller = Executors.newSingleThreadExecutor();
        try {
            var result = caller.submit(() -> OutlineQualityReviewPair.run(factualFails ? bad : good, factualFails ? good : bad));
            assertThat(failed.await(5, TimeUnit.SECONDS)).isTrue();
            assertThatThrownBy(() -> result.get(100, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            assertThat(saved).isFalse();
            release.countDown();
            assertThatThrownBy(() -> result.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class).hasCause(failure);
            assertThat(saved).isTrue();
            assertThat(interrupted).isFalse();
            assertThat(successfulThread.get().isAlive()).isFalse();
        } finally { release.countDown(); caller.shutdownNow(); }
    }

    @Test
    void alreadyInterruptedCallerCannotLaunchReviews() {
        AtomicBoolean launched = new AtomicBoolean();
        Supplier<JsonNode> task = () -> { launched.set(true); return mapper.createObjectNode(); };
        Thread.currentThread().interrupt();
        try {
            assertThatThrownBy(() -> OutlineQualityReviewPair.run(task, task)).isInstanceOf(CancellationException.class);
            assertThat(Thread.currentThread().isInterrupted()).isTrue();
            assertThat(launched).isFalse();
        } finally { Thread.interrupted(); }
    }

    @Test
    void persistentStopWaitsForBothReviewScopesAndActualCleanupBeforeReportingStopped() throws Exception {
        OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
        OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class));
        OutlineJob running = job("running"), stopping = job("stopping");
        AtomicBoolean stopped = new AtomicBoolean(), parentInterrupted = new AtomicBoolean();
        when(store.get("pair-job")).thenAnswer(ignored -> stopped.get() ? stopping : running);
        when(store.stop("pair-job")).thenAnswer(ignored -> { stopped.set(true); return stopping; });
        when(store.stopping()).thenAnswer(ignored -> stopped.get() ? List.of(stopping) : List.of());
        doAnswer(ignored -> {
            if (stopped.get()) throw new BusinessException(409, "任务已停止");
            return null;
        }).when(store).requireRunning(any());
        CountDownLatch entered = new CountDownLatch(2), interrupted = new CountDownLatch(2), cleanup = new CountDownLatch(1);
        Supplier<JsonNode> review = () -> {
            try (var scope = cancellation.enter(running)) {
                entered.countDown();
                try { new CountDownLatch(1).await(); }
                catch (InterruptedException expected) { interrupted.countDown(); }
                // 模型客户端退出后仍有清理，不能将 Future 的取消状态当作实际退出。
                while (cleanup.getCount() > 0) {
                    try { cleanup.await(5, TimeUnit.SECONDS); }
                    catch (InterruptedException ignored) { /* 持久停止协调器可能重复中断。 */ }
                }
                throw new CancellationException("审核已停止");
            }
        };
        var caller = Executors.newSingleThreadExecutor();
        try {
            var result = caller.submit(() -> {
                try (var scope = cancellation.enter(running)) {
                    try { return OutlineQualityReviewPair.run(review, review); }
                    finally { parentInterrupted.set(Thread.currentThread().isInterrupted()); }
                }
            });
            assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
            cancellation.stop("pair-job");
            assertThat(interrupted.await(5, TimeUnit.SECONDS)).isTrue();
            cancellation.reconcile();
            verify(store, never()).finishStop(any(), anyBoolean());
            assertThatThrownBy(() -> result.get(100, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            cleanup.countDown();
            assertThatThrownBy(() -> result.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class)
                    .hasCauseInstanceOf(CancellationException.class);
            assertThat(parentInterrupted).isTrue();
            cancellation.reconcile();
            verify(store).finishStop(stopping, true);
        } finally { cleanup.countDown(); caller.shutdownNow(); }
    }

    private static void await(CountDownLatch latch) {
        try {
            if (!latch.await(5, TimeUnit.SECONDS)) throw new AssertionError("Timed out");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt(); throw new CancellationException("Interrupted");
        }
    }

    private OutlineJob job(String status) {
        return new OutlineJob("pair-job", 11, 7, "original", status, "", null, null, 3L,
                mapper.createObjectNode(), null, null, null, "lease", LocalDateTime.now());
    }
}
