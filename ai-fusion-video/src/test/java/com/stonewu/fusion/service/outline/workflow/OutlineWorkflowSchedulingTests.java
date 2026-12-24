package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient;
import com.stonewu.fusion.service.outline.OutlineSubtitleFrameProcessor;
import com.stonewu.fusion.service.outline.OutlineVideoEvidenceProcessor;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

import java.time.Duration;
import java.time.LocalDateTime;
import java.util.Map;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Real worker threads and cancellation scopes; only persistence and model execution are controlled. */
class OutlineWorkflowSchedulingTests {
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineCodexClient codex = mock(OutlineCodexClient.class);
    private final OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class));
    private final Map<String, OutlineJob> jobs = new ConcurrentHashMap<>();
    private final OutlineJob original = job("original-1", "original", "running");
    private final OutlineJob replacement = job("replacement-1", "replacement", "running");
    private final OutlineWorkflowWorker worker;

    OutlineWorkflowSchedulingTests() {
        ReflectionTestUtils.setField(cancellation, "codex", codex);
        worker = spy(new OutlineWorkflowWorker(store, mock(OutlineWorkflowFiles.class), mock(OutlineWorkflowDocuments.class),
                mock(OutlineWorkflowModelRunner.class), mock(OutlineEvidenceParallelism.class), mock(OutlineWorkflowLengthRepair.class),
                mock(OutlineVideoEvidenceProcessor.class), mock(OutlineWorkbookProcessor.class), mock(MediaStorageService.class),
                mock(ProjectService.class), mapper, cancellation, new OutlineEpisodePipeline(cancellation),
                mock(OutlineWorkflowQuality.class), mock(OutlineSubtitleClient.class), mock(OutlineSubtitleFrameProcessor.class),
                mock(OutlineActionGapReview.class), new OutlineEpisodeConcurrency(1)));
        ReflectionTestUtils.setField(worker, "capacity", new OutlineWorkflowCapacity(1, 1));
        jobs.put(original.id(), original);
        jobs.put(replacement.id(), replacement);
        when(store.claim(eq("original"), anySet())).thenReturn(original, (OutlineJob) null);
        when(store.claim(eq("replacement"), anySet())).thenReturn(replacement, (OutlineJob) null);
        when(store.get(anyString())).thenAnswer(call -> jobs.get(call.getArgument(0, String.class)));
        doAnswer(call -> {
            requireRunning(call.getArgument(0));
            return null;
        }).when(store).requireRunning(any());
        doAnswer(call -> {
            requireRunning(call.getArgument(0));
            return null;
        }).when(store).progress(any(), anyString());
        when(store.stopping()).thenAnswer(call -> jobs.values().stream().filter(job -> job.status().equals("stopping")).toList());
        when(store.stop(anyString())).thenAnswer(call -> {
            String id = call.getArgument(0);
            return jobs.computeIfPresent(id, (key, value) -> withStatus(value, "stopping"));
        });
        when(codex.quiesce(any())).thenReturn(true);
        doAnswer(call -> {
            OutlineJob job = call.getArgument(0);
            jobs.put(job.id(), withStatus(job, "stopped"));
            return null;
        }).when(store).finishStop(any(), anyBoolean());
        doAnswer(call -> {
            OutlineJob job = call.getArgument(0);
            jobs.put(job.id(), withStatus(job, call.getArgument(1)));
            return null;
        }).when(store).finish(any(), anyString(), nullable(String.class), any(), any(), nullable(String.class));
    }

    @AfterEach
    void shutdown() {
        worker.close();
        await().atMost(Duration.ofSeconds(5)).until(this::idle);
    }

    @Test
    void startsBothKindsTogetherButDoesNotAdmitAnotherJobOfEitherKind() throws Exception {
        CountDownLatch entered = new CountDownLatch(2);
        doAnswer(call -> { entered.countDown(); new CountDownLatch(1).await(); return null; }).when(worker).execute(any());
        worker.dispatch();
        assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();

        worker.dispatch();
        worker.dispatch();
        worker.heartbeat();

        verify(store, times(1)).claim(eq("original"), anySet());
        verify(store, times(1)).claim(eq("replacement"), anySet());
        verify(worker, times(2)).execute(any());
        verify(store).heartbeat(original);
        verify(store).heartbeat(replacement);
        verify(store, times(3)).recoverExpired();
        verify(store, times(3)).requeueAutomaticReviews();
    }

    @Test
    void configuredTwoOriginalsActuallyRunTogetherAndNextWaitsForCompletion() throws Exception {
        ReflectionTestUtils.setField(worker, "capacity", new OutlineWorkflowCapacity(2, 1));
        OutlineJob second = job("original-2", "original", "running");
        OutlineJob third = job("original-3", "original", "running");
        jobs.put(second.id(), second);
        jobs.put(third.id(), third);
        when(store.claim(eq("original"), anySet())).thenReturn(original, second, third, (OutlineJob) null);
        CountDownLatch firstWave = new CountDownLatch(3), releaseFirst = new CountDownLatch(1);
        doAnswer(call -> {
            OutlineJob job = call.getArgument(0);
            firstWave.countDown();
            if (job.id().equals(original.id())) releaseFirst.await();
            else new CountDownLatch(1).await();
            return null;
        }).when(worker).execute(any());

        worker.dispatch();
        assertThat(firstWave.await(5, TimeUnit.SECONDS)).isTrue();
        worker.dispatch();
        verify(worker).execute(original);
        verify(worker).execute(second);
        verify(worker).execute(replacement);
        verify(worker, never()).execute(third);
        worker.heartbeat();
        verify(store).heartbeat(original);
        verify(store).heartbeat(second);
        releaseFirst.countDown();
        await().atMost(Duration.ofSeconds(5)).until(() -> !active().containsKey(original.id()));
        worker.dispatch();
        await().atMost(Duration.ofSeconds(5)).untilAsserted(() -> verify(worker).execute(third));
        assertThat(active()).containsKeys(second.id(), third.id(), replacement.id());
    }

    @Test
    void configuredEightOriginalsRunTogetherAndNinthStartsOnlyAfterOneExits() throws Exception {
        ReflectionTestUtils.setField(worker, "capacity", new OutlineWorkflowCapacity(8, 1));
        var queued = new ConcurrentLinkedQueue<OutlineJob>();
        for (int index = 1; index <= 9; index++) {
            OutlineJob job = job("eight-original-" + index, "original", "running");
            jobs.put(job.id(), job);
            queued.add(job);
        }
        when(store.claim(eq("original"), anySet())).thenAnswer(call -> queued.poll());
        when(store.claim(eq("replacement"), anySet())).thenReturn(null);
        CountDownLatch firstWave = new CountDownLatch(8), releaseFirst = new CountDownLatch(1);
        doAnswer(call -> {
            OutlineJob job = call.getArgument(0);
            firstWave.countDown();
            if (job.id().equals("eight-original-1")) releaseFirst.await();
            else new CountDownLatch(1).await();
            return null;
        }).when(worker).execute(any());

        worker.dispatch();
        assertThat(firstWave.await(5, TimeUnit.SECONDS)).isTrue();
        assertThat(active()).hasSize(8).doesNotContainKey("eight-original-9");
        worker.dispatch();
        verify(store, times(8)).claim(eq("original"), anySet());
        verify(worker, never()).execute(jobs.get("eight-original-9"));
        worker.heartbeat();
        for (int index = 1; index <= 8; index++)
            verify(store).heartbeat(jobs.get("eight-original-" + index));

        releaseFirst.countDown();
        await().atMost(Duration.ofSeconds(5)).until(() -> !active().containsKey("eight-original-1"));
        worker.dispatch();
        await().atMost(Duration.ofSeconds(5)).untilAsserted(() ->
                verify(worker).execute(jobs.get("eight-original-9")));
        assertThat(active()).hasSize(8).containsKey("eight-original-9").doesNotContainKey("eight-original-1");
        verify(store, times(9)).claim(eq("original"), anySet());
    }

    @Test
    void stoppingOneOriginalKeepsTheOtherOriginalRunning() throws Exception {
        ReflectionTestUtils.setField(worker, "capacity", new OutlineWorkflowCapacity(2, 1));
        OutlineJob second = job("original-2", "original", "running");
        jobs.put(second.id(), second);
        when(store.claim(eq("original"), anySet())).thenReturn(original, second, (OutlineJob) null);
        CountDownLatch entered = new CountDownLatch(3);
        AtomicBoolean otherInterrupted = new AtomicBoolean();
        doAnswer(call -> {
            OutlineJob job = call.getArgument(0);
            entered.countDown();
            try { new CountDownLatch(1).await(); }
            catch (InterruptedException interrupted) {
                if (job.id().equals(second.id())) otherInterrupted.set(true);
                throw interrupted;
            }
            return null;
        }).when(worker).execute(any());
        worker.dispatch();
        assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
        cancellation.stop(original.id());
        await().atMost(Duration.ofSeconds(5)).until(() -> {
            cancellation.reconcile();
            return jobs.get(original.id()).status().equals("stopped");
        });
        assertThat(otherInterrupted).isFalse();
        assertThat(jobs.get(second.id()).status()).isEqualTo("running");
        verify(codex, never()).quiesce(second);
        worker.heartbeat();
        verify(store).heartbeat(second);
    }

    @Test
    void stoppingOriginalDoesNotInterruptOrQuiesceReplacement() throws Exception {
        CountDownLatch entered = new CountDownLatch(2);
        AtomicBoolean replacementInterrupted = new AtomicBoolean();
        doAnswer(call -> {
            OutlineJob job = call.getArgument(0);
            entered.countDown();
            try { new CountDownLatch(1).await(); }
            catch (InterruptedException interrupted) {
                if (job.kind().equals("replacement")) replacementInterrupted.set(true);
                throw interrupted;
            }
            return null;
        }).when(worker).execute(any());
        worker.dispatch();
        assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();

        cancellation.stop(original.id());
        await().atMost(Duration.ofSeconds(5)).until(() -> {
            cancellation.reconcile();
            return jobs.get(original.id()).status().equals("stopped");
        });
        worker.heartbeat();

        assertThat(replacementInterrupted).isFalse();
        assertThat(jobs.get(replacement.id()).status()).isEqualTo("running");
        verify(codex, atLeastOnce()).quiesce(argThat(job -> job.id().equals(original.id())));
        verify(codex, never()).quiesce(argThat(job -> job.id().equals(replacement.id())));
        verify(store).heartbeat(replacement);
        verify(store, never()).finish(any(), eq("failed"), any(), any(), any(), any());
    }

    @Test
    void normalFailureQuiescesOnlyItsJobAndKeepsOtherKindRunning() throws Exception {
        CountDownLatch entered = new CountDownLatch(2), failOriginal = new CountDownLatch(1);
        doAnswer(call -> {
            OutlineJob job = call.getArgument(0);
            entered.countDown();
            if (job.kind().equals("original")) {
                failOriginal.await();
                throw new BusinessException(502, "测试原文处理失败");
            }
            new CountDownLatch(1).await();
            return null;
        }).when(worker).execute(any());
        worker.dispatch();
        assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
        failOriginal.countDown();
        await().atMost(Duration.ofSeconds(5)).until(() -> jobs.get(original.id()).status().equals("failed"));

        assertThat(jobs.get(replacement.id()).status()).isEqualTo("running");
        verify(codex).quiesce(original);
        verify(codex, never()).quiesce(replacement);
        worker.heartbeat();
        verify(store).heartbeat(replacement);
    }

    @Test
    void serviceShutdownDetachesSleepingWorkersWithoutStoppingRemoteRunsOrFailingLeases() throws Exception {
        CountDownLatch entered = new CountDownLatch(2), interrupted = new CountDownLatch(2);
        doAnswer(call -> {
            entered.countDown();
            try { Thread.sleep(60_000); }
            catch (InterruptedException expected) {
                // The old worker mistook this cleared interrupt flag for an ordinary model failure.
                assertThat(Thread.currentThread().isInterrupted()).isFalse();
                interrupted.countDown();
                throw expected;
            }
            return null;
        }).when(worker).execute(any());
        worker.dispatch();
        assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
        worker.close();
        assertThat(interrupted.await(5, TimeUnit.SECONDS)).isTrue();
        await().atMost(Duration.ofSeconds(5)).until(this::idle);
        worker.dispatch();
        worker.heartbeat();

        assertThat(jobs.values()).allSatisfy(job -> assertThat(job.status()).isEqualTo("running"));
        verifyNoInteractions(codex);
        verify(store, never()).progress(any(), anyString());
        verify(store, never()).finish(any(), anyString(), any(), any(), any(), any());
        verify(store, never()).heartbeat(any());
        verify(store, times(1)).recoverExpired();
        verify(store, times(1)).claim(eq("original"), anySet());
        verify(store, times(1)).claim(eq("replacement"), anySet());
    }

    @Test
    void oneHeartbeatFailureDoesNotPreventTheOtherLeaseFromBeingRenewed() throws Exception {
        CountDownLatch entered = new CountDownLatch(2);
        doAnswer(call -> { entered.countDown(); new CountDownLatch(1).await(); return null; }).when(worker).execute(any());
        when(store.heartbeat(original)).thenThrow(new IllegalStateException("测试心跳暂时失败"));
        worker.dispatch();
        assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
        worker.heartbeat();
        verify(store).heartbeat(original);
        verify(store).heartbeat(replacement);
    }

    private void requireRunning(OutlineJob job) {
        OutlineJob current = jobs.get(job.id());
        if (!current.status().equals("running") || !current.workerToken().equals(job.workerToken()))
            throw new BusinessException(409, "任务已停止或租约已变化");
    }

    @SuppressWarnings("unchecked")
    private Map<String, OutlineJob> active() { return (Map<String, OutlineJob>) ReflectionTestUtils.getField(worker, "active"); }

    private boolean idle() { return active().isEmpty(); }

    private OutlineJob job(String id, String kind, String status) {
        var payload = mapper.createObjectNode().put("executionEngine", "codex-v1")
                .put("codexModel", "gpt-6.1-sol").put("codexEffort", "ultra");
        OutlineCodexNativeVideoProfile.freeze(payload, kind,
                "replacement".equals(kind) ? OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE
                        : OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE,
                "e".repeat(64));
        return new OutlineJob(id, kind.equals("original") ? 11 : 12, 7, kind, status, "", null, null, 3L,
                payload, null, null, null,
                id + "-lease", LocalDateTime.now());
    }

    private OutlineJob withStatus(OutlineJob job, String status) {
        return new OutlineJob(job.id(), job.projectId(), job.userId(), job.kind(), status, job.progress(), job.error(),
                job.sourceJobId(), job.modelId(), job.payload(), job.result(), job.mapping(), job.fileUrl(), job.workerToken(), job.updatedAt());
    }
}
