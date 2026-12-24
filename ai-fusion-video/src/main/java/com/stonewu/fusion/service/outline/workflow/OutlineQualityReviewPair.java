package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;

import java.util.concurrent.CancellationException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.function.Supplier;

/** 两个独立审核共享同一稿件快照；退出前排空线程，不占用下一集证据的并发槽。 */
final class OutlineQualityReviewPair {
    private OutlineQualityReviewPair() { }

    static Reviews run(Supplier<JsonNode> factual, Supplier<JsonNode> narrative) {
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("大纲质量审核已中断");
        try (var executor = Executors.newFixedThreadPool(2, Thread.ofVirtual().name("outline-quality-", 0).factory())) {
            Future<JsonNode> facts = executor.submit(OutlineEpisodeProgress.propagate(factual)::get);
            Future<JsonNode> expression = executor.submit(OutlineEpisodeProgress.propagate(narrative)::get);
            // 普通异常也由 executor.close 等另一条在途审核保存检查点后退出。
            // 中断时 close 会中断并等待实际线程退出；模型 admission 仍由持久取消协调器清退。
            return new Reviews(await(facts), await(expression));
        }
    }

    private static JsonNode await(Future<JsonNode> result) {
        try {
            return result.get();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            CancellationException cancelled = new CancellationException("大纲质量审核已中断");
            cancelled.initCause(interrupted);
            throw cancelled;
        } catch (ExecutionException failed) {
            Throwable cause = failed.getCause();
            if (cause instanceof RuntimeException runtime) throw runtime;
            if (cause instanceof Error error) throw error;
            throw new IllegalStateException("大纲质量审核失败", cause);
        }
    }

    record Reviews(JsonNode factual, JsonNode narrative) { }
}
