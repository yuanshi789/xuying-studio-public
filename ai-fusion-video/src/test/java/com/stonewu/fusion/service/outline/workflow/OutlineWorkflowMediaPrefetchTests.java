package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient;
import com.stonewu.fusion.service.outline.OutlineSubtitleFrameProcessor;
import com.stonewu.fusion.service.outline.OutlineVideoEvidenceProcessor;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.LocalDateTime;
import java.nio.file.Path;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyBoolean;
import static org.mockito.ArgumentMatchers.anyDouble;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.contains;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.ArgumentMatchers.startsWith;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doCallRealMethod;
import static org.mockito.AdditionalAnswers.returnsArgAt;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class OutlineWorkflowMediaPrefetchTests {
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
    private final OutlineWorkflowModelRunner models = mock(OutlineWorkflowModelRunner.class);
    private final OutlineVideoEvidenceProcessor evidence = mock(OutlineVideoEvidenceProcessor.class);
    private final OutlineWorkbookProcessor workbooks = mock(OutlineWorkbookProcessor.class);
    private final MediaStorageService storage = mock(MediaStorageService.class);
    private final ProjectService projects = mock(ProjectService.class);
    private final OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(3);
    private final OutlineWorkflowQuality quality = mock(OutlineWorkflowQuality.class);
    private final OutlineSubtitleClient subtitles = mock(OutlineSubtitleClient.class);
    private final OutlineSubtitleFrameProcessor subtitleFrames = mock(OutlineSubtitleFrameProcessor.class);
    private final OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class));
    private final OutlineWorkflowWorker worker = new OutlineWorkflowWorker(store, files, new OutlineWorkflowDocuments(), models,
            parallelism, new OutlineWorkflowLengthRepair(models, mapper), evidence, workbooks, storage, projects, mapper,
            cancellation, new OutlineEpisodePipeline(cancellation), quality, subtitles, subtitleFrames, mock(OutlineActionGapReview.class, returnsArgAt(2)), new OutlineEpisodeConcurrency(1));
    private final OutlineJob job = job("running");

    @BeforeEach
    void fixtures() {
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        when(store.get("media-job")).thenReturn(job);
        when(models.configurationFingerprint(any())).thenReturn("stable-model-and-skills");
        when(files.json(contains("/subtitles-"))).thenReturn(mapper.createObjectNode());
        when(subtitles.readCheckpoint(any(), anyDouble())).thenReturn(new OutlineSubtitleClient.Transcript(
                "spatial-consensus-v3", 0.5, List.of()));
        when(subtitles.validate(any(), anyDouble())).thenAnswer(invocation -> invocation.getArgument(0));
        when(files.json(contains("/subtitle-frames-"))).thenReturn(mapper.createArrayNode());
        for (int episode : List.of(1, 2, 3)) when(files.json("media-job/evidence-" + episode + ".json"))
                .thenReturn(media(episode));
        doAnswer(invocation -> { invocation.getArgument(1, Runnable.class).run(); return null; })
                .when(store).saveMediaCheckpoint(eq(job), any());
        when(quality.reviewDetailed(any(), anyString(), any(), any())).thenAnswer(invocation -> {
            ObjectNode reviewed = invocation.getArgument(2, JsonNode.class).deepCopy();
            reviewed.putArray("qualityWarnings"); return OutlineWorkflowReviewFixtures.reviewed(reviewed);
        });
        when(quality.reviewCore(any(), anyString(), any(), any())).thenAnswer(invocation ->
                invocation.getArgument(2, JsonNode.class).deepCopy());
        when(models.run(any(), anyString(), anyString(), anyList(), any(), any())).thenAnswer(invocation ->
                models.run(invocation.getArgument(0), invocation.getArgument(1), invocation.getArgument(2),
                        invocation.getArgument(3), invocation.getArgument(4)));
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(invocation ->
                response(invocation.getArgument(1), invocation.getArgument(4)));
        when(files.read("template.xlsx")).thenReturn(new byte[]{1});
        when(workbooks.export(any(), any())).thenReturn(new byte[]{2});
        when(storage.storeBytes(any(), anyString(), eq("xlsx"))).thenReturn("/media/result.xlsx");
    }

    @AfterEach
    void close() { worker.close(); parallelism.close(); }

    @Test
    void freshVideoOverlapsAudioAndOcrAndPersistsOnlyDurationValidatedSubtitles() throws Exception {
        Path video = Path.of("/tmp/outline-fresh-video.mp4");
        ObjectNode payload = (ObjectNode) job.payload();
        payload.putArray("expectedEpisodes").add(1);
        String sourceUrl = "/media/outline/7/11/workflow/originals/source.mp4";
        payload.putObject("videos").putObject("1").put("name", "第1集.mp4").put("path", "media-job/source.mp4")
                .put("url", sourceUrl);
        when(files.path("media-job/source.mp4")).thenReturn(video);
        AtomicReference<JsonNode> mediaCheckpoint = new AtomicReference<>();
        when(files.json("media-job/evidence-1.json")).thenAnswer(call -> mediaCheckpoint.get());
        when(files.json("media-job/subtitles-1-v3.json")).thenReturn(null);
        doAnswer(call -> { mediaCheckpoint.set(mapper.valueToTree(call.getArgument(1))); return null; })
                .when(files).writeJson(eq("media-job/evidence-1.json"), any());
        CountDownLatch audioStarted = new CountDownLatch(1), ocrStarted = new CountDownLatch(1);
        var transcript = new OutlineSubtitleClient.Transcript("spatial-consensus-v3", 0.5, List.of(
                new OutlineSubtitleClient.SubtitleLine(1, 1.5, "本集字幕", 0.98, 1, 1, List.of(0.1, 0.6, 0.9, 0.8))));
        when(evidence.prepare(eq(video), eq("第1集.mp4"), eq(sourceUrl), eq(7L), eq(11L))).thenAnswer(call -> {
            audioStarted.countDown();
            assertThat(ocrStarted.await(3, TimeUnit.SECONDS)).as("ASR未结束时OCR已经开始").isTrue();
            return mapper.treeToValue(media(1), OutlineVideoEvidenceRespVO.class);
        });
        when(subtitles.recognize(video)).thenAnswer(call -> {
            ocrStarted.countDown();
            assertThat(audioStarted.await(3, TimeUnit.SECONDS)).isTrue();
            return transcript;
        });
        doCallRealMethod().when(subtitles).validate(any(), anyDouble());

        worker.execute(job);

        verify(evidence).prepare(video, "第1集.mp4", sourceUrl, 7L, 11L);
        verify(files).writeJson("media-job/subtitles-1-v3.json", transcript);
        verify(subtitles, never()).read(any(), anyDouble());
        verify(store).finish(eq(job), eq("completed"), isNull(), any(), isNull(), eq("/media/result.xlsx"));
    }

    @Test
    void currentRecognitionRebuildsMediaCachesWithoutReadingOrOverwritingLegacyV2(@TempDir Path directory) throws Exception {
        OutlineWorkflowFiles actualFiles = new OutlineWorkflowFiles(mapper, directory.toString());
        String legacySubtitles = "media-job/subtitles-1-v2.json";
        String legacyFrames = "media-job/subtitle-frames-1-v2-" + OutlineSubtitleFrameProcessor.RULES_VERSION + ".json";
        actualFiles.writeJson(legacySubtitles, mapper.createObjectNode().put("recognitionVersion", "spatial-consensus-v2"));
        actualFiles.writeJson(legacyFrames, mapper.createArrayNode().add("legacy frame"));
        byte[] originalSubtitles = actualFiles.read(legacySubtitles), originalFrames = actualFiles.read(legacyFrames);
        actualFiles.writeJson("media-job/evidence-1.json", media(1));
        Files.write(actualFiles.path("template.xlsx"), new byte[]{1});
        when(files.json(anyString())).thenAnswer(call -> actualFiles.json(call.getArgument(0)));
        doAnswer(call -> { actualFiles.writeJson(call.getArgument(0), call.getArgument(1)); return null; })
                .when(files).writeJson(anyString(), any());
        Path video = directory.resolve("source.mp4");
        Files.writeString(video, "mock video input; no native recognition in this test");
        ((ObjectNode) job.payload()).putArray("expectedEpisodes").add(1);
        ((ObjectNode) job.payload()).putObject("videos").putObject("1").put("name", "第1集.mp4").put("path", "media-job/source.mp4");
        when(files.path("media-job/source.mp4")).thenReturn(video);
        var transcript = new OutlineSubtitleClient.Transcript(OutlineSubtitleClient.RECOGNITION_VERSION, 0.5, List.of());
        when(subtitles.read(video, 10)).thenReturn(transcript);
        when(subtitleFrames.prepare(eq(video), any(), anyList(), anyLong(), anyLong())).thenReturn(List.of());
        doAnswer(call -> {
            String prompt = call.getArgument(2);
            JsonNode context = mapper.readTree(prompt.substring(prompt.indexOf("context：\n") + "context：\n".length()));
            assertThat(context.path("subtitleRecognitionVersion").asText()).isEqualTo(OutlineSubtitleClient.RECOGNITION_VERSION);
            return response(call.getArgument(1), call.getArgument(4));
        }).when(models).run(eq(job), startsWith("evidence-1-"), anyString(), anyList(), any());

        worker.execute(job);

        verify(files, never()).json(legacySubtitles);
        verify(files, never()).json(legacyFrames);
        verify(subtitles, never()).readCheckpoint(any(), anyDouble());
        verify(subtitles).read(video, 10);
        assertThat(actualFiles.read(legacySubtitles)).isEqualTo(originalSubtitles);
        assertThat(actualFiles.read(legacyFrames)).isEqualTo(originalFrames);
        assertThat(actualFiles.json("media-job/subtitles-1-" + OutlineSubtitleClient.CACHE_VERSION + ".json")
                .path("recognitionVersion").asText()).isEqualTo(OutlineSubtitleClient.RECOGNITION_VERSION);
        assertThat(actualFiles.json("media-job/subtitle-frames-1-" + OutlineSubtitleClient.CACHE_VERSION + "-"
                + OutlineSubtitleFrameProcessor.RULES_VERSION + ".json").isArray()).isTrue();
        verify(store).finish(eq(job), eq("completed"), isNull(), any(), isNull(), eq("/media/result.xlsx"));
    }

    @Test
    void nextMediaStartsDuringCurrentEvidenceButCannotRunTwoEpisodesAheadOfEvidence() throws Exception {
        CountDownLatch mediaTwoStarted = new CountDownLatch(1);
        AtomicBoolean mediaThreeStarted = new AtomicBoolean();
        List<Integer> evidenceOrder = Collections.synchronizedList(new ArrayList<>());
        List<Integer> writingOrder = new ArrayList<>();
        Thread main = Thread.currentThread();
        when(files.json("media-job/evidence-2.json")).thenAnswer(ignored -> { mediaTwoStarted.countDown(); return media(2); });
        when(files.json("media-job/evidence-3.json")).thenAnswer(ignored -> { mediaThreeStarted.set(true); return media(3); });
        doAnswer(invocation -> {
            if (Thread.currentThread() != main)
                assertThat(OutlineEpisodeProgress.publish(job, invocation.getArgument(1))).as("本集工作线程捕获进度").isTrue();
            return null;
        })
                .when(store).progress(eq(job), anyString());
        doAnswer(invocation -> {
            String key = invocation.getArgument(1);
            if (key.startsWith("evidence-")) {
                int episode = Integer.parseInt(key.split("-")[1]);
                evidenceOrder.add(episode);
                if (episode == 1) {
                    assertThat(mediaTwoStarted.await(5, TimeUnit.SECONDS)).isTrue();
                    assertThat(mediaThreeStarted).isFalse();
                }
                assertThat(invocation.getArgument(2, String.class)).doesNotContain("previousContext");
            }
            if (key.startsWith("original-")) {
                int episode = Integer.parseInt(key.split("-")[1]);
                writingOrder.add(episode);
                assertThat(Thread.currentThread().isVirtual()).isTrue();
                assertThat(OutlineEpisodeProgress.publish(job, "模型写作中")).isTrue();
                String prompt = invocation.getArgument(2);
                JsonNode context = mapper.readTree(prompt.substring(prompt.indexOf("videoEvidence：\n") + "videoEvidence：\n".length()));
                List<Integer> priorEpisodes = new ArrayList<>();
                context.path("previousContext").path("recentSummaries").forEach(prior ->
                        priorEpisodes.add(prior.path("sourceEpisode").asInt()));
                assertThat(priorEpisodes).isEqualTo(switch (episode) {
                    case 1 -> List.of();
                    case 2 -> List.of(1);
                    case 3 -> List.of(1, 2);
                    default -> throw new AssertionError("Unexpected episode");
                });
            }
            return response(key, invocation.getArgument(4));
        }).when(models).run(eq(job), anyString(), anyString(), anyList(), any());

        worker.execute(job);

        assertThat(evidenceOrder).containsExactly(1, 2, 3);
        assertThat(writingOrder).containsExactly(1, 2, 3);
        verify(subtitles, never()).read(any(), anyDouble());
        verify(subtitleFrames, never()).prepare(any(), any(), anyList(), anyLong(), anyLong());
        verify(store).finish(eq(job), eq("completed"), isNull(), any(), isNull(), eq("/media/result.xlsx"));
    }

    @Test
    void nextMediaFailureIsRaisedOnlyAfterCurrentEpisodeIsReviewedAndSaved() throws Exception {
        CountDownLatch nextFailed = new CountDownLatch(1);
        BusinessException failure = new BusinessException(502, "第2集字幕不可用");
        when(files.json("media-job/evidence-2.json")).thenAnswer(ignored -> { nextFailed.countDown(); throw failure; });
        doAnswer(invocation -> {
            assertThat(nextFailed.await(5, TimeUnit.SECONDS)).isTrue();
            return response(invocation.getArgument(1), invocation.getArgument(4));
        }).when(models).run(eq(job), startsWith("evidence-1-"), anyString(), anyList(), any());

        assertThatThrownBy(() -> worker.execute(job)).isSameAs(failure);

        verify(quality).reviewDetailed(eq(job), startsWith("original-1-"), any(), any());
        verify(files).writeJson(startsWith("media-job/episode-final-1-"), any());
        verify(models, never()).run(eq(job), startsWith("evidence-2-"), anyString(), anyList(), any());
        verify(files, never()).json("media-job/evidence-3.json");
    }

    @Test
    void currentEvidenceFailureDrainsTheOneMediaSlotAndDoesNotStartAnotherEpisode() throws Exception {
        CountDownLatch mediaStarted = new CountDownLatch(1), releaseMedia = new CountDownLatch(1);
        AtomicReference<Thread> mediaThread = new AtomicReference<>();
        BusinessException failure = new BusinessException(502, "第1集模型失败");
        when(files.json("media-job/evidence-2.json")).thenAnswer(ignored -> {
            mediaThread.set(Thread.currentThread()); mediaStarted.countDown(); await(releaseMedia); return media(2);
        });
        doAnswer(ignored -> {
            await(mediaStarted); throw failure;
        }).when(models).run(eq(job), startsWith("evidence-1-"), anyString(), anyList(), any());
        var caller = Executors.newSingleThreadExecutor();
        try {
            var result = caller.submit(() -> { worker.execute(job); return null; });
            assertThat(mediaStarted.await(5, TimeUnit.SECONDS)).isTrue();
            assertThatThrownBy(() -> result.get(150, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            releaseMedia.countDown();
            assertThatThrownBy(() -> result.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class).hasCause(failure);
            assertThat(mediaThread.get().isAlive()).isFalse();
            verify(files, never()).json("media-job/evidence-3.json");
            verify(models, never()).run(eq(job), startsWith("evidence-2-"), anyString(), anyList(), any());
        } finally { releaseMedia.countDown(); caller.shutdownNow(); }
    }

    @ParameterizedTest
    @ValueSource(ints = {1, 2})
    void writerFailureClosesWaitingMediaBeforeStartingOcrAndStillDrainsItsActualWork(int windowSize) throws Exception {
        var tested = new OutlineWorkflowWorker(store, files, new OutlineWorkflowDocuments(), models,
                parallelism, new OutlineWorkflowLengthRepair(models, mapper), evidence, workbooks, storage, projects, mapper,
                cancellation, new OutlineEpisodePipeline(cancellation), quality, subtitles, subtitleFrames,
                mock(OutlineActionGapReview.class, returnsArgAt(2)), new OutlineEpisodeConcurrency(windowSize));
        CountDownLatch mediaStarted = new CountDownLatch(1), releaseMedia = new CountDownLatch(1), aborted = new CountDownLatch(1);
        AtomicReference<Thread> mediaThread = new AtomicReference<>();
        Path video = Path.of("/tmp/writer-failure-next-episode.mp4");
        ((ObjectNode) job.payload()).putObject("videos").putObject("2")
                .put("name", "第2集.mp4").put("path", "media-job/next.mp4");
        when(files.path("media-job/next.mp4")).thenReturn(video);
        when(files.json("media-job/evidence-2.json")).thenAnswer(call -> {
            mediaThread.set(Thread.currentThread());
            mediaStarted.countDown();
            await(releaseMedia);
            return media(2);
        });
        when(files.json("media-job/subtitles-2-v3.json")).thenReturn(null);
        when(subtitles.read(eq(video), anyDouble())).thenReturn(new OutlineSubtitleClient.Transcript(
                "spatial-consensus-v3", 0.5, List.of()));
        BusinessException failure = new BusinessException(502, "第1集写作失败");
        doAnswer(call -> { await(mediaStarted); throw failure; }).when(models)
                .run(eq(job), startsWith("original-1-"), anyString(), anyList(), any());
        doAnswer(call -> { aborted.countDown(); return null; }).when(models).abortSubmissions(job);
        var caller = Executors.newSingleThreadExecutor();
        try {
            var result = caller.submit(() -> { tested.execute(job); return null; });
            await(aborted);
            assertThatThrownBy(() -> result.get(150, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            assertThat(mediaThread.get().isAlive()).isTrue();
            releaseMedia.countDown();
            assertThatThrownBy(() -> result.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class);
            assertThat(mediaThread.get().isAlive()).isFalse();
            verify(subtitles, never()).read(eq(video), anyDouble());
            verify(subtitleFrames, never()).prepare(eq(video), any(), anyList(), anyLong(), anyLong());
            verify(models, never()).run(eq(job), startsWith("evidence-2-"), anyString(), anyList(), any());
            verify(files, never()).json("media-job/evidence-3.json");
            verify(workbooks, never()).export(any(), any());
        } finally {
            releaseMedia.countDown();
            caller.shutdownNow();
            tested.close();
        }
    }

    @Test
    void userStopInterruptsMediaAndEvidenceAndDoesNotReportStoppedBeforeBothActuallyExit() throws Exception {
        OutlineJob stopping = job("stopping");
        AtomicBoolean stopped = new AtomicBoolean();
        AtomicBoolean fullyStopped = new AtomicBoolean();
        when(store.stop(job.id())).thenAnswer(ignored -> { stopped.set(true); return stopping; });
        when(store.get(job.id())).thenAnswer(ignored -> stopped.get() ? stopping : job);
        when(store.stopping()).thenAnswer(ignored -> stopped.get() ? List.of(stopping) : List.of());
        doAnswer(invocation -> {
            if (invocation.getArgument(1, Boolean.class)) fullyStopped.set(true);
            return null;
        }).when(store).finishStop(any(), anyBoolean());
        doAnswer(ignored -> {
            if (stopped.get()) throw new BusinessException(409, "后台任务已停止");
            return null;
        }).when(store).requireRunning(any());
        CountDownLatch started = new CountDownLatch(2), interrupted = new CountDownLatch(2), release = new CountDownLatch(1);
        AtomicReference<Thread> mediaThread = new AtomicReference<>(), evidenceThread = new AtomicReference<>();
        AtomicBoolean evidenceModelExited = new AtomicBoolean();
        when(files.json("media-job/evidence-2.json")).thenAnswer(ignored -> {
            mediaThread.set(Thread.currentThread()); blockUntilStopAndCleanup(started, interrupted, release); return media(2);
        });
        doAnswer(ignored -> {
            evidenceThread.set(Thread.currentThread()); blockUntilStopAndCleanup(started, interrupted, release);
            try { throw new CancellationException("已停止"); }
            finally { evidenceModelExited.set(true); }
        }).when(models).run(eq(job), startsWith("evidence-1-"), anyString(), anyList(), any());
        var caller = Executors.newSingleThreadExecutor();
        try {
            var result = caller.submit(() -> {
                try (var scope = cancellation.enter(job)) { worker.execute(job); }
                return null;
            });
            assertThat(started.await(5, TimeUnit.SECONDS)).isTrue();
            cancellation.stop(job.id());
            assertThat(interrupted.await(5, TimeUnit.SECONDS)).isTrue();
            cancellation.reconcile();
            verify(store, never()).finishStop(any(), anyBoolean());
            release.countDown();
            assertThatThrownBy(() -> result.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class);
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
            while (!fullyStopped.get() && System.nanoTime() < deadline) {
                cancellation.reconcile();
                if (!fullyStopped.get()) Thread.sleep(10);
            }
            assertThat(fullyStopped).isTrue();
            assertThat(evidenceModelExited).isTrue();
            verify(store).finishStop(stopping, true);
            verify(files, never()).json("media-job/evidence-3.json");
            verify(models, never()).run(eq(job), startsWith("original-"), anyString(), anyList(), any());
        } finally { release.countDown(); caller.shutdownNow(); }
    }

    private void blockUntilStopAndCleanup(CountDownLatch started, CountDownLatch interrupted, CountDownLatch release) throws InterruptedException {
        try (var scope = cancellation.enter(job)) {
            started.countDown();
            try { new CountDownLatch(1).await(); }
            catch (InterruptedException expected) { interrupted.countDown(); }
            // 模拟原生处理/模型退出后的实际清理，停止状态必须等待此范围退出。
            while (release.getCount() > 0) {
                try { release.await(5, TimeUnit.SECONDS); }
                catch (InterruptedException ignored) { /* reconciliation may repeat interruption */ }
            }
        }
    }

    private static void await(CountDownLatch latch) throws InterruptedException {
        if (!latch.await(5, TimeUnit.SECONDS)) throw new AssertionError("Timed out");
    }

    private ObjectNode media(int episode) {
        var chunk = new OutlineVideoEvidenceRespVO.Chunk(1, 0, 10, List.of(), List.of());
        return mapper.valueToTree(new OutlineVideoEvidenceRespVO("第" + episode + "集.mp4", "/source.mp4", null, null,
                10, 2, false, null, "", List.of(), List.of(chunk), List.of()));
    }

    private JsonNode response(String key, UnaryOperator<JsonNode> validator) {
        if (key.startsWith("evidence-")) {
            int episode = Integer.parseInt(key.split("-")[1]);
            ObjectNode facts = mapper.createObjectNode().put("kind", "evidence").put("episode", episode).put("chunkIndex", 1);
            facts.putArray("facts"); facts.putArray("notes"); facts.putArray("identities");
            return validator.apply(facts);
        }
        if (key.startsWith("original-")) {
            int episode = Integer.parseInt(key.split("-")[1]);
            ObjectNode result = mapper.createObjectNode().put("kind", "original").put("title", "测试剧");
            result.putArray("episodes").addObject().put("episode", episode).put("summary", "甲".repeat(50))
                    .put("synopsis", "乙".repeat(200)).put("content", "丙".repeat(500));
            result.putArray("events"); result.putArray("characters"); result.putArray("notes");
            return validator.apply(result);
        }
        assertThat(key).startsWith("consolidate-");
        ObjectNode result = mapper.createObjectNode().put("kind", "consolidation").put("title", "测试剧");
        result.putArray("events"); result.putArray("characters"); result.putArray("notes");
        return validator.apply(result);
    }

    private OutlineJob job(String status) {
        ObjectNode payload = mapper.createObjectNode().put("title", "测试剧").put("tolerancePercent", 10).put("template", "template.xlsx");
        payload.putArray("expectedEpisodes").add(1).add(2).add(3);
        return new OutlineJob("media-job", 11, 7, "original", status, "", null, null, 3L,
                payload, null, null, null, "lease", LocalDateTime.now());
    }
}
