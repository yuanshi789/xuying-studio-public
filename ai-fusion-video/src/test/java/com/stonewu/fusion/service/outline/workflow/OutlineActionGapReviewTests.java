package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiMultimodalInputVO;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Frame;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import com.stonewu.fusion.service.outline.OutlineActionSequenceFrames;
import com.stonewu.fusion.service.outline.OutlineActionSequenceFrames.Sequence;
import com.stonewu.fusion.service.outline.OutlineActionSequenceFrames.SequenceSamples;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.Probe;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.TimedFrame;
import com.stonewu.fusion.service.outline.OutlineSceneFrameExtractor.SceneGap;
import com.stonewu.fusion.service.outline.OutlineSceneFrameExtractor.SceneSamples;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;

import javax.imageio.ImageIO;
import java.awt.image.BufferedImage;
import java.io.ByteArrayInputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

@Timeout(20)
class OutlineActionGapReviewTests {
    @TempDir Path directory;
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowModelRunner models = mock(OutlineWorkflowModelRunner.class);
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineMediaExtractor extractor = mock(OutlineMediaExtractor.class);
    private final OutlineActionSequenceFrames sequences = mock(OutlineActionSequenceFrames.class);
    private final MediaStorageService storage = mock(MediaStorageService.class);
    private final OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class));
    private final OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(3);
    private final List<String> keys = new ArrayList<>();
    private final List<String> prompts = new ArrayList<>();
    private final List<Integer> inputCounts = new ArrayList<>();
    private final List<List<AiMultimodalInputVO>> modelInputs = new ArrayList<>();
    private final AtomicReference<Path> temporary = new AtomicReference<>();
    private final AtomicReference<Path> sequenceTemporary = new AtomicReference<>();
    private OutlineWorkflowFiles files;
    private OutlineActionGapReview review;
    private OutlineJob job;

    @BeforeEach
    void setup() throws Exception {
        files = new OutlineWorkflowFiles(mapper, directory.toString());
        ObjectNode payload = mapper.createObjectNode();
        payload.putObject("videos").putObject("2").put("path", "job/video.mp4");
        job = new OutlineJob("job", 11, 7, "original", "running", "", null, null, 3L,
                payload, null, null, null, "lease", LocalDateTime.now());
        review = new OutlineActionGapReview(models, files, store, cancellation, extractor, sequences, storage, mapper, parallelism);
        Files.createDirectories(files.path("job/video.mp4").getParent());
        Files.write(files.path("job/video.mp4"), new byte[]{1});
        doAnswer(call -> { call.getArgument(1, Runnable.class).run(); return null; }).when(store).saveMediaCheckpoint(eq(job), any());
        when(extractor.probe(any(), any())).thenReturn(new Probe(100, true, 100));
        when(storage.storeFile(any(), anyString(), eq("jpg"))).thenAnswer(call -> "/media/" + call.getArgument(0, Path.class).getFileName());
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(call -> {
            String prompt = call.getArgument(2);
            JsonNode context = mapper.readTree(prompt.substring(prompt.indexOf("\ncontext：\n") + "\ncontext：\n".length()));
            List<AiMultimodalInputVO> inputs = call.getArgument(3);
            synchronized (keys) {
                keys.add(call.getArgument(1)); prompts.add(prompt);
                modelInputs.add(inputs); inputCounts.add(inputs.size());
            }
            ObjectNode value = evidence(context.path("chunkIndex").asInt());
            value.withArray("facts").addObject().put("timestampSeconds", context.path("frames").get(0).path("timestampSeconds").asDouble())
                    .put("windowId", context.path("windows").get(0).path("windowId").asInt())
                    .put("type", "action").put("description", "本次原画面显示关键物件状态变化。");
            value.withArray("notes").add("本次画面与旧说法仍有具体冲突，保留两来源。");
            UnaryOperator<JsonNode> validator = call.getArgument(4);
            return validator.apply(value);
        });
    }

    @AfterEach
    void closeExecutor() { parallelism.close(); }

    @Test
    void noNewShotsPreservesMaterialAndOriginalCheckpointIdentityWithoutModelPlanning() throws Exception {
        samples(0, 0);
        ObjectNode material = material(), before = material.deepCopy();
        String key = OutlineWorkflowCheckpoints.key("original-2", material);
        assertThat(review.supplement(job, 2, material, "config", covered())).isSameAs(material);
        assertThat(material).isEqualTo(before);
        assertThat(OutlineWorkflowCheckpoints.key("original-2", material)).isEqualTo(key);
        verifyNoInteractions(storage, sequences);
        verify(models, never()).run(any(), anyString(), anyString(), anyList(), any());
        assertThat(temporary.get()).doesNotExist();
    }

    @Test
    void sequenceWindowsUseAtMostEightFullSizeGridsAndPreserveOldFactsAndBothMediaCaches() throws Exception {
        samples(10, 10);
        ObjectNode material = material(), before = material.deepCopy();
        OutlineEvidenceParallelism serial = new OutlineEvidenceParallelism(1);
        JsonNode first;
        try {
            first = new OutlineActionGapReview(models, files, store, cancellation, extractor, sequences, storage, mapper, serial)
                    .supplement(job, 2, material, "config", covered());
        } finally { serial.close(); }
        List<String> firstKeys = List.copyOf(keys);
        byte[] sceneCache = Files.readAllBytes(checkpoint());
        byte[] sequenceCache = Files.readAllBytes(sequenceCheckpoint());
        JsonNode second = review.supplement(job, 2, material, "config", covered());
        assertThat(inputCounts).containsExactly(8, 8, 8, 8, 8, 8);
        assertThat(first.path("evidence")).hasSize(4);
        assertThat(first.path("evidence").get(0)).isEqualTo(before.path("evidence").get(0));
        assertThat(first.path("evidence").get(1).path("chunkIndex").asInt()).isEqualTo(2000);
        assertThat(first.path("evidence").get(2).path("chunkIndex").asInt()).isEqualTo(2001);
        assertThat(first.path("evidence").get(1).path("notes").toString()).contains("冲突");
        assertThat(second).isEqualTo(first);
        assertThat(keys.subList(3, 6)).containsExactlyInAnyOrderElementsOf(firstKeys);
        assertThat(firstKeys).allMatch(key -> key.startsWith("action-sequence-evidence-") && key.length() <= 100);
        assertThat(prompts).allMatch(prompt -> prompt.contains("不是整段视频") && prompt.contains("不能跨窗推断连续动作或因果"));
        assertThat(material).isEqualTo(before);
        verify(extractor, times(1)).extractSceneFrames(any(), any(), any(), eq(List.of(0.0, 2.0)));
        verify(sequences, times(1)).prepare(any(), any(), any(), anyList());
        verify(storage, times(140)).storeFile(any(), anyString(), eq("jpg"));
        verify(models, times(6)).run(eq(job), anyString(), anyString(), anyList(), any());
        assertThat(Files.readAllBytes(checkpoint())).isEqualTo(sceneCache);
        assertThat(Files.readAllBytes(sequenceCheckpoint())).isEqualTo(sequenceCache);
        assertThat(temporary.get()).doesNotExist();
        assertThat(sequenceTemporary.get()).doesNotExist();
        for (int run = 0; run < 2; run++) {
            assertRequestFrames(requestIndex(run, 2000), 0, new int[][]{{6, 7}, {6, 7}, {6, 7}, {6, 7}});
            assertRequestFrames(requestIndex(run, 2001), 4, new int[][]{{6, 7}, {6, 7}, {6, 7}, {6, 7}});
            assertRequestFrames(requestIndex(run, 2002), 8, new int[][]{{3, 3, 3, 4}, {3, 3, 3, 4}});
        }
        for (int chunk = 2000; chunk <= 2002; chunk++) {
            int firstIndex = requestIndex(0, chunk), secondIndex = requestIndex(1, chunk);
            assertThat(prompts.get(secondIndex)).isEqualTo(prompts.get(firstIndex));
            assertThat(mapper.<JsonNode>valueToTree(modelInputs.get(secondIndex)))
                    .isEqualTo(mapper.<JsonNode>valueToTree(modelInputs.get(firstIndex)));
        }
    }

    @Test
    void singleWindowStopsSplittingOnceEveryGridHasAtMostFourFrames() throws Exception {
        samples(1, 1);
        review.supplement(job, 2, material(), "config", covered());
        assertThat(inputCounts).containsExactly(4);
        assertRequestFrames(0, 0, new int[][]{{3, 3, 3, 4}});
        verify(models, times(1)).run(eq(job), anyString(), anyString(), anyList(), any());
    }

    @Test
    void shortWindowDoesNotAllocateEmptyGridsOrSplitBelowFourFrames() throws Exception {
        samples(1, 1);
        doAnswer(call -> sequenceSamples(call.getArgument(1), List.of(4), 4, List.of()))
                .when(sequences).prepare(any(), any(), any(), anyList());
        review.supplement(job, 2, material(), "config", covered());
        assertThat(inputCounts).containsExactly(1);
        assertRequestFrames(0, 0, new int[][]{{4}});
        verify(models, times(1)).run(eq(job), anyString(), anyString(), anyList(), any());
    }

    @Test
    void unevenWindowsSpendEightGridBudgetOnLargestRemainingGroupsWithoutDroppingFrames() throws Exception {
        samples(4, 4);
        doAnswer(call -> sequenceSamples(call.getArgument(1), List.of(24, 1, 5, 13), 43, List.of()))
                .when(sequences).prepare(any(), any(), any(), anyList());
        review.supplement(job, 2, material(), "config", covered());
        assertThat(inputCounts).containsExactly(8);
        assertRequestFrames(0, 0, new int[][]{{6, 6, 6, 6}, {1}, {5}, {6, 7}});
        verify(models, times(1)).run(eq(job), anyString(), anyString(), anyList(), any());
    }

    @Test
    void equalLargestGroupsGiveEarlierWindowTheLastAvailableGrid() throws Exception {
        samples(4, 4);
        doAnswer(call -> sequenceSamples(call.getArgument(1), List.of(9, 9, 9, 4), 31, List.of()))
                .when(sequences).prepare(any(), any(), any(), anyList());
        review.supplement(job, 2, material(), "config", covered());
        assertThat(inputCounts).containsExactly(8);
        assertRequestFrames(0, 0, new int[][]{{3, 3, 3}, {4, 5}, {4, 5}, {4}});
        verify(models, times(1)).run(eq(job), anyString(), anyString(), anyList(), any());
    }

    @Test
    void exceedingCoverageBudgetKeepsExplicitWarningsAndOldMaterialWithoutPretendingCompletion() throws Exception {
        samples(2, 121);
        ObjectNode source = material();
        ObjectNode result = review.supplement(job, 2, source, "config", covered());
        assertThat(result.path("coverageWarnings").toString()).contains("121", "2", "119", "不能宣称");
        assertThat(source.has("coverageWarnings")).isFalse();
        assertThat(result.path("evidence")).hasSize(2);
        assertThat(review.supplement(job, 2, source, "config", covered()).path("coverageWarnings"))
                .isEqualTo(result.path("coverageWarnings"));
    }

    @Test
    void cachedCoverageWithoutRequiredWarningAndCorruptIdentityFailInsteadOfBeingReused() throws Exception {
        samples(1, 2);
        review.supplement(job, 2, material(), "config", covered());
        Path checkpoint = checkpoint();
        ObjectNode saved = (ObjectNode) mapper.readTree(checkpoint.toFile());
        ObjectNode missingWarning = saved.deepCopy(); missingWarning.putArray("notes");
        mapper.writeValue(checkpoint.toFile(), missingWarning);
        assertThatThrownBy(() -> review.supplement(job, 2, material(), "config", covered())).hasMessageContaining("未记录限制");
        ObjectNode wrongIdentity = saved.deepCopy(); wrongIdentity.withObject("identity").put("videoRef", "another.mp4");
        mapper.writeValue(checkpoint.toFile(), wrongIdentity);
        assertThatThrownBy(() -> review.supplement(job, 2, material(), "config", covered())).hasMessageContaining("身份");
    }

    @Test
    void modelFactsBetweenActualFramesAreRejectedAndOriginalEvidenceStaysIntact() throws Exception {
        samples(2, 2);
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(call -> {
            ObjectNode wrong = evidence(2000);
            wrong.withArray("facts").addObject().put("timestampSeconds", 10.125).put("windowId", 0)
                    .put("type", "action").put("description", "不在附件时点");
            UnaryOperator<JsonNode> validator = call.getArgument(4);
            return validator.apply(wrong);
        });
        ObjectNode source = material(), before = source.deepCopy();
        assertThatThrownBy(() -> review.supplement(job, 2, source, "config", covered())).hasMessageContaining("实际附件时点");
        assertThat(source).isEqualTo(before);
    }

    @Test
    void modelCannotBindOneWindowsFrameToAnotherWindow() throws Exception {
        samples(2, 2);
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(call -> {
            ObjectNode wrong = evidence(2000);
            wrong.withArray("facts").addObject().put("timestampSeconds", 16).put("windowId", 0)
                    .put("type", "action").put("description", "借用另一个窗的时点");
            UnaryOperator<JsonNode> validator = call.getArgument(4);
            return validator.apply(wrong);
        });
        assertThatThrownBy(() -> review.supplement(job, 2, material(), "config", covered())).hasMessageContaining("本时间窗");
    }

    @Test
    void sequenceCacheBindsIdentityActualFrameCountAndWindowTimeline() throws Exception {
        samples(1, 1);
        review.supplement(job, 2, material(), "config", covered());
        Path checkpoint = sequenceCheckpoint();
        ObjectNode saved = (ObjectNode) mapper.readTree(checkpoint.toFile());
        ObjectNode wrongIdentity = saved.deepCopy(); wrongIdentity.withObject("identity").put("rules", "old");
        mapper.writeValue(checkpoint.toFile(), wrongIdentity);
        assertThatThrownBy(() -> review.supplement(job, 2, material(), "config", covered())).hasMessageContaining("身份");
        ObjectNode wrongCount = saved.deepCopy(); wrongCount.put("extractedFrames", 12);
        mapper.writeValue(checkpoint.toFile(), wrongCount);
        assertThatThrownBy(() -> review.supplement(job, 2, material(), "config", covered())).hasMessageContaining("实际图片数量");
        ObjectNode wrongWindow = saved.deepCopy(); ((ObjectNode) wrongWindow.path("sequences").get(0)).put("endSeconds", 12);
        mapper.writeValue(checkpoint.toFile(), wrongWindow);
        assertThatThrownBy(() -> review.supplement(job, 2, material(), "config", covered())).hasMessageContaining("帧与时间窗");
        verify(sequences, times(1)).prepare(any(), any(), any(), anyList());
    }

    @Test
    void sequenceBudgetLimitStaysVisibleAndMustNotDisappearFromCachedMedia() throws Exception {
        samples(1, 1);
        doAnswer(call -> sequenceSamples(call.getArgument(1), 1, 300,
                List.of("连续动作需300个时点，本次仅补13个；其余时间窗尚未覆盖")))
                .when(sequences).prepare(any(), any(), any(), anyList());
        ObjectNode result = review.supplement(job, 2, material(), "config", covered());
        assertThat(result.path("coverageWarnings").toString()).contains("300", "尚未覆盖");
        Path checkpoint = sequenceCheckpoint();
        ObjectNode saved = (ObjectNode) mapper.readTree(checkpoint.toFile()); saved.putArray("notes");
        mapper.writeValue(checkpoint.toFile(), saved);
        assertThatThrownBy(() -> review.supplement(job, 2, material(), "config", covered())).hasMessageContaining("未记录限制");
    }

    @Test
    void newSequenceMediaCanBeBuiltFromOldSceneCheckpointWithoutScanningAgain() throws Exception {
        samples(1, 1);
        review.supplement(job, 2, material(), "config", covered());
        byte[] oldScene = Files.readAllBytes(checkpoint());
        Files.delete(sequenceCheckpoint());
        review.supplement(job, 2, material(), "config", covered());
        assertThat(Files.readAllBytes(checkpoint())).isEqualTo(oldScene);
        verify(extractor, times(1)).extractSceneFrames(any(), any(), any(), anyList());
        verify(sequences, times(2)).prepare(any(), any(), any(), anyList());
    }

    @Test
    void sourceVideoBoundsChangeStopsBeforeSceneExtractionOrPublishing() throws Exception {
        when(extractor.probe(any(), any())).thenReturn(new Probe(70, true, 70));
        assertThatThrownBy(() -> review.supplement(job, 2, material(), "config", covered())).hasMessageContaining("时长");
        verify(extractor, never()).extractSceneFrames(any(), any(), any(), anyList());
        verifyNoInteractions(storage);
    }

    @Test
    void interruptionDuringStorageStopsBeforeCheckpointAndModelAndCleansTemporaryFrames() throws Exception {
        samples(2, 2);
        when(storage.storeFile(any(), anyString(), eq("jpg"))).thenAnswer(call -> { Thread.currentThread().interrupt(); return "/media/frame.jpg"; });
        try {
            assertThatThrownBy(() -> review.supplement(job, 2, material(), "config", covered())).isInstanceOf(CancellationException.class);
            verify(store, never()).saveMediaCheckpoint(any(), any());
            verify(models, never()).run(any(), anyString(), anyString(), anyList(), any());
            assertThat(temporary.get()).doesNotExist();
        } finally { Thread.interrupted(); }
    }

    @Test
    void configurationChangeAfterVisualResultCannotPublishNewEvidenceOrDiscardOldMaterial() throws Exception {
        samples(1, 1);
        AtomicBoolean changed = new AtomicBoolean();
        doAnswer(call -> { if (changed.get()) throw new BusinessException(409, "模型配置已变化"); return null; })
                .when(models).requireConfiguration(eq(job), eq("config"));
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(call -> { changed.set(true); return evidence(2000); });
        ObjectNode source = material(), before = source.deepCopy();
        assertThatThrownBy(() -> review.supplement(job, 2, source, "config", covered())).hasMessageContaining("配置已变化");
        assertThat(source).isEqualTo(before);
    }

    @Test
    void actionBatchesRunConcurrentlyButMergeInWindowOrderAndReportProgressOnCaller() throws Exception {
        samples(10, 10);
        CountDownLatch started = new CountDownLatch(3);
        List<CountDownLatch> release = List.of(new CountDownLatch(1), new CountDownLatch(1), new CountDownLatch(1));
        List<Integer> completionOrder = Collections.synchronizedList(new ArrayList<>());
        List<Thread> progressThreads = Collections.synchronizedList(new ArrayList<>());
        AtomicReference<Thread> owner = new AtomicReference<>();
        Semaphore completed = new Semaphore(0);
        ExecutorService caller = Executors.newSingleThreadExecutor();
        ObjectNode source = material(), before = source.deepCopy();
        doAnswer(call -> {
            String progress = call.getArgument(1);
            if (progress.contains("批）")) {
                progressThreads.add(Thread.currentThread());
                if (!progress.contains("已完成0/")) completed.release();
            }
            return null;
        }).when(store).progress(eq(job), anyString());
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(call -> {
            JsonNode context = context(call.getArgument(2));
            int chunk = context.path("chunkIndex").asInt();
            // Requests must all see only the original material, never another action batch's result.
            for (JsonNode prior : context.path("priorEvidence"))
                assertThat(prior.path("chunkIndex").asInt()).isLessThan(2000);
            started.countDown();
            await(release.get(chunk - 2000));
            completionOrder.add(chunk);
            return evidence(chunk);
        });
        try {
            Future<ObjectNode> result = caller.submit(() -> {
                owner.set(Thread.currentThread());
                return review.supplement(job, 2, source, "config", covered());
            });
            await(started);
            for (int index : List.of(2, 1, 0)) {
                release.get(index).countDown();
                assertThat(completed.tryAcquire(5, TimeUnit.SECONDS)).isTrue();
            }
            JsonNode output = result.get(5, TimeUnit.SECONDS);
            assertThat(completionOrder).containsExactly(2002, 2001, 2000);
            assertThat(output.path("evidence")).extracting(node -> node.path("chunkIndex").asInt())
                    .containsExactly(1, 2000, 2001, 2002);
            assertThat(progressThreads).hasSize(4).allMatch(thread -> thread == owner.get());
            assertThat(source).isEqualTo(before);
        } finally {
            release.forEach(CountDownLatch::countDown);
            caller.shutdownNow();
        }
    }

    @Test
    void actionFailureDrainsInflightBatchesWithoutSubmittingRemainingWindowsOrMutatingMaterial() throws Exception {
        samples(13, 13);
        CountDownLatch started = new CountDownLatch(3), fail = new CountDownLatch(1), save = new CountDownLatch(1);
        List<Integer> invoked = Collections.synchronizedList(new ArrayList<>());
        List<Integer> saved = Collections.synchronizedList(new ArrayList<>());
        BusinessException original = new BusinessException(502, "动作证据调用失败");
        ObjectNode source = material(), before = source.deepCopy();
        ExecutorService caller = Executors.newSingleThreadExecutor();
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(call -> {
            int chunk = context(call.getArgument(2)).path("chunkIndex").asInt();
            invoked.add(chunk);
            started.countDown();
            if (chunk == 2000) {
                await(fail);
                throw original;
            }
            await(save);
            saved.add(chunk);
            return evidence(chunk);
        });
        try {
            Future<ObjectNode> result = caller.submit(() -> review.supplement(job, 2, source, "config", covered()));
            await(started);
            fail.countDown();
            assertThatThrownBy(() -> result.get(100, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            assertThat(saved).isEmpty();
            save.countDown();
            assertThatThrownBy(() -> result.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class).hasCause(original);
            assertThat(invoked).containsExactlyInAnyOrder(2000, 2001, 2002);
            assertThat(saved).containsExactlyInAnyOrder(2001, 2002);
            assertThat(source).isEqualTo(before);
        } finally {
            fail.countDown(); save.countDown();
            caller.shutdownNow();
        }
    }

    @Test
    void interruptingActionReviewInterruptsEveryInflightBatchWithoutPublishingPartialEvidence() throws Exception {
        samples(10, 10);
        CountDownLatch started = new CountDownLatch(3), interrupted = new CountDownLatch(3), release = new CountDownLatch(1);
        AtomicReference<Throwable> failure = new AtomicReference<>();
        AtomicBoolean interruptFlag = new AtomicBoolean();
        ObjectNode source = material(), before = source.deepCopy();
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(call -> {
            started.countDown();
            try {
                await(release);
                return evidence(context(call.getArgument(2)).path("chunkIndex").asInt());
            } catch (CancellationException cancelled) {
                interrupted.countDown();
                throw cancelled;
            }
        });
        Thread caller = Thread.ofPlatform().unstarted(() -> {
            try { review.supplement(job, 2, source, "config", covered()); }
            catch (Throwable caught) {
                failure.set(caught);
                interruptFlag.set(Thread.currentThread().isInterrupted());
            }
        });
        try {
            caller.start();
            await(started);
            caller.interrupt();
            caller.join(5000);
            assertThat(caller.isAlive()).isFalse();
            await(interrupted);
            assertThat(failure.get()).isInstanceOf(CancellationException.class);
            assertThat(interruptFlag).isTrue();
            assertThat(source).isEqualTo(before);
        } finally {
            release.countDown();
            caller.interrupt();
            caller.join(5000);
        }
    }

    private int requestIndex(int run, int chunk) throws Exception {
        for (int index = run * 3; index < run * 3 + 3; index++)
            if (context(prompts.get(index)).path("chunkIndex").asInt() == chunk) return index;
        throw new AssertionError("缺少动作补证请求 " + chunk);
    }

    private static void await(CountDownLatch latch) {
        try {
            if (!latch.await(5, TimeUnit.SECONDS)) throw new AssertionError("等待动作并发测试信号超时");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new CancellationException("动作并发测试已中断");
        }
    }

    private void samples(int count, int uncovered) throws Exception {
        when(extractor.extractSceneFrames(any(), any(), any(), anyList())).thenAnswer(call -> {
            Path temporaryDirectory = call.getArgument(1); temporary.set(temporaryDirectory);
            List<TimedFrame> frames = new ArrayList<>(); List<SceneGap> gaps = new ArrayList<>();
            for (int index = 0; index < count; index++) {
                double time = 11 + index * 6;
                Path picture = picture(temporaryDirectory.resolve("sample-" + index + ".jpg"), index);
                frames.add(new TimedFrame(time, picture)); gaps.add(new SceneGap(time - 0.2, time + 0.2, time, time));
            }
            return new SceneSamples(frames, gaps, Math.max(1, uncovered + 1), uncovered, List.of());
        });
        when(sequences.prepare(any(), any(), any(), anyList())).thenAnswer(call ->
                sequenceSamples(call.getArgument(1), count, count * 13, List.of()));
    }

    private SequenceSamples sequenceSamples(Path temporaryDirectory, int count, int requested, List<String> notes) throws Exception {
        List<Integer> frameCounts = new ArrayList<>();
        for (int window = 0; window < count; window++) frameCounts.add(13);
        return sequenceSamples(temporaryDirectory, frameCounts, requested, notes);
    }

    private SequenceSamples sequenceSamples(Path temporaryDirectory, List<Integer> frameCounts, int requested, List<String> notes) throws Exception {
        sequenceTemporary.set(temporaryDirectory);
        List<Sequence> windows = new ArrayList<>();
        int extracted = 0;
        for (int window = 0; window < frameCounts.size(); window++) {
            double start = 10 + window * 6;
            List<TimedFrame> frames = new ArrayList<>();
            for (int index = 0; index < frameCounts.get(window); index++) {
                Path file = picture(temporaryDirectory.resolve("sequence-" + window + "-" + index + ".jpg"), index);
                frames.add(new TimedFrame(start + index * 0.25, file));
            }
            windows.add(new Sequence(start, frames.getLast().timestampSeconds(), frames));
            extracted += frames.size();
        }
        return new SequenceSamples(windows, requested, extracted, notes);
    }

    private void assertRequestFrames(int requestIndex, int firstWindow, int[][] gridSizesByWindow) throws Exception {
        JsonNode context = context(prompts.get(requestIndex));
        assertThat(context.path("attachmentLayout").asText()).isEqualTo("window-grid-v2");
        assertThat(context.path("windows")).hasSize(gridSizesByWindow.length);
        List<AiMultimodalInputVO> inputs = modelInputs.get(requestIndex);
        List<Double> seenTimes = new ArrayList<>();
        List<String> seenCells = new ArrayList<>();
        int attachment = 0, frame = 0;
        for (int windowOffset = 0; windowOffset < gridSizesByWindow.length; windowOffset++) {
            int window = firstWindow + windowOffset, sequenceIndex = 0;
            JsonNode range = context.path("windows").get(windowOffset);
            assertThat(range.path("windowId").asInt()).isEqualTo(window);
            assertThat(range.path("startSeconds").asDouble()).isEqualTo(10 + window * 6.0);
            for (int part = 0; part < gridSizesByWindow[windowOffset].length; part++) {
                int size = gridSizesByWindow[windowOffset][part];
                String id = "action-window-" + window + "-" + part;
                AiMultimodalInputVO input = inputs.get(attachment);
                assertThat(input.getId()).isEqualTo(id);
                int columns = Math.min(4, (int) Math.ceil(Math.sqrt(size)));
                int rows = (size + columns - 1) / columns;
                BufferedImage grid = ImageIO.read(new ByteArrayInputStream(Base64.getDecoder().decode(input.getData())));
                // Each source is 8 by 12 pixels; six-pixel gaps must not resize source cells.
                assertThat(grid.getWidth()).isEqualTo(columns * 8 + (columns - 1) * 6);
                assertThat(grid.getHeight()).isEqualTo(rows * 12 + (rows - 1) * 6);
                for (int position = 0; position < size; position++) {
                    JsonNode binding = context.path("frames").get(frame++);
                    assertThat(binding.path("inputId").asText()).isEqualTo(id);
                    assertThat(binding.path("windowId").asInt()).isEqualTo(window);
                    assertThat(binding.path("sequenceIndex").asInt()).isEqualTo(sequenceIndex);
                    assertThat(binding.path("attachmentIndex").asInt()).isEqualTo(attachment);
                    assertThat(binding.path("row").asInt()).isEqualTo(position / columns);
                    assertThat(binding.path("column").asInt()).isEqualTo(position % columns);
                    assertThat(binding.path("timestampSeconds").asDouble()).isEqualTo(10 + window * 6 + sequenceIndex * 0.25);
                    assertThat(binding.path("resourceUrl").asText()).isEqualTo("/media/sequence-" + window + "-" + sequenceIndex + ".jpg");
                    seenTimes.add(binding.path("timestampSeconds").asDouble());
                    seenCells.add(id + ":" + binding.path("row").asInt() + ":" + binding.path("column").asInt());
                    sequenceIndex++;
                }
                attachment++;
            }
            assertThat(range.path("frameCount").asInt()).isEqualTo(sequenceIndex);
            assertThat(range.path("endSeconds").asDouble()).isEqualTo(10 + window * 6 + (sequenceIndex - 1) * 0.25);
        }
        assertThat(context.path("frames")).hasSize(frame);
        assertThat(inputs).hasSize(attachment);
        assertThat(inputs.size()).isLessThanOrEqualTo(8);
        assertThat(seenTimes).doesNotHaveDuplicates();
        assertThat(seenCells).doesNotHaveDuplicates();
    }

    private Path picture(Path file, int color) throws Exception {
        BufferedImage image = new BufferedImage(8, 12, BufferedImage.TYPE_INT_RGB);
        for (int x = 0; x < 8; x++) for (int y = 0; y < 12; y++) image.setRGB(x, y, 0x337799 + color);
        ImageIO.write(image, "jpg", file.toFile());
        return file;
    }

    private JsonNode context(String prompt) throws Exception {
        return mapper.readTree(prompt.substring(prompt.indexOf("\ncontext：\n") + "\ncontext：\n".length()));
    }

    private Path checkpoint() throws Exception {
        try (var entries = Files.list(files.path("job"))) {
            return entries.filter(path -> path.getFileName().toString().startsWith("action-scene-frames-")).findFirst().orElseThrow();
        }
    }

    private Path sequenceCheckpoint() throws Exception {
        try (var entries = Files.list(files.path("job"))) {
            return entries.filter(path -> path.getFileName().toString().startsWith("action-sequence-frames-")).findFirst().orElseThrow();
        }
    }

    private ObjectNode material() {
        ObjectNode material = mapper.createObjectNode().put("durationSeconds", 100);
        ObjectNode prior = evidence(1);
        prior.withArray("facts").addObject().put("timestampSeconds", 11).put("type", "action").put("description", "物件后续状态变化");
        prior.withArray("notes").add("当前抽样未确认具体变化过程。");
        material.putArray("evidence").add(prior); material.putArray("segments"); material.putArray("subtitles");
        return material;
    }

    private ObjectNode evidence(int chunk) {
        ObjectNode result = mapper.createObjectNode().put("kind", "evidence").put("episode", 2).put("chunkIndex", chunk);
        result.putArray("facts"); result.putArray("identities"); result.putArray("notes"); return result;
    }

    private List<Frame> covered() {
        return List.of(new Frame(2, "/old/2.jpg", "image/jpeg", "AQ==", 1), new Frame(0, "/old/0.jpg", "image/jpeg", "AQ==", 1));
    }
}
