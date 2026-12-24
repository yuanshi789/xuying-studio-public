package com.stonewu.fusion.service.outline.workflow;

import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.junit.jupiter.api.Assertions.fail;

@Timeout(10)
class OutlineEvidenceParallelismTests {
    @ParameterizedTest
    @ValueSource(ints = {1, 2, 3, 4, 8, 12, 16})
    void boundsActualConcurrentOperationsAndReportsEveryCompletionOnTheCaller(int concurrency) throws Exception {
        OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(concurrency);
        ExecutorService caller = Executors.newSingleThreadExecutor();
        CountDownLatch firstWave = new CountDownLatch(concurrency);
        CountDownLatch release = new CountDownLatch(1);
        AtomicInteger active = new AtomicInteger();
        AtomicInteger maximum = new AtomicInteger();
        AtomicInteger invoked = new AtomicInteger();
        AtomicReference<Thread> callingThread = new AtomicReference<>();
        List<Thread> callbacks = new ArrayList<>();
        List<Integer> counts = new ArrayList<>();
        List<Integer> inputs = IntStream.range(0, 20).boxed().toList();
        try {
            Future<List<Integer>> output = caller.submit(() -> {
                callingThread.set(Thread.currentThread());
                return parallelism.map(inputs, item -> {
                    maximum.accumulateAndGet(active.incrementAndGet(), Math::max);
                    invoked.incrementAndGet();
                    firstWave.countDown();
                    try {
                        await(release);
                        return item * 10;
                    } finally {
                        active.decrementAndGet();
                    }
                }, count -> {
                    callbacks.add(Thread.currentThread());
                    counts.add(count);
                });
            });
            await(firstWave);
            assertThat(active.get()).isEqualTo(concurrency);
            assertThat(invoked.get()).isEqualTo(concurrency);
            release.countDown();
            assertThat(output.get(5, TimeUnit.SECONDS)).containsExactlyElementsOf(inputs.stream().map(i -> i * 10).toList());
            assertThat(maximum.get()).isEqualTo(concurrency);
            assertThat(invoked.get()).isEqualTo(inputs.size());
            assertThat(counts).containsExactlyElementsOf(IntStream.rangeClosed(1, inputs.size()).boxed().toList());
            assertThat(callbacks).allMatch(thread -> thread == callingThread.get());
        } finally {
            release.countDown();
            parallelism.close();
            caller.shutdownNow();
        }
    }

    @Test
    void simultaneousCallersShareTheSameGlobalExecutionLimitAndKeepTheirOwnResults() throws Exception {
        OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(3);
        ExecutorService callers = Executors.newFixedThreadPool(2);
        CountDownLatch entered = new CountDownLatch(2);
        CountDownLatch started = new CountDownLatch(3);
        CountDownLatch release = new CountDownLatch(1);
        AtomicInteger active = new AtomicInteger();
        AtomicInteger maximum = new AtomicInteger();
        AtomicInteger invoked = new AtomicInteger();
        List<Future<List<Integer>>> outputs = new ArrayList<>();
        try {
            for (int caller = 0; caller < 2; caller++) {
                int source = caller;
                outputs.add(callers.submit(() -> {
                    Thread owner = Thread.currentThread();
                    entered.countDown();
                    await(entered);
                    return parallelism.map(List.of(0, 1, 2, 3, 4), item -> {
                        maximum.accumulateAndGet(active.incrementAndGet(), Math::max);
                        invoked.incrementAndGet();
                        started.countDown();
                        try {
                            await(release);
                            return source * 10 + item;
                        } finally {
                            active.decrementAndGet();
                        }
                    }, count -> assertThat(Thread.currentThread()).isSameAs(owner));
                }));
            }
            await(started);
            assertThat(active.get()).isEqualTo(3);
            assertThat(invoked.get()).isEqualTo(3);
            release.countDown();
            assertThat(outputs.get(0).get(5, TimeUnit.SECONDS)).containsExactly(0, 1, 2, 3, 4);
            assertThat(outputs.get(1).get(5, TimeUnit.SECONDS)).containsExactly(10, 11, 12, 13, 14);
            assertThat(maximum.get()).isEqualTo(3);
            assertThat(invoked.get()).isEqualTo(10);
        } finally {
            release.countDown();
            parallelism.close();
            callers.shutdownNow();
        }
    }

    @Test
    void outOfOrderCompletionPreservesInputOrder() throws Exception {
        OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(3);
        ExecutorService caller = Executors.newSingleThreadExecutor();
        CountDownLatch started = new CountDownLatch(3);
        List<CountDownLatch> release = List.of(new CountDownLatch(1), new CountDownLatch(1), new CountDownLatch(1));
        List<Integer> completionOrder = Collections.synchronizedList(new ArrayList<>());
        Semaphore callbacks = new Semaphore(0);
        try {
            Future<List<String>> output = caller.submit(() -> parallelism.map(List.of(0, 1, 2), item -> {
                started.countDown();
                await(release.get(item));
                completionOrder.add(item);
                return "evidence-" + item;
            }, ignored -> callbacks.release()));
            await(started);
            for (int item : List.of(2, 1, 0)) {
                release.get(item).countDown();
                assertThat(callbacks.tryAcquire(5, TimeUnit.SECONDS)).isTrue();
            }
            assertThat(output.get(5, TimeUnit.SECONDS)).containsExactly("evidence-0", "evidence-1", "evidence-2");
            assertThat(completionOrder).containsExactly(2, 1, 0);
        } finally {
            release.forEach(CountDownLatch::countDown);
            parallelism.close();
            caller.shutdownNow();
        }
    }

    @Test
    void failureStopsNewWorkAndWaitsForInflightCheckpointsBeforeRethrowingTheSameException() throws Exception {
        OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(3);
        ExecutorService caller = Executors.newSingleThreadExecutor();
        CountDownLatch started = new CountDownLatch(3);
        CountDownLatch fail = new CountDownLatch(1);
        CountDownLatch save = new CountDownLatch(1);
        List<Integer> invoked = Collections.synchronizedList(new ArrayList<>());
        List<Integer> saved = Collections.synchronizedList(new ArrayList<>());
        List<Integer> counts = new ArrayList<>();
        BusinessException original = new BusinessException(429, "模型暂时繁忙");
        try {
            Future<List<Integer>> output = caller.submit(() -> parallelism.map(List.of(0, 1, 2, 3, 4, 5), item -> {
                invoked.add(item);
                started.countDown();
                if (item == 0) {
                    await(fail);
                    throw original;
                }
                await(save);
                saved.add(item);
                return item;
            }, counts::add));
            await(started);
            fail.countDown();
            assertThatThrownBy(() -> output.get(100, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            assertThat(saved).isEmpty();
            save.countDown();
            assertThatThrownBy(() -> output.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class).hasCause(original);
            assertThat(invoked).containsExactlyInAnyOrder(0, 1, 2);
            assertThat(saved).containsExactlyInAnyOrder(1, 2);
            assertThat(counts).containsExactly(1, 2);
        } finally {
            fail.countDown();
            save.countDown();
            parallelism.close();
            caller.shutdownNow();
        }
    }

    @Test
    void callbackFailureAlsoDrainsInflightWorkWithoutSchedulingTheRemainingItems() throws Exception {
        OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(3);
        ExecutorService caller = Executors.newSingleThreadExecutor();
        CountDownLatch started = new CountDownLatch(3);
        CountDownLatch first = new CountDownLatch(1);
        CountDownLatch others = new CountDownLatch(1);
        CountDownLatch callbackFailed = new CountDownLatch(1);
        List<Integer> invoked = Collections.synchronizedList(new ArrayList<>());
        List<Integer> saved = Collections.synchronizedList(new ArrayList<>());
        BusinessException original = new BusinessException(409, "租约已失效");
        try {
            Future<List<Integer>> output = caller.submit(() -> parallelism.map(List.of(0, 1, 2, 3), item -> {
                invoked.add(item);
                started.countDown();
                await(item == 0 ? first : others);
                saved.add(item);
                return item;
            }, count -> {
                if (count == 1) {
                    callbackFailed.countDown();
                    throw original;
                }
            }));
            await(started);
            first.countDown();
            await(callbackFailed);
            assertThat(output.isDone()).isFalse();
            others.countDown();
            assertThatThrownBy(() -> output.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class).hasCause(original);
            assertThat(invoked).containsExactlyInAnyOrder(0, 1, 2);
            assertThat(saved).containsExactlyInAnyOrder(0, 1, 2);
        } finally {
            first.countDown();
            others.countDown();
            parallelism.close();
            caller.shutdownNow();
        }
    }

    @Test
    void callerInterruptionCancelsInflightWorkAndPreservesTheInterruptFlag() throws Exception {
        OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(3);
        CountDownLatch started = new CountDownLatch(3);
        CountDownLatch interrupted = new CountDownLatch(3);
        CountDownLatch release = new CountDownLatch(1);
        AtomicReference<Throwable> failure = new AtomicReference<>();
        AtomicBoolean interruptFlag = new AtomicBoolean();
        Thread caller = Thread.ofPlatform().unstarted(() -> {
            try {
                parallelism.map(List.of(0, 1, 2, 3), item -> {
                    started.countDown();
                    try {
                        await(release);
                        return item;
                    } catch (CancellationException cancelled) {
                        interrupted.countDown();
                        throw cancelled;
                    }
                }, ignored -> {});
            } catch (Throwable caught) {
                failure.set(caught);
                interruptFlag.set(Thread.currentThread().isInterrupted());
            }
        });
        try {
            caller.start();
            await(started);
            caller.interrupt();
            caller.join(5000);
            assertThat(caller.isAlive()).isFalse();
            assertThat(failure.get()).isInstanceOf(CancellationException.class).hasCauseInstanceOf(InterruptedException.class);
            assertThat(interruptFlag).isTrue();
            await(interrupted);
        } finally {
            release.countDown();
            caller.interrupt();
            parallelism.close();
        }
    }

    @Test
    void closeInterruptsInflightWorkUnblocksCallersAndRejectsNewOperations() throws Exception {
        OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(3);
        ExecutorService caller = Executors.newSingleThreadExecutor();
        CountDownLatch started = new CountDownLatch(3);
        CountDownLatch interrupted = new CountDownLatch(3);
        CountDownLatch release = new CountDownLatch(1);
        try {
            Future<List<Integer>> output = caller.submit(() -> parallelism.map(List.of(0, 1, 2, 3), item -> {
                started.countDown();
                try {
                    await(release);
                    return item;
                } catch (CancellationException cancelled) {
                    interrupted.countDown();
                    throw cancelled;
                }
            }, ignored -> {}));
            await(started);
            parallelism.close();
            assertThatThrownBy(() -> output.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class)
                    .hasCauseInstanceOf(CancellationException.class);
            await(interrupted);
            assertThatThrownBy(() -> parallelism.map(List.of(1), item -> item, ignored -> {}))
                    .isInstanceOf(CancellationException.class);
        } finally {
            release.countDown();
            parallelism.close();
            caller.shutdownNow();
        }
    }

    @Test
    void emptyInputDoesNotRunOperationsOrCallbacks() {
        OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(3);
        try {
            assertThat(parallelism.map(List.of(), item -> fail("不应处理空列表"), count -> fail("不应报告完成"))).isEmpty();
        } finally {
            parallelism.close();
        }
    }

    @ParameterizedTest
    @ValueSource(ints = {-1, 0, 17, 100})
    void rejectsConcurrencyOutsideTheSupportedRange(int concurrency) {
        assertThatThrownBy(() -> new OutlineEvidenceParallelism(concurrency)).isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("1 到 16");
    }

    private static void await(CountDownLatch latch) {
        try {
            if (!latch.await(5, TimeUnit.SECONDS)) throw new AssertionError("等待并发测试信号超时");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new CancellationException("测试操作已中断");
        }
    }
}
