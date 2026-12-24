package com.stonewu.fusion.service.outline.workflow;

import java.util.Objects;
import java.util.function.Consumer;

/** 仅新整集预取使用：后台阶段进度交给单槽，由主线程等待该集时发布。 */
final class OutlineWholeEpisodeProgress {
    private static final ThreadLocal<Context> CURRENT = new ThreadLocal<>();

    private OutlineWholeEpisodeProgress() { }

    static Scope capture(OutlineJob job, Consumer<String> consumer, OutlineEvidenceParallelism.SubmissionGate gate) {
        Context previous = CURRENT.get();
        CURRENT.set(new Context(job.id(), job.workerToken(), consumer, gate));
        return () -> {
            if (previous == null) CURRENT.remove(); else CURRENT.set(previous);
        };
    }

    /** true表示已被当前预取槽捕获；调用方不得再写公共任务进度。 */
    static boolean publish(OutlineJob job, String message) {
        Context context = CURRENT.get();
        if (context == null || !context.jobId().equals(job.id()) || !Objects.equals(context.workerToken(), job.workerToken()))
            return false;
        context.consumer().accept(message);
        return true;
    }

    /** 已在途请求可结束；预取槽关闭后拒绝模型阶段的新提交和自动重试。 */
    static void requireOpen(OutlineJob job) {
        Context context = CURRENT.get();
        if (context != null && context.jobId().equals(job.id()) && Objects.equals(context.workerToken(), job.workerToken()))
            context.gate().requireOpen();
    }

    interface Scope extends AutoCloseable { @Override void close(); }
    private record Context(String jobId, String workerToken, Consumer<String> consumer,
                           OutlineEvidenceParallelism.SubmissionGate gate) { }
}
