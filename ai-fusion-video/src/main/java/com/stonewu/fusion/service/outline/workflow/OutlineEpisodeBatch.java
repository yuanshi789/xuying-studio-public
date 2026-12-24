package com.stonewu.fusion.service.outline.workflow;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Consumer;

/** 有界剧集工作窗口；结果按集返回，普通失败排空在途步骤，停止仍由持久取消协调器负责。 */
final class OutlineEpisodeBatch<T> implements AutoCloseable {
    private final OutlineJob job;
    private final OutlineWorkflowCancellation cancellation;
    private final Runnable abortSubmissions;
    private final int capacity;
    private final ExecutorService executor;
    private final List<Entry<T>> entries = new ArrayList<>();
    private final AtomicReference<Throwable> firstFailure = new AtomicReference<>();
    private final AtomicBoolean submissionsAborted = new AtomicBoolean();
    private volatile boolean closed;
    private boolean awaitCompleted;

    OutlineEpisodeBatch(OutlineJob job, int capacity, OutlineWorkflowCancellation cancellation, Runnable abortSubmissions) {
        this.job = job;
        this.capacity = capacity;
        this.cancellation = cancellation;
        this.abortSubmissions = abortSubmissions;
        if (capacity < 1 || capacity > 8) throw new IllegalArgumentException("剧集窗口必须在1到8之间");
        executor = Executors.newFixedThreadPool(capacity, Thread.ofVirtual().name("outline-episode-", 0).factory());
    }

    void submit(int episode, Callable<T> work) {
        if (closed || submissionsAborted.get() || firstFailure.get() != null)
            throw new CancellationException("剧集工作窗口已停止提交");
        if (entries.size() >= capacity || entries.stream().anyMatch(entry -> entry.episode() == episode))
            throw new IllegalStateException("剧集窗口容量或集号不合法");
        awaitCompleted = false;
        AtomicReference<String> progress = new AtomicReference<>("等待处理");
        Future<T> future = executor.submit(() -> {
            try (var scope = cancellation.enter(job);
                 var reporting = OutlineEpisodeProgress.capture(job, progress::set)) {
                if (submissionsAborted.get() || firstFailure.get() != null)
                    throw new CancellationException("剧集工作窗口已停止提交");
                return work.call();
            } catch (Exception | Error failure) {
                stopAfterFailure(failure);
                throw failure;
            }
        });
        entries.add(new Entry<>(episode, progress, future));
    }

    /** 仅由提交线程读取；只取 SUCCESS 且保持提交顺序，不等待在途任务，也不代表窗口依赖已经稳定。 */
    List<T> completedSuccessfully() {
        List<T> completed = new ArrayList<>();
        for (Entry<T> entry : entries) {
            if (entry.future().state() == Future.State.SUCCESS) completed.add(entry.future().resultNow());
        }
        return List.copyOf(completed);
    }

    List<T> await(Consumer<String> progress) throws Exception {
        try {
            String last = null;
            while (entries.stream().anyMatch(entry -> !entry.future().isDone())) {
                String latest = entries.stream().map(entry -> "第" + entry.episode() + "集："
                        + (entry.future().isDone() ? "已完成当前阶段" : entry.progress().get()))
                        .reduce((left, right) -> left + "；" + right).orElse("");
                if (!latest.equals(last)) { progress.accept(latest); last = latest; }
                Thread.sleep(100);
            }
            Throwable failure = firstFailure.get();
            if (failure instanceof Exception exception) throw exception;
            if (failure instanceof Error error) throw error;
            List<T> ordered = new ArrayList<>();
            for (Entry<T> entry : entries) {
                try { ordered.add(entry.future().get()); }
                catch (ExecutionException wrapped) {
                    if (wrapped.getCause() instanceof Exception exception) throw exception;
                    if (wrapped.getCause() instanceof Error error) throw error;
                    throw new IllegalStateException("剧集工作失败", wrapped.getCause());
                }
            }
            List<T> result = List.copyOf(ordered);
            awaitCompleted = true;
            return result;
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            CancellationException cancelled = new CancellationException("并行剧集处理已中断");
            cancelled.initCause(interrupted);
            stopAfterFailure(cancelled);
            executor.shutdownNow();
            throw cancelled;
        } catch (Exception | Error failure) {
            stopAfterFailure(failure);
            throw failure;
        }
    }

    @Override public void close() {
        closed = true;
        try {
            // 主线程可能在提交部分剧集后准备媒体失败，尚未进入await；先停新阶段再排空旧请求。
            if (!awaitCompleted) abort();
        } finally {
            if (Thread.currentThread().isInterrupted()) executor.shutdownNow();
            else {
                executor.shutdown();
                try {
                    while (!executor.awaitTermination(100, TimeUnit.MILLISECONDS)) { /* 排空已经登记的在途步骤。 */ }
                } catch (InterruptedException interrupted) {
                    executor.shutdownNow();
                    Thread.currentThread().interrupt();
                }
            }
        }
    }

    private void stopAfterFailure(Throwable failure) {
        firstFailure.compareAndSet(null, failure);
        try { abort(); }
        catch (RuntimeException | Error cleanupFailure) {
            if (cleanupFailure != failure) failure.addSuppressed(cleanupFailure);
        }
    }

    private void abort() {
        if (submissionsAborted.compareAndSet(false, true)) abortSubmissions.run();
    }

    private record Entry<T>(int episode, AtomicReference<String> progress, Future<T> future) { }
}
