package com.stonewu.fusion.service.outline.workflow;

import java.util.function.Consumer;
import java.util.function.Supplier;

/** 工作线程只更新本集进度，由等待窗口的主线程统一发布任务状态。 */
final class OutlineEpisodeProgress {
    private static final ThreadLocal<Context> CURRENT = new ThreadLocal<>();

    private OutlineEpisodeProgress() { }

    static Scope capture(OutlineJob job, Consumer<String> consumer) {
        Context previous = CURRENT.get();
        CURRENT.set(new Context(job.id(), job.workerToken(), consumer));
        return () -> {
            if (previous == null) CURRENT.remove(); else CURRENT.set(previous);
        };
    }

    static boolean publish(OutlineJob job, String message) {
        Context context = CURRENT.get();
        if (context == null || !context.jobId().equals(job.id()) || !context.workerToken().equals(job.workerToken()))
            return false;
        context.consumer().accept(message);
        return true;
    }

    static <T> Supplier<T> propagate(Supplier<T> operation) {
        Context captured = CURRENT.get();
        return () -> {
            Context previous = CURRENT.get();
            if (captured == null) CURRENT.remove(); else CURRENT.set(captured);
            try { return operation.get(); }
            finally {
                if (previous == null) CURRENT.remove(); else CURRENT.set(previous);
            }
        };
    }

    interface Scope extends AutoCloseable { @Override void close(); }
    private record Context(String jobId, String workerToken, Consumer<String> consumer) { }
}
