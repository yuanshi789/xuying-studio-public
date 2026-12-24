package com.stonewu.fusion.service.outline.workflow;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.locks.LockSupport;
import java.util.function.BooleanSupplier;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

@Timeout(10)
class OutlineModelRequestBudgetTests {
    private static final Runnable NOT_CANCELLED = () -> {};

    @ParameterizedTest
    @ValueSource(ints = {-1, 0, 17, Integer.MAX_VALUE})
    void invalidConcurrencyFailsAtConstruction(int concurrency) {
        assertThatThrownBy(() -> new OutlineModelRequestBudget(concurrency))
                .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("model-concurrency");
    }

    @ParameterizedTest
    @ValueSource(ints = {1, 8, 16})
    void acceptsSupportedConcurrencyAndProvidesOnlyAdmissionMetrics(int concurrency) {
        OutlineModelRequestBudget budget = new OutlineModelRequestBudget(concurrency);
        List<OutlineModelRequestBudget.Permit> permits = new ArrayList<>();
        try {
            for (int i = 1; i <= concurrency; i++) {
                OutlineModelRequestBudget.Permit permit = budget.acquire(NOT_CANCELLED);
                permits.add(permit);
                assertThat(permit.activeAtAdmission()).isEqualTo(i);
                assertThat(permit.waitMs()).isNotNegative();
            }
        } finally {
            permits.forEach(OutlineModelRequestBudget.Permit::close);
        }
        try (var permit = budget.acquire(NOT_CANCELLED)) {
            assertThat(permit.activeAtAdmission()).isEqualTo(1);
        }
    }

    @Test
    void concurrentCallersNeverExceedTheSharedLimit() throws Exception {
        OutlineModelRequestBudget budget = new OutlineModelRequestBudget(2);
        ExecutorService workers = Executors.newFixedThreadPool(6);
        CountDownLatch firstWave = new CountDownLatch(2);
        CountDownLatch release = new CountDownLatch(1);
        AtomicInteger inside = new AtomicInteger();
        AtomicInteger peak = new AtomicInteger();
        List<Future<?>> results = new ArrayList<>();
        try {
            for (int i = 0; i < 6; i++) {
                results.add(workers.submit(() -> {
                    try (var permit = budget.acquire(NOT_CANCELLED)) {
                        assertThat(permit.activeAtAdmission()).isBetween(1, 2);
                        peak.accumulateAndGet(inside.incrementAndGet(), Math::max);
                        firstWave.countDown();
                        try { await(release); }
                        finally { inside.decrementAndGet(); }
                    }
                }));
            }
            await(firstWave);
            awaitCondition(() -> semaphore(budget).getQueueLength() == 4);
            assertThat(inside.get()).isEqualTo(2);
            release.countDown();
            for (Future<?> result : results) result.get(3, TimeUnit.SECONDS);
            assertThat(peak.get()).isEqualTo(2);
            assertThat(inside.get()).isZero();
            assertThat(semaphore(budget).availablePermits()).isEqualTo(2);
        } finally {
            release.countDown();
            shutdown(workers);
        }
    }

    @Test
    void queuedCallersAreAdmittedInFairOrder() throws Exception {
        OutlineModelRequestBudget budget = new OutlineModelRequestBudget(1);
        ExecutorService workers = Executors.newFixedThreadPool(2);
        OutlineModelRequestBudget.Permit occupied = budget.acquire(NOT_CANCELLED);
        List<Integer> order = new CopyOnWriteArrayList<>();
        try {
            assertThat(semaphore(budget).isFair()).isTrue();
            Future<?> first = workers.submit(() -> {
                try (var ignored = budget.acquire(NOT_CANCELLED)) { order.add(1); }
            });
            awaitCondition(() -> semaphore(budget).getQueueLength() == 1);
            Future<?> second = workers.submit(() -> {
                try (var ignored = budget.acquire(NOT_CANCELLED)) { order.add(2); }
            });
            awaitCondition(() -> semaphore(budget).getQueueLength() == 2);
            occupied.close();
            first.get(3, TimeUnit.SECONDS);
            second.get(3, TimeUnit.SECONDS);
            assertThat(order).containsExactly(1, 2);
        } finally {
            occupied.close();
            shutdown(workers);
        }
    }

    @Test
    void waitingCancellationPropagatesWithoutWaitingForTheOccupiedSlot() throws Exception {
        OutlineModelRequestBudget budget = new OutlineModelRequestBudget(1);
        ExecutorService workers = Executors.newSingleThreadExecutor();
        AtomicBoolean cancelled = new AtomicBoolean();
        CancellationException expected = new CancellationException("task stopped");
        try (var occupied = budget.acquire(NOT_CANCELLED)) {
            Future<?> result = workers.submit(() -> assertThatThrownBy(() -> budget.acquire(() -> {
                if (cancelled.get()) throw expected;
            })).isSameAs(expected));
            awaitCondition(() -> semaphore(budget).hasQueuedThreads());
            cancelled.set(true);
            result.get(3, TimeUnit.SECONDS);
            assertThat(semaphore(budget).availablePermits()).isZero();
        } finally {
            shutdown(workers);
        }
        assertThat(semaphore(budget).availablePermits()).isEqualTo(1);
    }

    @Test
    void interruptionDuringWaitPreservesTheSignalAndDoesNotLeakPermits() throws Exception {
        OutlineModelRequestBudget budget = new OutlineModelRequestBudget(1);
        ExecutorService workers = Executors.newSingleThreadExecutor();
        AtomicReference<Thread> waitingThread = new AtomicReference<>();
        try (var occupied = budget.acquire(NOT_CANCELLED)) {
            Future<?> result = workers.submit(() -> {
                waitingThread.set(Thread.currentThread());
                assertThatThrownBy(() -> budget.acquire(NOT_CANCELLED)).isInstanceOf(CancellationException.class);
                assertThat(Thread.currentThread().isInterrupted()).isTrue();
            });
            awaitCondition(() -> semaphore(budget).hasQueuedThreads());
            waitingThread.get().interrupt();
            result.get(3, TimeUnit.SECONDS);
            assertThat(semaphore(budget).availablePermits()).isZero();
        } finally {
            shutdown(workers);
        }
        assertThat(semaphore(budget).availablePermits()).isEqualTo(1);
    }

    @Test
    void cancellationImmediatelyAfterAdmissionReturnsTheSlotAndPropagatesTheSameFailure() {
        OutlineModelRequestBudget budget = new OutlineModelRequestBudget(1);
        AtomicInteger checks = new AtomicInteger();
        CancellationException expected = new CancellationException("cancelled at admission");
        assertThatThrownBy(() -> budget.acquire(() -> {
            if (checks.incrementAndGet() == 2) throw expected;
        })).isSameAs(expected);
        assertThat(semaphore(budget).availablePermits()).isEqualTo(1);
        try (var permit = budget.acquire(NOT_CANCELLED)) {
            assertThat(permit.activeAtAdmission()).isEqualTo(1);
        }
    }

    @Test
    void interruptedCancellationCallbackCannotAdmitOrClearTheSignal() {
        OutlineModelRequestBudget budget = new OutlineModelRequestBudget(1);
        AtomicInteger checks = new AtomicInteger();
        try {
            assertThatThrownBy(() -> budget.acquire(() -> {
                if (checks.incrementAndGet() == 2) Thread.currentThread().interrupt();
            })).isInstanceOf(CancellationException.class);
            assertThat(Thread.currentThread().isInterrupted()).isTrue();
            assertThat(semaphore(budget).availablePermits()).isEqualTo(1);
        } finally {
            Thread.interrupted();
        }
    }

    @Test
    void concurrentlyClosingAPermitOnlyReturnsOneSlot() throws Exception {
        OutlineModelRequestBudget budget = new OutlineModelRequestBudget(1);
        OutlineModelRequestBudget.Permit permit = budget.acquire(NOT_CANCELLED);
        ExecutorService workers = Executors.newFixedThreadPool(2);
        CountDownLatch ready = new CountDownLatch(2);
        CountDownLatch close = new CountDownLatch(1);
        List<Future<?>> results = new ArrayList<>();
        try {
            for (int i = 0; i < 2; i++) {
                results.add(workers.submit(() -> {
                    ready.countDown();
                    await(close);
                    permit.close();
                }));
            }
            await(ready);
            close.countDown();
            for (Future<?> result : results) result.get(3, TimeUnit.SECONDS);
            permit.close();
            assertThat(semaphore(budget).availablePermits()).isEqualTo(1);
            try (var next = budget.acquire(NOT_CANCELLED)) {
                assertThat(next.activeAtAdmission()).isEqualTo(1);
            }
        } finally {
            close.countDown();
            permit.close();
            shutdown(workers);
        }
    }

    private static Semaphore semaphore(OutlineModelRequestBudget budget) {
        return (Semaphore) ReflectionTestUtils.getField(budget, "semaphore");
    }

    private static void await(CountDownLatch latch) {
        try {
            assertThat(latch.await(3, TimeUnit.SECONDS)).isTrue();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new AssertionError(interrupted);
        }
    }

    private static void awaitCondition(BooleanSupplier condition) {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(3);
        while (!condition.getAsBoolean()) {
            assertThat(System.nanoTime()).isLessThan(deadline);
            LockSupport.parkNanos(TimeUnit.MILLISECONDS.toNanos(1));
        }
    }

    private static void shutdown(ExecutorService workers) throws InterruptedException {
        workers.shutdownNow();
        assertThat(workers.awaitTermination(3, TimeUnit.SECONDS)).isTrue();
    }
}
