package com.stonewu.fusion.service.outline.workflow;

import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.util.concurrent.CancellationException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Consumer;

/** 单槽跨集预取：只准备下一集事实，正文和前文上下文仍由调用线程按集顺序生成。 */
@Component
@RequiredArgsConstructor
public class OutlineEpisodePipeline {
    private final OutlineWorkflowCancellation cancellation;

    public <T> Session<T> open(OutlineJob job, Preparation<T> preparation) {
        return new Session<>(job, preparation);
    }

    @FunctionalInterface
    public interface Preparation<T> {
        T prepare(int episode, OutlineEvidenceParallelism.SubmissionGate gate, Consumer<String> progress) throws Exception;
    }

    public final class Session<T> implements AutoCloseable {
        private final OutlineJob job;
        private final Preparation<T> preparation;
        private Pending<T> pending;
        private boolean closed;

        private Session(OutlineJob job, Preparation<T> preparation) {
            this.job = job; this.preparation = preparation;
        }

        public synchronized void prefetch(int episode) {
            if (closed || pending != null) throw new IllegalStateException("预取仅允许一个待处理集");
            OutlineEvidenceParallelism.SubmissionGate gate = new OutlineEvidenceParallelism.SubmissionGate();
            AtomicReference<String> progress = new AtomicReference<>();
            FutureTask<T> result = new FutureTask<>(() -> {
                try (var scope = cancellation.enter(job);
                     var messages = OutlineEpisodeProgress.capture(job, progress::set)) {
                    gate.requireOpen();
                    return preparation.prepare(episode, gate, progress::set);
                }
            });
            Thread thread = Thread.ofVirtual().name("outline-prefetch-" + episode).unstarted(result);
            pending = new Pending<>(episode, gate, progress, result, thread);
            thread.start();
        }

        /** 仅调用线程写任务进度；预取线程的消息保存在本槽中，不能覆盖当前正文进度。 */
        public T await(int episode, Consumer<String> progress) throws Exception {
            Pending<T> current;
            synchronized (this) {
                if (pending == null) prefetch(episode);
                current = pending;
                if (current.episode() != episode) throw new IllegalStateException("预取集号与当前集不匹配");
            }
            String lastProgress = null;
            while (true) {
                String latest = current.progress().get();
                if (latest != null && !latest.equals(lastProgress)) {
                    progress.accept(latest); lastProgress = latest;
                }
                try {
                    T result = current.result().get(100, TimeUnit.MILLISECONDS);
                    clear(current);
                    return result;
                } catch (TimeoutException waiting) {
                    // 短周期读取后台进度，仍由主线程统一发布。
                } catch (ExecutionException failed) {
                    clear(current);
                    Throwable cause = failed.getCause();
                    if (cause instanceof Exception exception) throw exception;
                    if (cause instanceof Error error) throw error;
                    throw new IllegalStateException("预取失败", cause);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    CancellationException cancelled = new CancellationException("大纲预取等待已中断");
                    cancelled.initCause(interrupted);
                    throw cancelled;
                }
            }
        }

        /** 可由其他阶段的失败回调调用；与prefetch共用锁，不等待在途媒体处理。 */
        public synchronized void stopSubmissions() {
            closed = true;
            if (pending != null) pending.gate().stop();
        }

        private synchronized void clear(Pending<T> completed) {
            if (pending == completed) pending = null;
        }

        @Override
        public void close() {
            Pending<T> current;
            synchronized (this) {
                stopSubmissions();
                current = pending;
            }
            if (current == null) return;
            // 普通失败：禁止新增证据请求，排空在途工作再由 Worker 发布 failed。
            // 用户停止：线程/真实模型由持久取消协调器统一收尾，不能用 Future.cancel 假装完成。
            if (Thread.currentThread().isInterrupted()) {
                current.thread().interrupt();
                return;
            }
            try { current.thread().join(); }
            catch (InterruptedException interrupted) {
                current.thread().interrupt();
                Thread.currentThread().interrupt();
            }
        }
    }

    private record Pending<T>(int episode, OutlineEvidenceParallelism.SubmissionGate gate,
                              AtomicReference<String> progress, FutureTask<T> result, Thread thread) { }
}
