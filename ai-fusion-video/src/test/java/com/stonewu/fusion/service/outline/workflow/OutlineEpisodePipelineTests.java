package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import org.junit.jupiter.api.Test;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class OutlineEpisodePipelineTests {
    private final OutlineJob job = new OutlineJob("job", 11, 7, "original", "running", "", null,
            null, 3L, new ObjectMapper().createObjectNode(), null, null, null, "lease", LocalDateTime.now());

    @Test
    void onlyOneEpisodeIsBufferedAndBackgroundProgressIsPublishedByTheAwaitingThread() throws Exception {
        OutlineEpisodePipeline pipeline = new OutlineEpisodePipeline(mock(OutlineWorkflowCancellation.class));
        List<String> progress = new ArrayList<>();
        List<Thread> progressThreads = new ArrayList<>();
        CountDownLatch prepared = new CountDownLatch(1), release = new CountDownLatch(1);
        try (var session = pipeline.open(job, (episode, gate, update) -> {
            update.accept("预取第" + episode + "集");
            prepared.countDown(); release.await();
            return episode;
        })) {
            session.prefetch(2);
            assertThat(prepared.await(5, TimeUnit.SECONDS)).isTrue();
            assertThatThrownBy(() -> session.prefetch(3)).hasMessageContaining("一个待处理集");
            assertThat(progress).isEmpty();
            release.countDown();
            assertThat(session.await(2, message -> { progress.add(message); progressThreads.add(Thread.currentThread()); })).isEqualTo(2);
            assertThat(progress).containsExactly("预取第2集");
            assertThat(progressThreads).containsOnly(Thread.currentThread());
        } finally { release.countDown(); }
    }

    @Test
    void ordinaryBodyFailureStopsFurtherSubmissionsAndDrainsAlreadyStartedCheckpoints() throws Exception {
        OutlineEpisodePipeline pipeline = new OutlineEpisodePipeline(mock(OutlineWorkflowCancellation.class));
        OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(3);
        var caller = Executors.newSingleThreadExecutor();
        CountDownLatch started = new CountDownLatch(3), release = new CountDownLatch(1);
        AtomicReference<OutlineEvidenceParallelism.SubmissionGate> gate = new AtomicReference<>();
        List<Integer> invoked = Collections.synchronizedList(new ArrayList<>());
        List<Integer> saved = Collections.synchronizedList(new ArrayList<>());
        BusinessException bodyFailure = new BusinessException(502, "正文失败");
        try {
            Future<?> output = caller.submit(() -> {
                try (var session = pipeline.open(job, (episode, submissions, update) -> {
                    gate.set(submissions);
                    return parallelism.map(List.of(0, 1, 2, 3, 4, 5), index -> {
                        invoked.add(index); started.countDown(); await(release);
                        saved.add(index); return index;
                    }, ignored -> {}, submissions);
                })) {
                    session.prefetch(2);
                    await(started);
                    throw bodyFailure;
                }
            });
            assertThat(started.await(5, TimeUnit.SECONDS)).isTrue();
            assertThatThrownBy(() -> output.get(200, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            assertThatThrownBy(() -> gate.get().requireOpen()).isInstanceOf(CancellationException.class);
            assertThat(saved).isEmpty();
            release.countDown();
            assertThatThrownBy(() -> output.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class).hasCause(bodyFailure);
            assertThat(invoked).containsExactlyInAnyOrder(0, 1, 2);
            assertThat(saved).containsExactlyInAnyOrder(0, 1, 2);
        } finally { release.countDown(); caller.shutdownNow(); parallelism.close(); }
    }

    @Test
    void prefetchFailureIsObservedOnlyWhenTheMainThreadConsumesThatEpisode() throws Exception {
        OutlineEpisodePipeline pipeline = new OutlineEpisodePipeline(mock(OutlineWorkflowCancellation.class));
        BusinessException failure = new BusinessException(502, "下一集证据失败");
        CountDownLatch failed = new CountDownLatch(1);
        try (var session = pipeline.open(job, (episode, gate, progress) -> {
            failed.countDown(); throw failure;
        })) {
            session.prefetch(2);
            assertThat(failed.await(5, TimeUnit.SECONDS)).isTrue();
            // 当前集仍可正常完成；没有跨线程把下一集异常抛进当前正文。
            assertThatThrownBy(() -> session.await(2, ignored -> {})).isSameAs(failure);
        }
    }

    @Test
    void persistentStopInterruptsThePrefetchScopeAndWaitsForItsActualExit() throws Exception {
        OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
        OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class));
        OutlineEpisodePipeline pipeline = new OutlineEpisodePipeline(cancellation);
        OutlineJob stopping = new OutlineJob(job.id(), job.projectId(), job.userId(), job.kind(), "stopping", "", null,
                null, job.modelId(), job.payload(), null, null, null, job.workerToken(), job.updatedAt());
        when(store.stop("job")).thenReturn(stopping);
        when(store.stopping()).thenReturn(List.of(stopping));
        when(store.get("job")).thenReturn(stopping);
        CountDownLatch started = new CountDownLatch(1), interrupted = new CountDownLatch(1), leave = new CountDownLatch(1);
        try (var session = pipeline.open(job, (episode, gate, progress) -> {
            started.countDown();
            try { new CountDownLatch(1).await(); }
            catch (InterruptedException expected) { interrupted.countDown(); }
            // 模拟实际清理仍需完成，不能提前以Future取消视为已停止。
            await(leave);
            return episode;
        })) {
            session.prefetch(2);
            assertThat(started.await(5, TimeUnit.SECONDS)).isTrue();
            cancellation.stop("job");
            assertThat(interrupted.await(5, TimeUnit.SECONDS)).isTrue();
            leave.countDown();
            assertThat(session.await(2, ignored -> {})).isEqualTo(2);
            cancellation.reconcile();
            verify(store).finishStop(stopping, true);
        } finally { leave.countDown(); }
    }

    private static void await(CountDownLatch latch) {
        try {
            if (!latch.await(5, TimeUnit.SECONDS)) throw new AssertionError("Timed out");
        } catch (InterruptedException failure) {
            Thread.currentThread().interrupt(); throw new CancellationException();
        }
    }
}
