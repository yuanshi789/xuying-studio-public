package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyBoolean;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@Timeout(15)
class OutlineEpisodeBatchTests {
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class));
    private final OutlineJob running = job("job", "running", "lease");
    private final OutlineJob stopping = job("job", "stopping", "lease");
    private final AtomicReference<OutlineJob> current = new AtomicReference<>(running);

    @BeforeEach
    void durableState() {
        when(store.get("job")).thenAnswer(call -> current.get());
        when(store.stop("job")).thenAnswer(call -> { current.set(stopping); return stopping; });
        when(store.stopping()).thenAnswer(call -> current.get().status().equals("stopping") ? List.of(stopping) : List.of());
        doAnswer(call -> {
            OutlineJob job = call.getArgument(0);
            if (job.id().equals("job") && !current.get().status().equals("running"))
                throw new BusinessException(409, "后台任务已停止");
            return null;
        }).when(store).requireRunning(any());
    }

    @Test
    void episodesOverlapCompleteOutOfOrderAndPublishOnlyAggregatedProgressFromOwner() throws Exception {
        CountDownLatch started = new CountDownLatch(3), aggregated = new CountDownLatch(1);
        List<CountDownLatch> release = List.of(new CountDownLatch(1), new CountDownLatch(1), new CountDownLatch(1));
        List<CountDownLatch> returned = List.of(new CountDownLatch(1), new CountDownLatch(1), new CountDownLatch(1));
        List<Integer> completionOrder = Collections.synchronizedList(new ArrayList<>());
        List<Published> published = Collections.synchronizedList(new ArrayList<>());
        AtomicReference<Thread> owner = new AtomicReference<>();
        AtomicInteger aborts = new AtomicInteger();
        doAnswer(call -> {
            OutlineJob job = call.getArgument(0);
            String message = call.getArgument(1);
            if (!OutlineEpisodeProgress.publish(job, message)) {
                published.add(new Published(Thread.currentThread(), message));
                if (message.contains("第8集：正在写8") && message.contains("第3集：正在写3")
                        && message.contains("第12集：正在写12")) aggregated.countDown();
            }
            return null;
        }).when(store).progress(any(), anyString());
        var caller = Executors.newSingleThreadExecutor();
        try {
            Future<List<Integer>> result = caller.submit(() -> {
                owner.set(Thread.currentThread());
                try (var batch = new OutlineEpisodeBatch<Integer>(running, 3, cancellation, aborts::incrementAndGet)) {
                    List<Integer> episodes = List.of(8, 3, 12);
                    for (int index = 0; index < episodes.size(); index++) {
                        int position = index, episode = episodes.get(index);
                        batch.submit(episode, () -> {
                            store.progress(running, "正在写" + episode);
                            started.countDown();
                            await(release.get(position));
                            completionOrder.add(episode);
                            returned.get(position).countDown();
                            return episode;
                        });
                    }
                    await(started);
                    return batch.await(message -> store.progress(running, message));
                }
            });
            await(aggregated);
            assertThat(published).allMatch(value -> value.thread() == owner.get());
            for (int position : List.of(2, 1, 0)) {
                release.get(position).countDown();
                await(returned.get(position));
            }
            assertThat(result.get(5, TimeUnit.SECONDS)).containsExactly(8, 3, 12);
            assertThat(completionOrder).containsExactly(12, 3, 8);
            assertThat(published).allMatch(value -> value.thread() == owner.get() && value.message().contains("第"));
            assertThat(aborts).hasValue(0);
            assertThat(OutlineEpisodeProgress.publish(running, "外部消息")).isFalse();
        } finally {
            release.forEach(CountDownLatch::countDown);
            caller.shutdownNow();
        }
    }

    @ParameterizedTest
    @ValueSource(ints = {1, 8})
    void enforcesWindowCapacityEvenAfterAnEntryCompletesAndRejectsDuplicateEpisode(int capacity) throws Exception {
        AtomicInteger aborts = new AtomicInteger(), rejectedWork = new AtomicInteger();
        try (var batch = new OutlineEpisodeBatch<Integer>(running, capacity, cancellation, aborts::incrementAndGet)) {
            CountDownLatch firstDone = new CountDownLatch(1);
            batch.submit(1, () -> { firstDone.countDown(); return 1; });
            await(firstDone);
            assertThatThrownBy(() -> batch.submit(1, rejectedWork::incrementAndGet)).isInstanceOf(IllegalStateException.class);
            for (int episode = 2; episode <= capacity; episode++) {
                int value = episode;
                batch.submit(episode, () -> value);
            }
            assertThatThrownBy(() -> batch.submit(capacity + 1, rejectedWork::incrementAndGet))
                    .isInstanceOf(IllegalStateException.class);
            assertThat(batch.await(ignored -> {})).hasSize(capacity);
        }
        assertThat(rejectedWork).hasValue(0);
        assertThat(aborts).hasValue(0);
    }

    @ParameterizedTest
    @ValueSource(ints = {-1, 0, 9})
    void rejectsUnsupportedWindowCapacity(int capacity) {
        assertThatThrownBy(() -> new OutlineEpisodeBatch<Integer>(running, capacity, cancellation, () -> {}))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void emptyAwaitCompletesWithoutAbortingOrPublishingProgress() throws Exception {
        AtomicInteger aborts = new AtomicInteger();
        try (var batch = new OutlineEpisodeBatch<Integer>(running, 2, cancellation, aborts::incrementAndGet)) {
            assertThat(batch.await(message -> { throw new AssertionError("空窗口不应发布进度"); })).isEmpty();
        }
        assertThat(aborts).hasValue(0);
    }

    @Test
    void completedSnapshotNeverWaitsForEarlierWorkAndKeepsSubmissionOrderWithoutChangingAwait() throws Exception {
        CountDownLatch started = new CountDownLatch(3);
        List<CountDownLatch> release = List.of(new CountDownLatch(1), new CountDownLatch(1), new CountDownLatch(1));
        AtomicInteger aborts = new AtomicInteger();
        try (var batch = new OutlineEpisodeBatch<Integer>(running, 3, cancellation, aborts::incrementAndGet)) {
            try {
                List<Integer> episodes = List.of(8, 3, 12);
                for (int index = 0; index < episodes.size(); index++) {
                    int position = index, episode = episodes.get(index);
                    batch.submit(episode, () -> { started.countDown(); await(release.get(position)); return episode; });
                }
                await(started);
                assertThat(batch.completedSuccessfully()).isEmpty();
                release.get(2).countDown();
                assertThat(awaitCompleted(batch, 1)).containsExactly(12);
                release.get(1).countDown();
                List<Integer> snapshot = awaitCompleted(batch, 2);
                assertThat(snapshot).containsExactly(3, 12);
                assertThatThrownBy(() -> snapshot.add(99)).isInstanceOf(UnsupportedOperationException.class);
                release.get(0).countDown();
                assertThat(batch.await(ignored -> {})).containsExactly(8, 3, 12);
                assertThat(batch.completedSuccessfully()).containsExactly(8, 3, 12);
                assertThat(snapshot).containsExactly(3, 12);
            } finally { release.forEach(CountDownLatch::countDown); }
        }
        assertThat(aborts).hasValue(0);
    }

    @Test
    void ordinaryEpisodeFailureAbortsOnceAndWaitsForInflightCheckpointBeforeRethrowing() throws Exception {
        CountDownLatch started = new CountDownLatch(2), fail = new CountDownLatch(1), save = new CountDownLatch(1);
        CountDownLatch aborted = new CountDownLatch(1);
        AtomicBoolean saved = new AtomicBoolean();
        AtomicInteger aborts = new AtomicInteger(), newStages = new AtomicInteger();
        AtomicBoolean accepting = new AtomicBoolean(true);
        BusinessException failure = new BusinessException(502, "本集审校失败");
        var caller = Executors.newSingleThreadExecutor();
        var batch = new OutlineEpisodeBatch<Integer>(running, 3, cancellation, () -> {
            aborts.incrementAndGet(); accepting.set(false); aborted.countDown();
        });
        try {
            Future<List<Integer>> result = caller.submit(() -> {
                try (batch) {
                    batch.submit(1, () -> { started.countDown(); await(fail); throw failure; });
                    batch.submit(2, () -> {
                        started.countDown(); await(save); saved.set(true);
                        if (accepting.get()) newStages.incrementAndGet();
                        return 2;
                    });
                    return batch.await(ignored -> {});
                }
            });
            await(started); fail.countDown(); await(aborted);
            assertThat(batch.completedSuccessfully()).as("异常任务和仍在审校的任务都不能成为已完成前情").isEmpty();
            assertThatThrownBy(() -> batch.submit(3, newStages::incrementAndGet)).isInstanceOf(CancellationException.class);
            assertThatThrownBy(() -> result.get(100, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            assertThat(saved).isFalse();
            save.countDown();
            assertThatThrownBy(() -> result.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class).hasCause(failure);
            assertThat(batch.completedSuccessfully()).containsExactly(2);
            assertThat(saved).isTrue();
            assertThat(newStages).hasValue(0);
            assertThat(aborts).hasValue(1);
        } finally {
            fail.countDown(); save.countDown();
            caller.shutdownNow(); batch.close();
        }
    }

    @Test
    void ownerPreparationFailureBeforeAwaitAbortsFurtherStagesAndDrainsStartedWork() throws Exception {
        CountDownLatch started = new CountDownLatch(1), save = new CountDownLatch(1), aborted = new CountDownLatch(1);
        AtomicInteger aborts = new AtomicInteger(), newStages = new AtomicInteger();
        AtomicBoolean accepting = new AtomicBoolean(true), saved = new AtomicBoolean(), interrupted = new AtomicBoolean();
        BusinessException failure = new BusinessException(502, "下一集媒体准备失败");
        var caller = Executors.newSingleThreadExecutor();
        var batch = new OutlineEpisodeBatch<Integer>(running, 2, cancellation, () -> {
            aborts.incrementAndGet(); accepting.set(false); aborted.countDown();
        });
        try {
            Future<?> result = caller.submit(() -> {
                try (batch) {
                    batch.submit(1, () -> {
                        started.countDown();
                        try { await(save); }
                        catch (CancellationException stopped) { interrupted.set(true); throw stopped; }
                        saved.set(true);
                        if (accepting.get()) newStages.incrementAndGet();
                        return 1;
                    });
                    await(started);
                    throw failure;
                }
            });
            await(aborted);
            assertThatThrownBy(() -> batch.submit(2, newStages::incrementAndGet)).isInstanceOf(CancellationException.class);
            assertThatThrownBy(() -> result.get(100, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            assertThat(saved).isFalse();
            assertThat(interrupted).isFalse();
            save.countDown();
            assertThatThrownBy(() -> result.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class).hasCause(failure);
            assertThat(saved).isTrue();
            assertThat(newStages).hasValue(0);
            assertThat(aborts).hasValue(1);
        } finally { save.countDown(); caller.shutdownNow(); batch.close(); }
    }

    @Test
    void ownerProgressFailureAbortsBeforeCloseWaitsForInflightWork() throws Exception {
        CountDownLatch started = new CountDownLatch(1), release = new CountDownLatch(1), aborted = new CountDownLatch(1);
        BusinessException failure = new BusinessException(409, "进度保存失败");
        AtomicInteger aborts = new AtomicInteger();
        var caller = Executors.newSingleThreadExecutor();
        try {
            Future<?> result = caller.submit(() -> {
                try (var batch = new OutlineEpisodeBatch<Integer>(running, 1, cancellation,
                        () -> { aborts.incrementAndGet(); aborted.countDown(); })) {
                    batch.submit(1, () -> { started.countDown(); await(release); return 1; });
                    await(started);
                    return batch.await(message -> { throw failure; });
                }
            });
            await(aborted);
            assertThatThrownBy(() -> result.get(100, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            release.countDown();
            assertThatThrownBy(() -> result.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class).hasCause(failure);
            assertThat(aborts).hasValue(1);
        } finally { release.countDown(); caller.shutdownNow(); }
    }

    @Test
    void persistentStopRetainsWorkerRegistrationUntilCleanupReallyExitsAndPreventsMoreStages() throws Exception {
        CountDownLatch started = new CountDownLatch(2), interrupted = new CountDownLatch(2), cleanup = new CountDownLatch(1);
        AtomicInteger aborts = new AtomicInteger(), newStages = new AtomicInteger();
        AtomicReference<Throwable> ownerFailure = new AtomicReference<>();
        AtomicBoolean ownerInterrupted = new AtomicBoolean();
        var batch = new OutlineEpisodeBatch<Integer>(running, 2, cancellation, aborts::incrementAndGet);
        Thread owner = Thread.ofPlatform().unstarted(() -> {
            try (var scope = cancellation.enter(running); batch) {
                for (int episode = 1; episode <= 2; episode++) {
                    int value = episode;
                    batch.submit(episode, () -> {
                        started.countDown();
                        try { new CountDownLatch(1).await(); }
                        catch (InterruptedException expected) { interrupted.countDown(); }
                        awaitCleanup(cleanup);
                        store.requireRunning(running);
                        newStages.incrementAndGet();
                        return value;
                    });
                }
                batch.await(ignored -> {});
            } catch (Throwable failure) {
                ownerFailure.set(failure);
                ownerInterrupted.set(Thread.currentThread().isInterrupted());
            }
        });
        try {
            owner.start(); await(started);
            cancellation.stop("job"); await(interrupted);
            owner.join(5000);
            assertThat(owner.isAlive()).isFalse();
            assertThat(ownerFailure.get()).isInstanceOf(CancellationException.class);
            assertThat(batch.completedSuccessfully()).as("停止后仍在清理的任务不得提前发布结果").isEmpty();
            assertThat(ownerInterrupted).isTrue();
            assertThat(aborts).hasValue(1);
            assertThatThrownBy(() -> batch.submit(3, newStages::incrementAndGet)).isInstanceOf(CancellationException.class);
            cancellation.reconcile();
            verify(store, never()).finishStop(any(), anyBoolean());
            cleanup.countDown();
            batch.close(); // Wait for the real registered workers, not merely a cancelled Future.
            cancellation.reconcile();
            verify(store).finishStop(stopping, true);
            assertThat(newStages).hasValue(0);
        } finally {
            cleanup.countDown(); owner.interrupt(); owner.join(5000); batch.close();
        }
    }

    @Test
    void progressScopesRestoreOuterContextAndDoNotCaptureAnotherJobLeaseOrThread() throws Exception {
        List<String> outer = new ArrayList<>(), inner = new ArrayList<>();
        OutlineJob differentJob = job("other", "running", "lease");
        OutlineJob differentLease = job("job", "running", "new-lease");
        assertThat(OutlineEpisodeProgress.publish(running, "before")).isFalse();
        try (var capture = OutlineEpisodeProgress.capture(running, outer::add)) {
            assertThat(OutlineEpisodeProgress.publish(running, "outer-before")).isTrue();
            assertThat(OutlineEpisodeProgress.publish(differentJob, "wrong-job")).isFalse();
            assertThat(OutlineEpisodeProgress.publish(differentLease, "wrong-lease")).isFalse();
            AtomicBoolean childCaptured = new AtomicBoolean();
            Thread child = Thread.ofVirtual().start(() -> childCaptured.set(OutlineEpisodeProgress.publish(running, "child")));
            child.join(5000);
            assertThat(child.isAlive()).isFalse();
            assertThat(childCaptured).isFalse();
            try (var nested = OutlineEpisodeProgress.capture(differentLease, inner::add)) {
                assertThat(OutlineEpisodeProgress.publish(running, "wrong-nested-lease")).isFalse();
                assertThat(OutlineEpisodeProgress.publish(differentLease, "inner")).isTrue();
            }
            assertThat(OutlineEpisodeProgress.publish(running, "outer-after")).isTrue();
        }
        assertThat(OutlineEpisodeProgress.publish(running, "after")).isFalse();
        assertThat(outer).containsExactly("outer-before", "outer-after");
        assertThat(inner).containsExactly("inner");
    }

    private static void await(CountDownLatch latch) {
        try {
            if (!latch.await(5, TimeUnit.SECONDS)) throw new AssertionError("等待剧集批处理测试信号超时");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new CancellationException("批处理测试已中断");
        }
    }

    private static <T> List<T> awaitCompleted(OutlineEpisodeBatch<T> batch, int size) throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        List<T> values;
        do {
            values = batch.completedSuccessfully();
            if (values.size() == size) return values;
            Thread.sleep(10);
        } while (System.nanoTime() < deadline);
        throw new AssertionError("成功任务未按期发布到快照");
    }

    private static void awaitCleanup(CountDownLatch latch) {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        boolean done = false;
        while (!done && System.nanoTime() < deadline) {
            try { done = latch.await(100, TimeUnit.MILLISECONDS); }
            catch (InterruptedException ignored) { /* Native cleanup can outlive repeated stop signals. */ }
        }
        if (!done) throw new AssertionError("清理未退出");
    }

    private static OutlineJob job(String id, String status, String token) {
        return new OutlineJob(id, 11, 7, "original", status, "", null, null, 3L,
                new ObjectMapper().createObjectNode(), null, null, null, token, LocalDateTime.now());
    }

    private record Published(Thread thread, String message) { }
}
