package com.stonewu.fusion.service.outline.workflow;

import java.util.List;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CancellationException;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Consumer;

/** 顺序准备原始素材，有界预取后续剧集；写作/重验等待期间媒体和证据仍能推进。 */
final class OutlineEpisodePreparationQueue<T> implements AutoCloseable {
    private final List<Integer> episodes;
    private final ArrayBlockingQueue<Prepared<T>> completed;
    private final Semaphore capacity;
    private final Runnable stopPreparationSubmissions;
    private final OutlineEvidenceParallelism.SubmissionGate gate = new OutlineEvidenceParallelism.SubmissionGate();
    private final AtomicReference<String> progress = new AtomicReference<>();
    private final AtomicReference<Throwable> failure = new AtomicReference<>();
    private final Thread worker;
    private volatile boolean closed;
    private int consumed;

    OutlineEpisodePreparationQueue(OutlineJob job, List<Integer> episodes, int limit,
            OutlineWorkflowCancellation cancellation, Runnable stopPreparationSubmissions,
            OutlineEpisodePipeline.Preparation<T> preparation) {
        if (limit < 1 || limit > 8) throw new IllegalArgumentException("证据预取窗口必须在1到8之间");
        if (episodes.stream().distinct().count() != episodes.size()) throw new IllegalArgumentException("预取集号不能重复");
        this.episodes = List.copyOf(episodes);
        this.stopPreparationSubmissions = stopPreparationSubmissions;
        completed = new ArrayBlockingQueue<>(limit);
        capacity = new Semaphore(limit);
        worker = Thread.ofVirtual().name("outline-preparation-queue").unstarted(() -> {
            try (var scope = cancellation.enter(job);
                 var messages = OutlineEpisodeProgress.capture(job, progress::set)) {
                for (int episode : this.episodes) {
                    capacity.acquire();
                    if (closed) return;
                    gate.requireOpen();
                    T value = preparation.prepare(episode, gate, progress::set);
                    // 生产者最多持有limit个未消费结果（包含正在准备的一个）。
                    completed.add(new Prepared<>(episode, value));
                }
            } catch (Throwable error) {
                failure.compareAndSet(null, error);
            }
        });
        worker.start();
    }

    T await(int episode, Consumer<String> reporting) throws Exception {
        if (consumed >= episodes.size() || episodes.get(consumed) != episode)
            throw new IllegalStateException("必须按原集号顺序消费预取证据");
        String last = null;
        try {
            while (true) {
                if (closed) throw new CancellationException("证据预取已关闭");
                Prepared<T> result = completed.poll(100, TimeUnit.MILLISECONDS);
                if (result != null) {
                    if (result.episode() != episode) throw new IllegalStateException("预取结果集号错位");
                    consumed++;
                    capacity.release();
                    return result.value();
                }
                Throwable error = failure.get();
                if (error instanceof Exception exception) throw exception;
                if (error instanceof Error fatal) throw fatal;
                String latest = progress.get();
                if (latest != null && !latest.equals(last)) { reporting.accept(latest); last = latest; }
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            CancellationException cancelled = new CancellationException("证据预取等待已中断");
            cancelled.initCause(interrupted);
            throw cancelled;
        }
    }

    /** 失败回调只关闭新增阶段；真实执行线程仍由close排空。 */
    void stopSubmissions() {
        synchronized (gate) {
            if (closed) return;
            closed = true;
            gate.stop();
            stopPreparationSubmissions.run();
            capacity.release();
        }
    }

    @Override public void close() {
        stopSubmissions();
        if (Thread.currentThread().isInterrupted()) {
            worker.interrupt();
            return;
        }
        try { worker.join(); }
        catch (InterruptedException interrupted) {
            worker.interrupt();
            Thread.currentThread().interrupt();
        }
    }

    private record Prepared<T>(int episode, T value) { }
}
