package com.stonewu.fusion.service.outline.workflow;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.util.Objects;
import java.util.concurrent.CancellationException;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

/** 所有大纲模型阶段共用一个预算；等待名额时仍响应任务停止和线程中断。 */
@Component
public class OutlineModelRequestBudget {
    private static final long CANCELLATION_POLL_MS = 100;
    private final Semaphore semaphore;
    private final AtomicInteger active = new AtomicInteger();

    public OutlineModelRequestBudget(@Value("${outline.workflow.model-concurrency:8}") int concurrency) {
        if (concurrency < 1 || concurrency > 16) {
            throw new IllegalArgumentException("outline.workflow.model-concurrency 必须在 1 到 16 之间");
        }
        semaphore = new Semaphore(concurrency, true);
    }

    public Permit acquire(Runnable cancellationCheck) {
        Objects.requireNonNull(cancellationCheck, "cancellationCheck");
        long started = System.nanoTime();
        while (true) {
            checkCancellation(cancellationCheck);
            try {
                // 有时限的版本遵守公平队列，不能替换成可能插队的无参 tryAcquire。
                if (!semaphore.tryAcquire(CANCELLATION_POLL_MS, TimeUnit.MILLISECONDS)) continue;
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                CancellationException cancelled = new CancellationException("等待大纲模型名额已中断");
                cancelled.initCause(interrupted);
                throw cancelled;
            }
            Permit permit = new Permit(TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started),
                    active.incrementAndGet());
            boolean admitted = false;
            try {
                // 等待结束和获槽之间可能发生取消，必须先归还名额再传播异常。
                checkCancellation(cancellationCheck);
                admitted = true;
                return permit;
            } finally {
                if (!admitted) permit.close();
            }
        }
    }

    private static void checkCancellation(Runnable cancellationCheck) {
        requireNotInterrupted();
        cancellationCheck.run();
        requireNotInterrupted();
    }

    private static void requireNotInterrupted() {
        if (Thread.currentThread().isInterrupted()) {
            throw new CancellationException("等待大纲模型名额已中断");
        }
    }

    public final class Permit implements AutoCloseable {
        private final long waitMs;
        private final int activeAtAdmission;
        private final AtomicBoolean closed = new AtomicBoolean();

        private Permit(long waitMs, int activeAtAdmission) {
            this.waitMs = waitMs;
            this.activeAtAdmission = activeAtAdmission;
        }

        public long waitMs() {
            return waitMs;
        }

        public int activeAtAdmission() {
            return activeAtAdmission;
        }

        @Override
        public void close() {
            if (closed.compareAndSet(false, true)) {
                active.decrementAndGet();
                semaphore.release();
            }
        }
    }
}
