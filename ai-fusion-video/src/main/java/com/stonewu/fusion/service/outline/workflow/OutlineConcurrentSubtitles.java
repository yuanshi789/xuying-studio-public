package com.stonewu.fusion.service.outline.workflow;

import com.stonewu.fusion.service.outline.OutlineSubtitleClient;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient.Transcript;

import java.nio.file.Path;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

/** 一集的OCR与语音/抽帧重叠执行；未按真实时长校验的响应不能成为媒体检查点。 */
final class OutlineConcurrentSubtitles implements AutoCloseable {
    private final ExecutorService executor = Executors.newSingleThreadExecutor(Thread.ofVirtual().name("outline-subtitles-").factory());
    private final Future<Transcript> result;
    private volatile long elapsedMs;

    OutlineConcurrentSubtitles(OutlineJob job, Path video, OutlineSubtitleClient subtitles,
            OutlineWorkflowCancellation cancellation) {
        var operation = OutlineEpisodeProgress.propagate(() -> {
            long started = System.nanoTime();
            try (var scope = cancellation.enter(job)) { return subtitles.recognize(video); }
            finally { elapsedMs = (System.nanoTime() - started) / 1_000_000; }
        });
        result = executor.submit(operation::get);
    }

    long elapsedMs() { return elapsedMs; }

    Transcript await(OutlineSubtitleClient subtitles, double duration) {
        try { return subtitles.validate(result.get(), duration); }
        catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            CancellationException cancelled = new CancellationException("字幕识别等待已中断");
            cancelled.initCause(interrupted);
            throw cancelled;
        } catch (ExecutionException failure) {
            if (failure.getCause() instanceof RuntimeException runtime) throw runtime;
            if (failure.getCause() instanceof Error error) throw error;
            throw new IllegalStateException("字幕识别失败", failure.getCause());
        }
    }

    @Override public void close() { executor.close(); }
}
