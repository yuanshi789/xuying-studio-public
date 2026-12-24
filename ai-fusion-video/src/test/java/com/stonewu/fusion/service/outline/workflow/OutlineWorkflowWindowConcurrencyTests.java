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
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyBoolean;
import static org.mockito.ArgumentMatchers.anyDouble;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.startsWith;
import static org.mockito.AdditionalAnswers.returnsArgAt;
import static org.mockito.Mockito.atLeastOnce;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class OutlineWorkflowWindowConcurrencyTests {
    @TempDir Path directory;
    private final ObjectMapper mapper = new ObjectMapper();

    @Test
    void threeEpisodesWriteTogetherButFrozenPriorFactsMustConvergeBeforeAnyFinalFileOrExport() throws Exception {
        try (Harness h = new Harness(3, 3)) {
            CountDownLatch initialReviews = new CountDownLatch(3), firstRechecks = new CountDownLatch(2);
            CountDownLatch releaseRechecks = new CountDownLatch(1);
            Map<Integer, List<JsonNode>> contexts = new ConcurrentHashMap<>();
            doAnswer(call -> {
                JsonNode draft = call.getArgument(2), material = call.getArgument(3);
                assertThat(material.path("previousContext").path("recentSummaries")).isEmpty();
                assertThat(material.path("previousContext").path("characterCandidates")).isEmpty();
                initialReviews.countDown();
                await(initialReviews);
                return OutlineWorkflowReviewFixtures.reviewed(draft);
            }).when(h.quality).reviewDetailed(any(), anyString(), any(), any());
            doAnswer(call -> {
                ObjectNode draft = call.getArgument(2, JsonNode.class).deepCopy();
                int episode = episode(draft);
                JsonNode context = call.getArgument(3, JsonNode.class).path("previousContext");
                assertEarlierOnly(context, episode);
                List<JsonNode> history = contexts.computeIfAbsent(episode, ignored -> Collections.synchronizedList(new ArrayList<>()));
                history.add(context.deepCopy());
                if (history.size() == 1) { firstRechecks.countDown(); await(releaseRechecks); }
                ((ObjectNode) draft.path("episodes").get(0)).put("summary", (episode == 2 ? "二已核" : "三已核") + "简".repeat(47));
                return OutlineWorkflowReviewFixtures.reviewed(draft);
            }).when(h.quality).recheckContext(any(), anyString(), any(), any());
            var caller = Executors.newSingleThreadExecutor();
            try {
                var result = caller.submit(() -> { h.worker.execute(h.job); return null; });
                await(firstRechecks);
                assertThat(h.finalFiles()).as("重验尚未完成时不能提交任何本窗口完成稿").isEmpty();
                verify(h.models, never()).run(any(), startsWith("consolidate-"), anyString(), anyList(), any(), any());
                verify(h.workbooks, never()).export(any(), any());
                releaseRechecks.countDown();
                result.get(10, TimeUnit.SECONDS);
            } finally { releaseRechecks.countDown(); caller.shutdownNow(); }

            assertThat(contexts.get(2)).hasSize(1);
            assertThat(contexts.get(3)).hasSize(2);
            assertThat(summary(contexts.get(3).get(0), 2)).startsWith("第2集");
            assertThat(summary(contexts.get(3).get(1), 2)).startsWith("二已核");
            assertThat(h.finalFiles()).hasSize(3);
            assertThat(h.finished.get().path("episodes").findValuesAsText("episode")).containsExactly("1", "2", "3");
            assertThat(h.finished.get().path("episodes").get(1).path("summary").asText()).startsWith("二已核");
            verify(h.actionGaps, times(1)).supplement(eq(h.job), eq(1), any(), anyString(), anyList());
            verify(h.actionGaps, times(2)).supplement(eq(h.job), eq(2), any(), anyString(), anyList());
            verify(h.actionGaps, times(3)).supplement(eq(h.job), eq(3), any(), anyString(), anyList());
            verify(h.workbooks).export(any(), any());
        }
    }

    @Test
    void factualFailureCannotBecomeConfirmedPreviousPlotOrCharacterIdentity() throws Exception {
        try (Harness h = new Harness(2, 2)) {
            CountDownLatch initialReviews = new CountDownLatch(2);
            doAnswer(call -> {
                ObjectNode draft = call.getArgument(2, JsonNode.class).deepCopy();
                if (episode(draft) == 1) {
                    draft.putArray("qualityWarnings").add("第1集人物身份尚未核实");
                    draft.putArray("qualityIssues").addObject().put("episode", 1).put("field", "characters")
                            .put("code", "identity").put("draftQuote", draft.path("characters").get(0).path("name").asText())
                            .put("detail", "人物身份与原始对白不一致").put("evidence", "对白只提供角色称谓");
                }
                initialReviews.countDown();
                await(initialReviews);
                return OutlineWorkflowReviewFixtures.reviewed(draft);
            }).when(h.quality).reviewDetailed(any(), anyString(), any(), any());
            doAnswer(call -> {
                JsonNode context = call.getArgument(3, JsonNode.class).path("previousContext");
                assertThat(context.path("unverifiedPrecedingEpisodes").toString()).isEqualTo("[1]");
                assertThat(context.path("recentSummaries")).isEmpty();
                assertThat(context.path("summaryHistory")).isEmpty();
                assertThat(context.path("characterCandidates")).isEmpty();
                return OutlineWorkflowReviewFixtures.reviewed(call.getArgument(2));
            }).when(h.quality).recheckContext(any(), anyString(), any(), any());

            h.worker.execute(h.job);

            verify(h.quality).recheckContext(eq(h.job), anyString(), any(), any());
            assertThat(h.finished.get().path("qualityWarnings").toString()).contains("人物身份尚未核实", "未将其作为已确认人物和前情");
            verify(h.store).finish(eq(h.job), eq("needs_review"), anyString(), any(), any(), any());
        }
    }

    @Test
    void completedEarlierReviewIsUsedWhenLaterMediaArrivesWithoutRedundantContextRecheck() throws Exception {
        try (Harness h = new Harness(2, 2)) {
            AtomicReference<Thread> firstReviewThread = new AtomicReference<>();
            CountDownLatch firstReview = new CountDownLatch(1);
            h.beforeEvidence = episode -> {
                if (episode == 2) {
                    await(firstReview);
                    awaitReturnedToPool(firstReviewThread.get());
                }
            };
            doAnswer(call -> {
                JsonNode draft = call.getArgument(2), context = call.getArgument(3, JsonNode.class).path("previousContext");
                if (episode(draft) == 1) {
                    firstReviewThread.set(Thread.currentThread());
                    firstReview.countDown();
                } else {
                    assertEarlierOnly(context, 2);
                    assertThat(summary(context, 1)).startsWith("第1集");
                    assertThat(context.path("characterCandidates")).isNotEmpty();
                    assertThat(context.path("unverifiedPrecedingEpisodes")).isEmpty();
                    assertThat(h.finalFiles()).as("早期前情不等于窗口完成稿").isEmpty();
                }
                return OutlineWorkflowReviewFixtures.reviewed(draft);
            }).when(h.quality).reviewDetailed(any(), anyString(), any(), any());

            h.worker.execute(h.job);

            verify(h.quality, times(2)).reviewDetailed(eq(h.job), anyString(), any(), any());
            verify(h.quality, never()).recheckContext(any(), anyString(), any(), any());
            verify(h.actionGaps).supplement(eq(h.job), eq(1), any(), anyString(), anyList());
            verify(h.actionGaps).supplement(eq(h.job), eq(2), any(), anyString(), anyList());
            assertThat(h.finalFiles()).hasSize(2);
            verify(h.workbooks).export(any(), any());
        }
    }

    @Test
    void completedReviewWithFailedFactsRemainsUnverifiedWhenLaterMediaArrives() throws Exception {
        try (Harness h = new Harness(2, 2)) {
            AtomicReference<Thread> firstReviewThread = new AtomicReference<>();
            CountDownLatch firstReview = new CountDownLatch(1);
            h.beforeEvidence = episode -> {
                if (episode == 2) {
                    await(firstReview);
                    awaitReturnedToPool(firstReviewThread.get());
                }
            };
            doAnswer(call -> {
                ObjectNode draft = call.getArgument(2, JsonNode.class).deepCopy();
                if (episode(draft) == 1) {
                    draft.putArray("qualityIssues").addObject().put("episode", 1).put("field", "characters")
                            .put("code", "identity").put("draftQuote", draft.path("characters").get(0).path("name").asText())
                            .put("detail", "人物身份未获原视频支持").put("evidence", "对白仅有称谓");
                    firstReviewThread.set(Thread.currentThread());
                    firstReview.countDown();
                } else {
                    JsonNode context = call.getArgument(3, JsonNode.class).path("previousContext");
                    assertThat(context.path("unverifiedPrecedingEpisodes").toString()).isEqualTo("[1]");
                    assertThat(context.path("recentSummaries")).isEmpty();
                    assertThat(context.path("summaryHistory")).isEmpty();
                    assertThat(context.path("characterCandidates")).isEmpty();
                }
                return OutlineWorkflowReviewFixtures.reviewed(draft);
            }).when(h.quality).reviewDetailed(any(), anyString(), any(), any());

            h.worker.execute(h.job);

            verify(h.quality, never()).recheckContext(any(), anyString(), any(), any());
            assertThat(h.finished.get().path("qualityWarnings").toString()).contains("未将其作为已确认人物和前情");
            verify(h.store).finish(eq(h.job), eq("needs_review"), anyString(), any(), any(), any());
        }
    }

    @Test
    void earlyOutOfOrderSnapshotStillRechecksWhenItsEarlierDependenciesLaterChange() throws Exception {
        try (Harness h = new Harness(3, 3)) {
            CountDownLatch secondReview = new CountDownLatch(1), thirdReview = new CountDownLatch(1);
            AtomicReference<Thread> secondReviewThread = new AtomicReference<>();
            List<JsonNode> thirdRechecks = new ArrayList<>();
            h.beforeEvidence = episode -> {
                if (episode == 3) {
                    await(secondReview);
                    awaitReturnedToPool(secondReviewThread.get());
                }
            };
            doAnswer(call -> {
                JsonNode draft = call.getArgument(2), context = call.getArgument(3, JsonNode.class).path("previousContext");
                if (episode(draft) == 1) await(thirdReview);
                else if (episode(draft) == 2) {
                    assertThat(context.path("recentSummaries")).isEmpty();
                    secondReviewThread.set(Thread.currentThread());
                    secondReview.countDown();
                } else {
                    assertEarlierOnly(context, 3);
                    assertThat(context.path("recentSummaries")).hasSize(1);
                    assertThat(summary(context, 2)).startsWith("第2集");
                    assertThat(h.finalFiles()).isEmpty();
                    thirdReview.countDown();
                }
                return OutlineWorkflowReviewFixtures.reviewed(draft);
            }).when(h.quality).reviewDetailed(any(), anyString(), any(), any());
            doAnswer(call -> {
                ObjectNode draft = call.getArgument(2, JsonNode.class).deepCopy();
                JsonNode context = call.getArgument(3, JsonNode.class).path("previousContext");
                assertEarlierOnly(context, episode(draft));
                if (episode(draft) == 2) {
                    assertThat(summary(context, 1)).startsWith("第1集");
                    ((ObjectNode) draft.path("episodes").get(0)).put("summary", "二修正" + "简".repeat(47));
                } else thirdRechecks.add(context.deepCopy());
                return OutlineWorkflowReviewFixtures.reviewed(draft);
            }).when(h.quality).recheckContext(any(), anyString(), any(), any());

            try { h.worker.execute(h.job); }
            finally { thirdReview.countDown(); }

            assertThat(thirdRechecks).hasSize(2);
            assertThat(summary(thirdRechecks.get(0), 2)).startsWith("第2集");
            assertThat(summary(thirdRechecks.get(1), 2)).startsWith("二修正");
            verify(h.quality, times(3)).recheckContext(eq(h.job), anyString(), any(), any());
            assertThat(h.finished.get().path("episodes").get(1).path("summary").asText()).startsWith("二修正");
            assertThat(h.finalFiles()).hasSize(3);
        }
    }

    @Test
    void failedContextRecheckKeepsEvidenceAndResumesWithoutSpendingInitialReviewBudgetAgain() throws Exception {
        try (Harness h = new Harness(2, 2)) {
            BusinessException failure = new BusinessException(502, "人物重验暂时失败");
            doThrow(failure).when(h.quality).recheckContext(any(), anyString(), any(), any());

            assertThatThrownBy(() -> h.worker.execute(h.job)).isSameAs(failure);

            assertThat(h.finalFiles()).isEmpty();
            assertThat(h.files.json("window/evidence-1.json")).isNotNull();
            assertThat(h.files.json("window/evidence-2.json")).isNotNull();
            assertThat(h.files.read("window/source.mp4")).isEqualTo(new byte[]{2, 7, 9});
            verify(h.models, atLeastOnce()).abortSubmissions(h.job);
            verify(h.workbooks, never()).export(any(), any());
            verify(h.store, never()).finish(any(), anyString(), any(), any(), any(), any());

            doAnswer(call -> OutlineWorkflowReviewFixtures.reviewed(call.getArgument(2))).when(h.quality)
                    .recheckContext(any(), anyString(), any(), any());
            h.worker.execute(h.job);

            verify(h.quality, times(2)).reviewDetailed(eq(h.job), anyString(), any(), any());
            verify(h.quality, times(2)).recheckContext(eq(h.job), anyString(), any(), any());
            assertThat(h.finalFiles()).hasSize(2);
            verify(h.workbooks).export(any(), any());
        }
    }

    @Test
    void stopDuringLaterWindowRecheckPreservesEarlierFinalDraftsAndWaitsForActualCleanup() throws Exception {
        try (Harness h = new Harness(2, 4)) {
            CountDownLatch rechecking = new CountDownLatch(1), interrupted = new CountDownLatch(1), cleanup = new CountDownLatch(1);
            doAnswer(call -> {
                JsonNode draft = call.getArgument(2);
                if (episode(draft) == 4) {
                    rechecking.countDown();
                    try { new CountDownLatch(1).await(); }
                    catch (InterruptedException expected) { interrupted.countDown(); }
                    while (cleanup.getCount() > 0) {
                        try { cleanup.await(5, TimeUnit.SECONDS); }
                        catch (InterruptedException ignored) { /* stop can reconcile repeatedly */ }
                    }
                    throw new CancellationException("停止时保留原文件与完成稿");
                }
                return OutlineWorkflowReviewFixtures.reviewed(draft);
            }).when(h.quality).recheckContext(any(), anyString(), any(), any());
            var caller = Executors.newSingleThreadExecutor();
            try {
                var result = caller.submit(() -> {
                    try (var scope = h.cancellation.enter(h.job)) { h.worker.execute(h.job); }
                    return null;
                });
                await(rechecking);
                List<Path> saved = h.finalFiles();
                assertThat(saved).hasSize(2);
                List<byte[]> bytesBefore = new ArrayList<>();
                for (Path file : saved) bytesBefore.add(Files.readAllBytes(file));
                h.cancellation.stop(h.job.id());
                await(interrupted);
                h.cancellation.reconcile();
                verify(h.store, never()).finishStop(any(), anyBoolean());
                assertThat(h.finalFiles()).containsExactlyElementsOf(saved);
                assertThat(h.files.json("window/evidence-4.json")).isNotNull();
                cleanup.countDown();
                assertThatThrownBy(() -> result.get(10, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class);
                for (int index = 0; index < saved.size(); index++)
                    assertThat(Files.readAllBytes(saved.get(index))).isEqualTo(bytesBefore.get(index));
                assertThat(h.files.read("window/source.mp4")).isEqualTo(new byte[]{2, 7, 9});
                verify(h.workbooks, never()).export(any(), any());
            } finally { cleanup.countDown(); caller.shutdownNow(); }
        }
    }

    private final class Harness implements AutoCloseable {
        private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
        private final OutlineWorkflowFiles files = new OutlineWorkflowFiles(mapper, directory.toString());
        private final OutlineWorkflowModelRunner models = mock(OutlineWorkflowModelRunner.class);
        private final OutlineWorkflowQuality quality = mock(OutlineWorkflowQuality.class);
        private final OutlineWorkbookProcessor workbooks = mock(OutlineWorkbookProcessor.class);
        private final OutlineActionGapReview actionGaps = mock(OutlineActionGapReview.class, returnsArgAt(2));
        private final OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class));
        private final OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(2);
        private final AtomicReference<JsonNode> finished = new AtomicReference<>();
        private CheckedEpisodeConsumer beforeEvidence = episode -> { };
        private final OutlineJob job;
        private final OutlineWorkflowWorker worker;

        private Harness(int window, int episodeCount) throws Exception {
            ObjectNode payload = mapper.createObjectNode().put("title", "验收剧").put("tolerancePercent", 10)
                    .put("template", "window/template.xlsx");
            payload.putArray("expectedEpisodes");
            for (int episode = 1; episode <= episodeCount; episode++) payload.withArray("expectedEpisodes").add(episode);
            job = new OutlineJob("window", 11, 7, "original", "running", "", null, null, 3L, payload,
                    null, null, null, "lease", LocalDateTime.now());
            OutlineJob stopping = new OutlineJob("window", 11, 7, "original", "stopping", "", null, null, 3L, payload,
                    null, null, null, "lease", LocalDateTime.now());
            AtomicBoolean stop = new AtomicBoolean();
            when(store.get(job.id())).thenAnswer(ignored -> stop.get() ? stopping : job);
            when(store.stop(job.id())).thenAnswer(ignored -> { stop.set(true); return stopping; });
            when(store.stopping()).thenAnswer(ignored -> stop.get() ? List.of(stopping) : List.of());
            when(store.activeRunIds(any())).thenReturn(List.of());
            doAnswer(ignored -> { if (stop.get()) throw new CancellationException("后台任务已停止"); return null; })
                    .when(store).requireRunning(any());
            doAnswer(call -> { call.getArgument(1, Runnable.class).run(); return null; }).when(store).saveMediaCheckpoint(any(), any());
            doAnswer(call -> { finished.set(call.getArgument(3, JsonNode.class).deepCopy()); return null; })
                    .when(store).finish(any(), anyString(), any(), any(), any(), any());
            ProjectService projects = mock(ProjectService.class);
            when(projects.canAccessProject(11L, 7L)).thenReturn(true);
            OutlineSubtitleClient subtitles = mock(OutlineSubtitleClient.class);
            when(subtitles.readCheckpoint(any(), anyDouble())).thenReturn(new OutlineSubtitleClient.Transcript("spatial-consensus-v3", 0.5, List.of()));
            when(subtitles.validate(any(), anyDouble())).thenAnswer(call -> call.getArgument(0));
            when(models.configurationFingerprint(any())).thenReturn("fixed-model-skills");
            Map<Integer, CountDownLatch> initialReviews = new ConcurrentHashMap<>();
            when(quality.reviewDetailed(any(), anyString(), any(), any())).thenAnswer(call -> {
                int episode = episode(call.getArgument(2));
                int windowIndex = (episode - 1) / window;
                CountDownLatch reviews = initialReviews.computeIfAbsent(windowIndex,
                        ignored -> new CountDownLatch(Math.min(window, episodeCount - windowIndex * window)));
                reviews.countDown();
                await(reviews);
                return OutlineWorkflowReviewFixtures.reviewed(call.getArgument(2));
            });
            when(quality.recheckContext(any(), anyString(), any(), any())).thenAnswer(call -> OutlineWorkflowReviewFixtures.reviewed(call.getArgument(2)));
            when(quality.reviewCore(any(), anyString(), any(), any())).thenAnswer(call -> call.getArgument(2));
            when(models.run(any(), anyString(), anyString(), anyList(), any(), any())).thenAnswer(call ->
                    models.run(call.getArgument(0), call.getArgument(1), call.getArgument(2), call.getArgument(3), call.getArgument(4)));
            when(models.run(any(), anyString(), anyString(), anyList(), any())).thenAnswer(call -> {
                String key = call.getArgument(1);
                ObjectNode value;
                if (key.startsWith("evidence-")) {
                    int episode = Integer.parseInt(key.split("-")[1]);
                    beforeEvidence.accept(episode);
                    value = mapper.createObjectNode().put("kind", "evidence").put("episode", episode).put("chunkIndex", 1);
                    value.putArray("facts").addObject().put("timestampSeconds", 0).put("type", "action").put("description", "本集行动" + episode);
                    value.putArray("identities"); value.putArray("notes");
                } else if (key.startsWith("original-")) {
                    int episode = Integer.parseInt(key.split("-")[1]);
                    value = OutlineEpisodeResultsTests.draft(episode, "本集" + episode, false);
                    ((ObjectNode) value.path("episodes").get(0)).put("summary", "第" + episode + "集" + "简".repeat(47));
                } else {
                    assertThat(key).startsWith("consolidate-");
                    value = mapper.createObjectNode().put("kind", "consolidation").put("title", "验收剧");
                    value.putArray("events"); value.putArray("characters"); value.putArray("notes");
                }
                return call.getArgument(4, UnaryOperator.class).apply(value);
            });
            MediaStorageService storage = mock(MediaStorageService.class);
            when(workbooks.export(any(), any())).thenReturn(new byte[]{3});
            when(storage.storeBytes(any(), anyString(), eq("xlsx"))).thenReturn("/window/result.xlsx");
            Files.createDirectories(directory.resolve("window"));
            Files.write(directory.resolve("window/template.xlsx"), new byte[]{1});
            Files.write(directory.resolve("window/source.mp4"), new byte[]{2, 7, 9});
            for (int episode = 1; episode <= episodeCount; episode++) {
                files.writeJson("window/evidence-" + episode + ".json", new OutlineVideoEvidenceRespVO("第" + episode + "集.mp4",
                        "/source.mp4", null, null, 10, 2, false, null, "", List.of(),
                        List.of(new OutlineVideoEvidenceRespVO.Chunk(1, 0, 10, List.of(), List.of())), List.of()));
                files.writeJson("window/subtitles-" + episode + "-v3.json", mapper.createObjectNode());
                files.writeJson("window/subtitle-frames-" + episode + "-v3-" + OutlineSubtitleFrameProcessor.RULES_VERSION + ".json", List.of());
            }
            worker = new OutlineWorkflowWorker(store, files, new OutlineWorkflowDocuments(), models, parallelism,
                    mock(OutlineWorkflowLengthRepair.class), mock(OutlineVideoEvidenceProcessor.class), workbooks, storage,
                    projects, mapper, cancellation, new OutlineEpisodePipeline(cancellation), quality, subtitles,
                    mock(OutlineSubtitleFrameProcessor.class), actionGaps, new OutlineEpisodeConcurrency(window));
        }

        private List<Path> finalFiles() throws Exception {
            try (var paths = Files.list(directory.resolve("window"))) {
                return paths.filter(path -> path.getFileName().toString().startsWith("episode-final-")).sorted().toList();
            }
        }

        @Override public void close() { worker.close(); parallelism.close(); }
    }

    private static int episode(JsonNode value) { return value.path("episodes").get(0).path("episode").asInt(); }

    private static void await(CountDownLatch latch) throws InterruptedException {
        assertThat(latch.await(5, TimeUnit.SECONDS)).as("有界等待并发步骤").isTrue();
    }

    private static void awaitReturnedToPool(Thread thread) throws InterruptedException {
        // QA 返回信号早于 Future.SUCCESS；等执行器重新取任务，确保整个 render（含资源退出）已完成。
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        while (System.nanoTime() < deadline) {
            if (Arrays.stream(thread.getStackTrace()).anyMatch(frame ->
                    frame.getClassName().equals(ThreadPoolExecutor.class.getName()) && frame.getMethodName().equals("getTask"))) return;
            Thread.sleep(10);
        }
        throw new AssertionError("前集完整审校任务未退出执行器");
    }

    @FunctionalInterface
    private interface CheckedEpisodeConsumer { void accept(int episode) throws Exception; }

    private static String summary(JsonNode context, int episode) {
        for (JsonNode value : context.path("recentSummaries"))
            if (value.path("sourceEpisode").asInt() == episode) return value.path("summary").asText();
        throw new AssertionError("Missing previous episode " + episode);
    }

    private static void assertEarlierOnly(JsonNode context, int episode) {
        assertThat(context.path("beforeEpisode").asInt()).isEqualTo(episode);
        for (JsonNode value : context.path("recentSummaries")) assertThat(value.path("sourceEpisode").asInt()).isLessThan(episode);
        for (JsonNode value : context.path("characterCandidates")) assertThat(value.path("lastSourceEpisode").asInt()).isLessThan(episode);
    }
}
