package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Consumer;

/** 一个原宽准备线程、两路字幕；完整写审使用固定窗口，异常先关入口再排空实际线程。 */
final class OutlineWholeEpisodeParallel<T> implements AutoCloseable {
    static final String VERSION = "frozen-prefix-v1";
    private final OutlineJob job;
    private final List<Integer> episodes;
    private final int width;
    private final OutlineWorkflowCancellation cancellation;
    private final OutlineEvidenceParallelism.SubmissionGate gate = new OutlineEvidenceParallelism.SubmissionGate();
    private final AtomicReference<Throwable> failure = new AtomicReference<>();
    private final AtomicReference<String> preparationProgress = new AtomicReference<>("准备原片");
    private final ConcurrentHashMap<Integer, Task<T>> prepared = new ConcurrentHashMap<>();
    private final List<Thread> threads = new ArrayList<>();
    private final Semaphore capacity;
    private final Semaphore media = new Semaphore(1, true);
    private final Semaphore transcriptions = new Semaphore(2, true);
    private final Thread producer;
    private volatile boolean closing;
    private int consumed;

    static int concurrency(JsonNode payload) {
        boolean version = payload.has("wholeEpisodeParallelVersion"), count = payload.has("wholeEpisodeConcurrency");
        if (!version && !count) return 1;
        if (!version || !count || !payload.path("wholeEpisodeParallelVersion").isTextual()
                || !VERSION.equals(payload.path("wholeEpisodeParallelVersion").asText())
                || !payload.path("wholeEpisodeConcurrency").isIntegralNumber()
                || !payload.path("wholeEpisodeConcurrency").canConvertToInt())
            throw new BusinessException(409, "整集并行配置版本无效，已保留原任务");
        int width = payload.path("wholeEpisodeConcurrency").asInt();
        if (width < 1 || width > 8) throw new BusinessException(409, "整集并行窗口必须在1到8之间");
        return width;
    }

    OutlineWholeEpisodeParallel(OutlineJob job, List<Integer> episodes, int width,
            OutlineWorkflowCancellation cancellation, Preparation<T> raw, Transcription<T> transcription) {
        if (width < 1 || width > 8 || episodes.isEmpty() || episodes.stream().distinct().count() != episodes.size())
            throw new IllegalArgumentException("整集并行准备配置无效");
        this.job = job; this.episodes = List.copyOf(episodes); this.width = width; this.cancellation = cancellation;
        // 限制未消费素材（含解码/转录中的素材）；当前写审窗口另有最多width份素材。
        capacity = new Semaphore(width + 2, true);
        producer = Thread.ofVirtual().name("outline-whole-prepare").unstarted(() -> {
            try (var scope = cancellation.enter(job);
                 var reporting = OutlineWholeEpisodeProgress.capture(job, preparationProgress::set, gate)) {
                for (int episode : this.episodes) {
                    acquire(capacity);
                    requireOpen();
                    T material = media(() -> raw.prepare(episode));
                    requireOpen();
                    acquire(transcriptions);
                    boolean submitted = false;
                    try {
                        Task<T> task = task("outline-whole-subtitle-" + episode,
                                () -> transcription.transcribe(episode, material), transcriptions::release);
                        if (prepared.putIfAbsent(episode, task) != null) throw new IllegalStateException("重复准备剧集");
                        start(task.thread());
                        submitted = true;
                    } finally {
                        if (!submitted) transcriptions.release();
                    }
                }
            } catch (Throwable error) { failed(error); }
        });
        producer.start();
    }

    void stopSubmissions() { gate.stop(); }

    OutlineWholeEpisodeProgress.Scope capture(Consumer<String> progress) {
        return OutlineWholeEpisodeProgress.capture(job, progress, gate);
    }

    T awaitPrepared(int episode, Consumer<String> progress) throws Exception {
        if (consumed >= episodes.size() || episodes.get(consumed) != episode)
            throw new IllegalStateException("素材必须按原集号消费");
        String last = null;
        while (true) {
            requireOpen();
            Task<T> task = prepared.get(episode);
            if (task != null) {
                T result = await(task, progress);
                prepared.remove(episode, task);
                consumed++;
                capacity.release();
                return result;
            }
            String current = preparationProgress.get();
            if (!current.equals(last)) { progress.accept(current); last = current; }
            Thread.sleep(50);
        }
    }

    <R> List<R> window(List<Integer> selected, Work<T, R> work, Consumer<String> progress) throws Exception {
        if (selected.isEmpty() || selected.size() > width) throw new IllegalArgumentException("写审窗口大小无效");
        List<Task<R>> tasks = new ArrayList<>();
        try {
            for (int episode : selected) {
                T material = awaitPrepared(episode, progress);
                Task<R> task = task("outline-whole-episode-" + episode, () -> work.run(episode, material), () -> { });
                tasks.add(task);
                start(task.thread());
            }
            List<R> results = new ArrayList<>();
            for (int index = 0; index < tasks.size(); index++) {
                final int episode = selected.get(index);
                results.add(await(tasks.get(index), message -> progress.accept("第" + episode + "集：" + message)));
            }
            requireOpen();
            return List.copyOf(results);
        } catch (Exception | Error error) {
            failed(error);
            throw error;
        }
    }

    private <R> Task<R> task(String name, CheckedWork<R> work, Runnable settled) {
        AtomicReference<String> progress = new AtomicReference<>("等待处理");
        FutureTask<R> result = new FutureTask<>(() -> {
            try (var scope = cancellation.enter(job);
                 var reporting = OutlineWholeEpisodeProgress.capture(job, progress::set, gate)) {
                requireOpen();
                return work.run();
            } catch (Exception | Error error) {
                failed(error);
                throw error;
            } finally { settled.run(); }
        });
        return new Task<>(Thread.ofVirtual().name(name).unstarted(result), result, progress);
    }

    private void start(Thread thread) {
        synchronized (gate) {
            requireOpen();
            synchronized (threads) { threads.add(thread); }
            thread.start();
        }
    }

    private <R> R await(Task<R> task, Consumer<String> reporting) throws Exception {
        String last = null;
        while (true) {
            requireOpen();
            String current = task.progress().get();
            if (!current.equals(last)) { reporting.accept(current); last = current; }
            try {
                R value = task.result().get(50, TimeUnit.MILLISECONDS);
                // FutureTask完成早于虚拟线程退出；先join，再移除会持有outcome/原图的线程。
                task.thread().join();
                synchronized (threads) { threads.remove(task.thread()); }
                return value;
            }
            catch (TimeoutException waiting) { /* 短周期检查故障与停止，不取消真实工作。 */ }
            catch (ExecutionException wrapped) {
                if (wrapped.getCause() instanceof Exception error) throw error;
                if (wrapped.getCause() instanceof Error error) throw error;
                throw new IllegalStateException("整集并行子步骤失败", wrapped.getCause());
            }
        }
    }

    <R> R media(CheckedWork<R> operation) throws Exception {
        acquire(media);
        try { requireOpen(); return operation.run(); }
        finally { media.release(); }
    }

    private void acquire(Semaphore semaphore) throws InterruptedException {
        while (true) {
            requireOpen();
            if (semaphore.tryAcquire(50, TimeUnit.MILLISECONDS)) {
                try { requireOpen(); return; }
                catch (RuntimeException | Error error) { semaphore.release(); throw error; }
            }
        }
    }

    private void requireOpen() {
        Throwable error = failure.get();
        if (error != null) {
            if (error instanceof RuntimeException runtime) throw runtime;
            if (error instanceof Error fatal) throw fatal;
            throw new IllegalStateException("整集并行子步骤失败，已保留检查点", error);
        }
        gate.requireOpen();
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("整集并行已中断");
    }

    private void failed(Throwable error) {
        if (!closing) failure.compareAndSet(null, error);
        gate.stop();
    }

    /** 不使用Future.cancel当成排空；关闭后必须等已启动线程真实退出。 */
    @Override public void close() {
        closing = true;
        gate.stop();
        boolean interrupted = Thread.interrupted();
        if (interrupted) interruptWorkers();
        while (producer.isAlive()) {
            try { producer.join(); }
            catch (InterruptedException error) { interrupted = true; interruptWorkers(); }
        }
        List<Thread> pending;
        synchronized (threads) { pending = List.copyOf(threads); }
        for (Thread thread : pending) while (thread.isAlive()) {
            try { thread.join(); }
            catch (InterruptedException error) { interrupted = true; interruptWorkers(); }
        }
        // 已join所有线程，此时才可丢弃尚未消费结果和线程对FutureTask的强引用。
        synchronized (threads) { threads.clear(); }
        prepared.clear();
        if (interrupted) Thread.currentThread().interrupt();
    }

    private void interruptWorkers() {
        producer.interrupt();
        synchronized (threads) { threads.forEach(Thread::interrupt); }
    }

    @FunctionalInterface interface Preparation<T> { T prepare(int episode) throws Exception; }
    @FunctionalInterface interface Transcription<T> { T transcribe(int episode, T material) throws Exception; }
    @FunctionalInterface interface Work<T, R> { R run(int episode, T material) throws Exception; }
    @FunctionalInterface interface CheckedWork<R> { R run() throws Exception; }
    private record Task<T>(Thread thread, FutureTask<T> result, AtomicReference<String> progress) { }
}
