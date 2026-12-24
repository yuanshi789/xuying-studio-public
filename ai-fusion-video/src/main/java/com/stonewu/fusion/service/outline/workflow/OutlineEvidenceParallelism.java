package com.stonewu.fusion.service.outline.workflow;

import jakarta.annotation.PreDestroy;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Objects;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorCompletionService;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Function;
import java.util.function.IntConsumer;

/** 所有证据调用方共享有界执行器；失败后等待本批在途块保存检查点，再把原异常交给工作流。 */
@Component
public class OutlineEvidenceParallelism {
    private final int concurrency;
    private final ExecutorService executor;
    private final Object lifecycle = new Object();
    private final Set<Future<?>> active = ConcurrentHashMap.newKeySet();
    private volatile boolean closed;

    public OutlineEvidenceParallelism(@Value("${outline.workflow.evidence-concurrency:3}") int concurrency) {
        if (concurrency < 1 || concurrency > 16) {
            throw new IllegalArgumentException("outline.workflow.evidence-concurrency 必须在 1 到 16 之间");
        }
        this.concurrency = concurrency;
        // 各 map 最多提交 concurrency 个在途项，所有调用方实际执行总数仍受同一线程池上限约束。
        this.executor = Executors.newFixedThreadPool(concurrency,
                Thread.ofVirtual().name("outline-evidence-", 0).factory());
    }

    /**
     * operation 只处理当前块并独立保存检查点；结果按输入顺序返回。
     * onCompleted 在调用线程收到成功块数，不会由并发任务同时修改工作流状态。
     */
    public <I, O> List<O> map(List<I> items, Function<I, O> operation, IntConsumer onCompleted) {
        return map(items, operation, onCompleted, new SubmissionGate());
    }

    public <I, O> List<O> map(List<I> items, Function<I, O> operation, IntConsumer onCompleted, SubmissionGate gate) {
        Objects.requireNonNull(gate, "gate");
        gate.requireOpen();
        Objects.requireNonNull(items, "items");
        Objects.requireNonNull(operation, "operation");
        Objects.requireNonNull(onCompleted, "onCompleted");
        List<I> inputs = new ArrayList<>(items);
        if (inputs.isEmpty()) return List.of();

        List<O> results = new ArrayList<>(Collections.nCopies(inputs.size(), null));
        ExecutorCompletionService<IndexedResult<O>> completions = new ExecutorCompletionService<>(executor);
        List<Future<IndexedResult<O>>> submitted = new ArrayList<>();
        AtomicReference<Throwable> firstFailure = new AtomicReference<>();
        int next = 0;
        int pending = 0;
        int succeeded = 0;
        try {
            while (next < inputs.size() && pending < concurrency && firstFailure.get() == null) {
                Future<IndexedResult<O>> future = submit(completions,
                        operationFor(next, inputs.get(next), operation, firstFailure), firstFailure, gate);
                if (future == null) break;
                submitted.add(future);
                next++;
                pending++;
            }
            while (pending > 0) {
                ensureOpen();
                // shutdownNow 可能移除尚未执行的完成队列包装任务，定时检查关闭状态避免永久等待。
                Future<IndexedResult<O>> completed = completions.poll(100, TimeUnit.MILLISECONDS);
                if (completed == null) continue;
                pending--;
                active.remove(completed);
                try {
                    IndexedResult<O> result = completed.get();
                    results.set(result.index(), result.value());
                    onCompleted.accept(++succeeded);
                } catch (ExecutionException failure) {
                    rememberFailure(firstFailure, failure.getCause());
                } catch (RuntimeException | Error failure) {
                    rememberFailure(firstFailure, failure);
                }
                if (next < inputs.size() && firstFailure.get() == null) {
                    Future<IndexedResult<O>> future = submit(completions,
                            operationFor(next, inputs.get(next), operation, firstFailure), firstFailure, gate);
                    if (future != null) {
                        submitted.add(future);
                        next++;
                        pending++;
                    }
                }
            }
            rethrow(firstFailure.get());
            gate.requireOpen();
            return results;
        } catch (InterruptedException interrupted) {
            submitted.forEach(future -> future.cancel(true));
            Thread.currentThread().interrupt();
            CancellationException cancelled = new CancellationException("大纲证据处理已中断");
            cancelled.initCause(interrupted);
            throw cancelled;
        } catch (RuntimeException | Error failure) {
            submitted.forEach(future -> future.cancel(true));
            throw failure;
        } finally {
            submitted.forEach(active::remove);
        }
    }

    private <I, O> Callable<IndexedResult<O>> operationFor(int index, I item, Function<I, O> operation,
                                                          AtomicReference<Throwable> firstFailure) {
        var scoped = OutlineEpisodeProgress.propagate(() -> operation.apply(item));
        return () -> {
            try {
                return new IndexedResult<>(index, scoped.get());
            } catch (RuntimeException | Error failure) {
                // 在执行线程立即记录失败，不等待调用线程从完成队列读取，阻止继续填充空槽。
                rememberFailure(firstFailure, failure);
                throw failure;
            }
        };
    }

    private <O> Future<IndexedResult<O>> submit(ExecutorCompletionService<IndexedResult<O>> completions,
                                               Callable<IndexedResult<O>> operation,
                                               AtomicReference<Throwable> firstFailure, SubmissionGate gate) {
        synchronized (gate) {
            if (gate.stopped) return null;
            return submitOpen(completions, operation, firstFailure);
        }
    }

    private <O> Future<IndexedResult<O>> submitOpen(ExecutorCompletionService<IndexedResult<O>> completions,
                                                   Callable<IndexedResult<O>> operation,
                                                   AtomicReference<Throwable> firstFailure) {
        synchronized (firstFailure) {
            // 与失败记录共用锁，避免检查成功之后、提交之前出现失败仍继续调度。
            if (firstFailure.get() != null) return null;
            synchronized (lifecycle) {
                ensureOpen();
                Future<IndexedResult<O>> future = completions.submit(operation);
                active.add(future);
                return future;
            }
        }
    }

    private static void rememberFailure(AtomicReference<Throwable> firstFailure, Throwable failure) {
        synchronized (firstFailure) {
            firstFailure.compareAndSet(null, failure);
        }
    }

    private void ensureOpen() {
        if (closed) throw new CancellationException("大纲证据处理已停止");
    }

    private static void rethrow(Throwable failure) {
        if (failure instanceof RuntimeException runtime) throw runtime;
        if (failure instanceof Error error) throw error;
        if (failure != null) throw new IllegalStateException("大纲证据处理失败", failure);
    }

    @PreDestroy
    public void close() {
        synchronized (lifecycle) {
            closed = true;
            active.forEach(future -> future.cancel(true));
            executor.shutdownNow();
        }
    }

    /** 与提交共用锁，stop 返回后不再接受新块；已经提交的调用照常保存检查点。 */
    public static final class SubmissionGate {
        private boolean stopped;
        public synchronized void stop() { stopped = true; }
        public synchronized void requireOpen() {
            if (stopped) throw new CancellationException("预取已停止继续调度");
        }
    }

    private record IndexedResult<O>(int index, O value) {}
}
