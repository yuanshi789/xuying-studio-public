package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiMultimodalInputVO;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.entity.ai.ApiConfig;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.ai.ApiConfigService;
import com.stonewu.fusion.service.outline.OutlineVideoEvidenceProcessor;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient;
import com.stonewu.fusion.service.outline.OutlineSubtitleFrameProcessor;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.apache.poi.xssf.usermodel.XSSFWorkbook;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.util.ReflectionTestUtils;

import javax.imageio.ImageIO;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyDouble;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.contains;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.ArgumentMatchers.startsWith;
import static org.mockito.AdditionalAnswers.returnsArgAt;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.spy;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineWorkflowLifecycleTests {
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
    private final OutlineWorkflowDocuments documents = new OutlineWorkflowDocuments();
    private final OutlineWorkflowModelRunner models = mock(OutlineWorkflowModelRunner.class);
    private final OutlineVideoEvidenceProcessor evidence = mock(OutlineVideoEvidenceProcessor.class);
    private final OutlineWorkbookProcessor workbooks = mock(OutlineWorkbookProcessor.class);
    private final MediaStorageService storage = mock(MediaStorageService.class);
    private final ProjectService projects = mock(ProjectService.class);
    private final OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(3);
    private final OutlineWorkflowQuality quality = mock(OutlineWorkflowQuality.class);
    private final OutlineSubtitleClient subtitles = mock(OutlineSubtitleClient.class);
    private final OutlineSubtitleFrameProcessor subtitleFrames = mock(OutlineSubtitleFrameProcessor.class);
    private final OutlineWorkflowWorker worker = new OutlineWorkflowWorker(store, files, documents, models, parallelism, new OutlineWorkflowLengthRepair(models, mapper),
            evidence, workbooks, storage, projects, mapper, mock(OutlineWorkflowCancellation.class),
                new OutlineEpisodePipeline(mock(OutlineWorkflowCancellation.class)), quality, subtitles, subtitleFrames, mock(OutlineActionGapReview.class, returnsArgAt(2)), new OutlineEpisodeConcurrency(1));

    @BeforeEach
    void reviewEveryOriginalAndUseTheResponseValidatorForMockedModelCalls() {
        when(models.configurationFingerprint(any())).thenReturn("test-effective-configuration");
        when(subtitles.validate(any(), anyDouble())).thenAnswer(invocation -> invocation.getArgument(0));
        when(subtitles.readCheckpoint(any(), anyDouble())).thenAnswer(invocation ->
                new OutlineSubtitleClient(mapper, "http://127.0.0.1:1").readCheckpoint(invocation.getArgument(0), invocation.getArgument(1)));
        ObjectNode savedSubtitles = mapper.createObjectNode().put("recognitionVersion", "spatial-consensus-v3").put("sampleIntervalSeconds", 0.5);
        savedSubtitles.putArray("segments");
        when(files.json(contains("/subtitles-"))).thenReturn(savedSubtitles);
        when(quality.reviewDetailed(any(), anyString(), any(), any())).thenAnswer(invocation -> {
            ObjectNode reviewed = invocation.getArgument(2, JsonNode.class).deepCopy();
            reviewed.putArray("qualityWarnings");
            return OutlineWorkflowReviewFixtures.reviewed(reviewed);
        });
        when(quality.reviewCore(any(), anyString(), any(), any())).thenAnswer(invocation ->
                invocation.getArgument(2, JsonNode.class).deepCopy());
        when(models.run(any(), anyString(), anyString(), anyList(), any(), any())).thenAnswer(invocation ->
                models.run(invocation.getArgument(0), invocation.getArgument(1), invocation.getArgument(2),
                        invocation.getArgument(3), invocation.getArgument(4)));
    }

    @AfterEach
    void close() { worker.close(); parallelism.close(); }

    @ParameterizedTest
    @ValueSource(strings = {"original", "replacement"})
    void unversionedJobsAreReadOnlyAndNeverFallThroughToAnotherEngine(String kind) {
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        OutlineJob job = new OutlineJob("legacy", 11, 7, kind, "running", "", null,
                "replacement".equals(kind) ? "source" : null, 3L, mapper.createObjectNode(),
                null, null, null, "lease", LocalDateTime.now());

        assertThatThrownBy(() -> worker.execute(job))
                .isInstanceOfSatisfying(BusinessException.class, error -> assertThat(error.getCode()).isEqualTo(409))
                .hasMessageContaining("历史旧执行器已停用");
        verifyNoInteractions(models, evidence, workbooks, storage, files);
        verify(store, never()).finish(any(), any(), any(), any(), any(), any());
    }

    // 交付层走现行任务入口和真实审校、临时文件、模板及工作簿处理器。外部模型仅提供响应样本。
    @ParameterizedTest(name = "项目视频交付；事实冲突持续存在={0}")
    @ValueSource(booleans = {false, true})
    void projectVideoStoresOnlyApprovedWorkbooksAndPreservesRejectedEvidence(boolean contradiction, @TempDir Path root)
            throws Exception {
        var localFiles = new OutlineWorkflowFiles(mapper, root.toString());
        var excel = spy(new OutlineWorkbookProcessor());
        var reviewer = new OutlineWorkflowQuality(models, documents, store, null);
        var videoModels = mock(OutlineProjectVideoModels.class);
        var extraction = new OutlineProjectVideoExtraction(models, store, localFiles, documents, reviewer, mapper, videoModels);
        ReflectionTestUtils.setField(extraction, "configuredMode", OutlineProjectVideoExtraction.MODE);
        AiModel model = new AiModel();
        model.setId(3L);
        model.setApiConfigId(17L);
        model.setCode("fixture-video");
        model.setModelType(1);
        model.setStatus(1);
        model.setMultimodalInputTypes(List.of("video"));
        model.setMultimodalInputTransports(Map.of("video", List.of("base64")));
        when(videoModels.require(3L)).thenReturn(model);
        var video = new MockMultipartFile("file", "第1集.mp4", "video/mp4", OutlineProjectVideoExtractionTests.videoOfSize(69));
        String hash = OutlineProjectVideoExtraction.validateUpload(video);
        String path = localFiles.upload("job", video, true);
        ObjectNode payload = mapper.createObjectNode().put("title", "测试剧名").put("template", localFiles.template("job"))
                .put("lengthRevision", 2).put("tolerancePercent", 10);
        extraction.configure(payload, model);
        payload.putArray("expectedEpisodes").add(1);
        payload.putObject("videos").putObject("1").put("path", path).put("size", video.getSize()).put("sha256", hash);
        OutlineJob job = new OutlineJob("job", 11L, 7L, "original", "running", "", null,
                null, 3L, payload, null, null, null, "lease", LocalDateTime.now());
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        doAnswer(call -> { call.getArgument(1, Runnable.class).run(); return null; }).when(store).saveMediaCheckpoint(eq(job), any());
        respondToVideoReviews(job, contradiction);
        Path output = root.resolve("original.xlsx");
        when(storage.storeBytes(any(), eq("outline/7/11/workflow/results"), eq("xlsx"))).thenAnswer(call -> {
            Files.write(output, call.getArgument(0, byte[].class));
            return "/generated/original.xlsx";
        });
        var delivery = new OutlineWorkflowWorker(store, localFiles, documents, models, parallelism, null,
                evidence, excel, storage, projects, mapper, null, null, reviewer, subtitles, subtitleFrames, null, null);
        ReflectionTestUtils.setField(delivery, "projectVideoExtraction", extraction);
        try { delivery.execute(job); } finally { delivery.close(); }

        var saved = ArgumentCaptor.forClass(JsonNode.class);
        if (contradiction) {
            verify(models, times(2)).run(eq(job), startsWith("quality-repair-"), anyString(), anyList(), any(), any());
            verify(store).finish(eq(job), eq("failed"), contains("金额仍有矛盾"), saved.capture(), isNull(), isNull());
            verify(store, never()).finish(eq(job), eq("completed"), any(), any(), any(), any());
            verify(excel, never()).export(any(), any());
            verifyNoInteractions(storage);
            assertThat(output).doesNotExist();
            assertThat(saved.getValue().path("rejectedReviewRevision").intValue()).isEqualTo(2);
            assertThat(saved.getValue().at("/qualityIssues/0/code").asText()).isEqualTo("contradiction");
            assertThat(saved.getValue().at("/qualityIssues/0/draftQuote").asText()).isEqualTo("六百三");
            assertThat(saved.getValue().path("qualityWarnings")).hasSize(1);
        } else {
            verify(store).finish(eq(job), eq("completed"), isNull(), saved.capture(), isNull(), eq("/generated/original.xlsx"));
            verify(excel).export(any(), any());
            assertThat(output).isRegularFile();
            JsonNode reloaded = documents.importOriginal(excel.parse(Files.readAllBytes(output)));
            assertThat(reloaded.path("episodes")).isEqualTo(saved.getValue().path("episodes"));
            assertThat(saved.getValue().path("qualityWarnings")).isEmpty();
        }
        assertThat(saved.getValue().path("projectVideoEngine").asText()).isEqualTo(OutlineProjectVideoExtraction.ENGINE);
        assertThat(OutlineWorkflowWorker.lengthWarnings(saved.getValue(), 10)).isEmpty();
        assertThat(saved.getValue().at("/originalCheckpoints/1").asText()).hasSize(64);
        var previews = localFiles.readJsonDocuments(job.id());
        assertThat(previews).hasSize(1);
        assertThat(previews.getFirst().at("/result/episodes")).isEqualTo(saved.getValue().path("episodes"));
        assertThat(previews.getFirst().at("/result/qualityIssues")).isEqualTo(saved.getValue().path("qualityIssues"));
    }

    private void respondToVideoReviews(OutlineJob job, boolean contradiction) {
        doAnswer(call -> {
            String stage = call.getArgument(1);
            UnaryOperator<JsonNode> validate = call.getArgument(4);
            assertThat(call.getArgument(3, List.class)).hasSize(1);
            if (stage.startsWith("project-video-extract-")) {
                ObjectNode draft = result("original", 1, "甲");
                ((ObjectNode) draft.at("/episodes/0")).put("content", "六百三" + "甲".repeat(497));
                return validate.apply(draft);
            }
            if (stage.startsWith("quality-repair-")) {
                ObjectNode repair = mapper.createObjectNode().put("kind", "quality_repair").put("episode", 1);
                repair.putObject("fields").putArray("content").addObject().putArray("edits");
                repair.putArray("notes");
                return validate.apply(repair);
            }
            assertThat(stage.startsWith("quality-1-") || stage.startsWith("narrative-quality-1-")).isTrue();
            ObjectNode review = mapper.createObjectNode().put("kind", "quality_review").put("episode", 1);
            var issues = review.putArray("issues");
            if (contradiction && stage.startsWith("quality-1-")) {
                issues.addObject().put("field", "content").put("code", "contradiction").put("draftQuote", "六百三")
                        .put("detail", "金额仍有矛盾").put("evidence", "字幕显示六万三");
            }
            return validate.apply(review);
        }).when(models).run(eq(job), anyString(), anyString(), anyList(), any(), any());
        when(models.run(eq(job), startsWith("core-quality-"), anyString(), eq(List.of()), any())).thenAnswer(call -> {
            UnaryOperator<JsonNode> validate = call.getArgument(4);
            ObjectNode review = mapper.createObjectNode().put("kind", "core_quality_review");
            review.putArray("issues");
            return validate.apply(review);
        });
    }

    // 旧算法仅作分块、证据和上下文的单元回归，不经过任务调度，也不得自行交付结果。
    private JsonNode extractLegacyAlgorithm(OutlineJob job) {
        JsonNode result = ReflectionTestUtils.invokeMethod(worker, "extract", job);
        assertThat(result).isNotNull();
        verifyNoInteractions(storage, workbooks);
        verify(store, never()).finish(any(), any(), any(), any(), any(), any());
        return result;
    }

    @Test
    void ignoresLegacyDraftCheckpointsAndMergesConcurrentFactsBeforeReviewingEveryEpisode() throws Exception {
        ObjectNode payload = mapper.createObjectNode().put("title", "测试剧名").put("tolerancePercent", 10)
                .put("template", "template.xlsx");
        payload.putArray("expectedEpisodes").add(1).add(2);
        OutlineJob job = new OutlineJob("original", 11, 7, "original", "running", "", null,
                null, 3L, payload, null, null, null, "lease", LocalDateTime.now());
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        when(store.get("original")).thenReturn(job);
        ObjectNode first = result("original", 1, "甲");
        when(store.step("original", "original-1-v0")).thenReturn(new OutlineWorkflowStore.Step("done", "completed", first));
        when(files.json("original/evidence-1.json")).thenReturn(mapper.valueToTree(new OutlineVideoEvidenceRespVO(
                "第1集.mp4", "/source-1.mp4", null, null, 10, 2, false, null, "", List.of(), List.of(chunk(1)), List.of())));
        var chunks = List.of(chunk(1), chunk(2), chunk(3));
        var savedEvidence = new OutlineVideoEvidenceRespVO("第2集.mp4", "/source.mp4", null, null,
                30, 2, false, null, "", List.of(), chunks, List.of("没有音轨"));
        when(files.json("original/evidence-2.json")).thenReturn(mapper.valueToTree(savedEvidence));
        CountDownLatch allStarted = new CountDownLatch(3), secondAndThirdFinished = new CountDownLatch(2);
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(invocation -> {
            String key = invocation.getArgument(1);
            String prompt = invocation.getArgument(2);
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            if (key.startsWith("evidence-1-")) {
                ObjectNode facts = mapper.createObjectNode().put("kind", "evidence").put("episode", 1).put("chunkIndex", 1);
                facts.putArray("facts").addObject().put("timestampSeconds", 0).put("type", "action").put("description", "第一集事实");
                facts.putArray("notes"); facts.putArray("identities");
                return validator.apply(facts);
            }
            if (key.startsWith("original-1-v0-narrative-v1-")) return validator.apply(first);
            if (key.startsWith("evidence-2-")) {
                int index = Integer.parseInt(key.split("-")[2]);
                allStarted.countDown();
                assertThat(allStarted.await(5, TimeUnit.SECONDS)).isTrue();
                if (index == 1) assertThat(secondAndThirdFinished.await(5, TimeUnit.SECONDS)).isTrue();
                ObjectNode facts = mapper.createObjectNode().put("kind", "evidence").put("episode", 2).put("chunkIndex", index);
                facts.putArray("facts").addObject().put("timestampSeconds", (index - 1) * 10).put("type", "action").put("description", "片段" + index);
                facts.putArray("notes"); facts.putArray("identities");
                JsonNode checked = validator.apply(facts);
                if (index != 1) secondAndThirdFinished.countDown();
                return checked;
            }
            if (key.startsWith("original-2-v0-narrative-v1-")) {
                assertThat(secondAndThirdFinished.getCount()).isZero();
                JsonNode material = mapper.readTree(prompt.substring(prompt.indexOf("videoEvidence：\n") + "videoEvidence：\n".length()));
                assertThat(material.path("evidence").findValuesAsText("chunkIndex")).containsExactly("1", "2", "3");
                assertThat(prompt).contains("上下浮动 10%");
                return validator.apply(result("original", 2, "乙"));
            }
            assertThat(key).startsWith("consolidate-v0-length-r0-narrative-v1-");
            ObjectNode consolidation = mapper.createObjectNode().put("kind", "consolidation").put("title", "测试剧名");
            consolidation.putArray("events"); consolidation.putArray("characters"); consolidation.putArray("notes");
            return validator.apply(consolidation);
        });

        JsonNode extracted = extractLegacyAlgorithm(job);

        verify(files, times(2)).json("original/evidence-1.json");
        verifyNoInteractions(evidence);
        verify(subtitles, times(2)).readCheckpoint(any(), anyDouble());
        verify(subtitles, times(2)).validate(any(), anyDouble());
        verify(models, never()).run(eq(job), eq("original-1-v0"), anyString(), anyList(), any());
        assertThat(extracted.path("episodes").findValuesAsText("episode")).containsExactly("1", "2");
        assertThat(extracted.path("episodes").get(0)).isEqualTo(first.path("episodes").get(0));
        verify(quality).reviewDetailed(eq(job), startsWith("original-1-v0-narrative-v1-"), any(), any());
        verify(quality).reviewDetailed(eq(job), startsWith("original-2-v0-narrative-v1-"), any(), any());
        verify(quality).reviewCore(eq(job), startsWith("consolidate-v0-length-r0-narrative-v1-"), any(), any());
    }

    @Test
    void prefetchesEveryNextEpisodeChunkDuringWritingButAddsOnlyCompletedPriorContext() throws Exception {
        ObjectNode payload = mapper.createObjectNode().put("title", "测试剧名").put("tolerancePercent", 10).put("template", "template.xlsx");
        payload.putArray("expectedEpisodes").add(1).add(2);
        OutlineJob job = new OutlineJob("original", 11, 7, "original", "running", "", null,
                null, 3L, payload, null, null, null, "lease", LocalDateTime.now());
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        when(store.get("original")).thenReturn(job);
        for (int episode : List.of(1, 2)) {
            List<OutlineVideoEvidenceRespVO.Chunk> chunks = new ArrayList<>();
            for (int index = 1; index <= 5; index++) {
                double start = (index - 1) * 10;
                var frame = new OutlineVideoEvidenceRespVO.Frame(start, "/frame-" + episode + "-" + index, "image/png", frameData(episode, index), 100);
                var segment = new OutlineVideoEvidenceRespVO.Segment(start, start + 9, "本集对白" + episode + "-" + index);
                chunks.add(new OutlineVideoEvidenceRespVO.Chunk(index, start, index * 10, List.of(frame), List.of(segment)));
            }
            var tail = new OutlineVideoEvidenceRespVO.Segment(49, 50, "尾部对白" + episode);
            when(files.json("original/evidence-" + episode + ".json")).thenReturn(mapper.valueToTree(new OutlineVideoEvidenceRespVO(
                    "第" + episode + "集.mp4", "/source.mp4", "/audio.wav", "/transcript.json", 50, 2,
                    true, "zh", "对白", List.of(tail), chunks, List.of("抽样限制保留"))));
        }
        CountDownLatch nextStarted = new CountDownLatch(3), releaseNext = new CountDownLatch(1);
        doAnswer(invocation -> {
            ObjectNode reviewed = invocation.getArgument(2, JsonNode.class).deepCopy();
            reviewed.putArray("qualityWarnings");
            if (reviewed.path("episodes").get(0).path("episode").asInt() == 1) {
                ((ObjectNode) reviewed.path("episodes").get(0)).put("summary", "修".repeat(50));
                releaseNext.countDown();
            }
            return OutlineWorkflowReviewFixtures.reviewed(reviewed);
        }).when(quality).reviewDetailed(eq(job), anyString(), any(), any());
        ObjectNode namedSubtitle = mapper.createObjectNode().put("recognitionVersion", "spatial-consensus-v3").put("sampleIntervalSeconds", 0.5);
        namedSubtitle.putArray("segments").addObject().put("start", 0).put("end", 1).put("text", "林青 母亲")
                .put("confidence", 0.9).put("sampleCount", 2).put("representativeTimestampSeconds", 0.5)
                .putArray("bounds").add(0.1).add(0.7).add(0.9).add(0.9);
        when(files.json("original/subtitles-1-v3.json")).thenReturn(namedSubtitle);
        AtomicInteger activeModels = new AtomicInteger(), peakModels = new AtomicInteger(), nextChunks = new AtomicInteger();
        Thread main = Thread.currentThread();
        doAnswer(invocation -> {
            if (Thread.currentThread() != main)
                assertThat(OutlineEpisodeProgress.publish(job, invocation.getArgument(1))).as("本集工作线程捕获进度").isTrue();
            return null;
        })
                .when(store).progress(eq(job), anyString());
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(invocation -> {
            peakModels.accumulateAndGet(activeModels.incrementAndGet(), Math::max);
            try {
                String key = invocation.getArgument(1);
                String prompt = invocation.getArgument(2);
                UnaryOperator<JsonNode> validator = invocation.getArgument(4);
                if (key.startsWith("evidence-")) {
                    String[] parts = key.split("-");
                    int episode = Integer.parseInt(parts[1]), index = Integer.parseInt(parts[2]);
                    List<AiMultimodalInputVO> inputs = invocation.getArgument(3);
                    assertThat(inputs).hasSize(1);
                    assertThat(inputs.getFirst().getData()).isEqualTo(frameData(episode, index));
                    assertThat(prompt).contains("本集对白" + episode + "-" + index).doesNotContain("previousContext");
                    if (episode == 2) {
                        nextChunks.incrementAndGet(); nextStarted.countDown();
                        assertThat(releaseNext.await(5, TimeUnit.SECONDS)).isTrue();
                    }
                    ObjectNode facts = mapper.createObjectNode().put("kind", "evidence").put("episode", episode).put("chunkIndex", index);
                    facts.putArray("facts").addObject().put("timestampSeconds", (index - 1) * 10).put("type", "action").put("description", "事实" + index);
                    facts.putArray("notes"); facts.putArray("identities"); return validator.apply(facts);
                }
                if (key.startsWith("visual-continuity-")) {
                    int episode = Integer.parseInt(key.split("-")[2]);
                    List<AiMultimodalInputVO> inputs = invocation.getArgument(3);
                    assertThat(inputs).hasSize(episode == 1 ? 5 : 6);
                    assertThat(inputs.getFirst().getName()).contains("第" + episode + "集", "0.0");
                    assertThat(inputs.get(4).getName()).contains("第" + episode + "集", "40.0");
                    assertThat(prompt).contains("尾部对白" + episode, "事实1", "事实5", "previousContext");
                    JsonNode context = mapper.readTree(prompt.substring(prompt.indexOf("context：\n") + "context：\n".length()));
                    if (episode == 2) {
                        assertThat(context.path("previousContext").path("recentSummaries").get(0).path("summary").asText())
                                .isEqualTo("修".repeat(50));
                        assertThat(context.path("referenceFrames")).hasSize(1);
                        JsonNode reference = context.path("referenceFrames").get(0);
                        assertThat(reference.path("sourceEpisode").asInt()).isEqualTo(1);
                        assertThat(reference.path("visualIdentities").get(0).path("name").asText()).isEqualTo("林青");
                        assertThat(reference.path("visualIdentities").get(0).path("basis").asText()).isEqualTo("本集0秒姓名牌与连续行动明确对应林青");
                        assertThat(reference.path("referenceKind").asText()).isEqualTo("model-matched-frame");
                        assertThat(reference.path("relationshipScope").asText()).isEqualTo("source-episode-only");
                        assertThat(reference.path("resourceUrl").asText()).isEqualTo("/frame-1-1");
                        assertThat(reference.path("attachmentIndex").asInt()).isEqualTo(5);
                    } else {
                        assertThat(context.path("referenceFrames")).isEmpty();
                    }
                    ObjectNode facts = mapper.createObjectNode().put("kind", "evidence").put("episode", episode).put("chunkIndex", 0);
                    facts.putArray("facts").addObject().put("timestampSeconds", 40).put("type", "action").put("description", "跨段画面确认是同一家人");
                    facts.putArray("identityAnchors");
                    facts.putArray("notes"); facts.putArray("identities");
                    if (episode == 1) {
                        facts.withArray("identities").addObject().put("label", "姓名牌旁女子").put("name", "林青")
                                .put("relationship", "母亲").put("basis", "本集0秒姓名牌与连续行动明确对应林青");
                        facts.withArray("identityAnchors").addObject().put("identityIndex", 0).put("timestampSeconds", 0);
                    }
                    return validator.apply(facts);
                }
                if (key.startsWith("original-1-v0-narrative-v1-") && !key.contains("-length-")) {
                    assertThat(nextStarted.await(5, TimeUnit.SECONDS)).isTrue();
                    ObjectNode draft = result("original", 1, "原");
                    ((ObjectNode) draft.path("episodes").get(0)).put("summary", "原".repeat(44));
                    draft.withArray("characters").addObject().put("id", 1).put("name", "林青")
                            .put("identity", "母亲").put("traits", "护家").put("arc", "主动联络").put("outcome", "家人同行");
                    return validator.apply(draft);
                }
                if (key.startsWith("original-2-v0-narrative-v1-")) {
                    JsonNode material = mapper.readTree(prompt.substring(prompt.indexOf("videoEvidence：\n") + "videoEvidence：\n".length()));
                    assertThat(material.path("evidence").findValuesAsText("chunkIndex")).containsExactly("1", "2", "3", "4", "5", "0");
                    assertThat(material.path("evidence").get(5).path("facts").get(0).path("description").asText())
                            .isEqualTo("跨段画面确认是同一家人");
                    assertThat(material.path("previousContext").path("recentSummaries").get(0).path("summary").asText()).isEqualTo("修".repeat(50));
                    assertThat(material.path("previousContext").path("recentSummaries").findValuesAsText("sourceEpisode")).containsExactly("1");
                    assertThat(material.path("segments").get(0).path("text").asText()).isEqualTo("尾部对白2");
                    assertThat(material.path("warnings").get(0).asText()).isEqualTo("抽样限制保留");
                    return validator.apply(result("original", 2, "乙"));
                }
                assertThat(key).startsWith("consolidate-v0-length-r0-narrative-v1-");
                ObjectNode consolidation = mapper.createObjectNode().put("kind", "consolidation").put("title", "测试剧名");
                consolidation.putArray("events"); consolidation.putArray("characters"); consolidation.putArray("notes");
                return validator.apply(consolidation);
            } finally { activeModels.decrementAndGet(); }
        });
        JsonNode extracted;
        try { extracted = extractLegacyAlgorithm(job); }
        finally { releaseNext.countDown(); }
        assertThat(extracted.path("episodes").findValuesAsText("episode")).containsExactly("1", "2");
        assertThat(extracted.at("/episodes/0/summary").asText()).isEqualTo("修".repeat(50));
        assertThat(nextChunks).hasValue(5);
        assertThat(peakModels).hasValue(4);
        verifyNoInteractions(evidence);
        verify(models).run(eq(job), startsWith("visual-continuity-1-narrative-v1-"), anyString(), anyList(), any());
        verify(models).run(eq(job), startsWith("visual-continuity-2-narrative-v1-"), anyString(), anyList(), any());
        assertThat(OutlineWorkflowWorker.qualityWarnings(extracted)).isEmpty();
    }

    private OutlineVideoEvidenceRespVO.Chunk chunk(int index) {
        return new OutlineVideoEvidenceRespVO.Chunk(index, (index - 1) * 10, index * 10, List.of(), List.of());
    }

    private String frameData(int episode, int index) throws IOException {
        BufferedImage image = new BufferedImage(24, 16, BufferedImage.TYPE_INT_RGB);
        for (int y = 0; y < image.getHeight(); y++) for (int x = 0; x < image.getWidth(); x++)
            image.setRGB(x, y, episode * 10000 + index * 50);
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        ImageIO.write(image, "png", bytes);
        return Base64.getEncoder().encodeToString(bytes.toByteArray());
    }

    @Test
    void addsSubtitleCheckpointToExistingMediaAndKeepsQualityIssuesPendingEvenWhenLengthsPass() throws Exception {
        ObjectNode payload = mapper.createObjectNode().put("title", "测试剧名").put("tolerancePercent", 10)
                .put("template", "template.xlsx");
        payload.putArray("expectedEpisodes").add(57);
        payload.putObject("videos").putObject("57").put("path", "video-57.mp4");
        OutlineJob job = new OutlineJob("original", 11, 7, "original", "running", "", null,
                null, 3L, payload, null, null, null, "lease", LocalDateTime.now());
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        when(store.get("original")).thenReturn(job);
        var asr = new OutlineVideoEvidenceRespVO.Segment(6, 7, "六百三");
        var media = new OutlineVideoEvidenceRespVO("第57集.mp4", "/source.mp4", "/audio.wav", "/asr.json",
                10, 2, true, "zh", "六百三", List.of(asr),
                List.of(new OutlineVideoEvidenceRespVO.Chunk(1, 0, 10, List.of(), List.of(asr))), List.of());
        when(files.json("original/evidence-57.json")).thenReturn(mapper.valueToTree(media));
        when(files.json("original/subtitles-57-v3.json")).thenReturn(null);
        Path video = Path.of("/saved/video-57.mp4");
        when(files.path("video-57.mp4")).thenReturn(video);
        var ocr = new OutlineSubtitleClient.Transcript("spatial-consensus-v3", 0.5,
                List.of(new OutlineSubtitleClient.SubtitleLine(6.5, 7, "六万三", 0.95, 2, 6.75,
                        List.of(0.1, 0.7, 0.9, 0.9))));
        when(subtitles.read(video, 10)).thenReturn(ocr);
        var supplemental = List.of(new OutlineVideoEvidenceRespVO.Frame(6.5, "/sub-frame.jpg", "image/png", frameData(57, 1), 100));
        when(subtitleFrames.prepare(video, media, ocr.segments(), 7, 11)).thenReturn(supplemental);
        doAnswer(invocation -> { invocation.getArgument(1, Runnable.class).run(); return null; })
                .when(store).saveMediaCheckpoint(eq(job), any());
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(invocation -> {
            String key = invocation.getArgument(1), prompt = invocation.getArgument(2);
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            if (key.startsWith("evidence-57-1000-")) {
                assertThat(prompt).contains("subtitle-gap", "六万三", "representativeTimestampSeconds", "bounds", "confidence", "sampleCount");
                assertThat(invocation.getArgument(3, List.class)).hasSize(1);
                ObjectNode facts = mapper.createObjectNode().put("kind", "evidence").put("episode", 57).put("chunkIndex", 1000);
                facts.putArray("facts").addObject().put("timestampSeconds", 6.5).put("type", "dialogue").put("description", "补帧字幕确认六万三");
                facts.putArray("identities"); facts.putArray("notes");
                return validator.apply(facts);
            }
            if (key.startsWith("evidence-57-1-")) {
                assertThat(prompt).contains("六百三", "六万三", "\"subtitles\"", "representativeTimestampSeconds", "bounds");
                ObjectNode facts = mapper.createObjectNode().put("kind", "evidence").put("episode", 57).put("chunkIndex", 1);
                facts.putArray("facts").addObject().put("timestampSeconds", 6.5).put("type", "dialogue").put("description", "字幕显示六万三");
                facts.putArray("identities"); facts.putArray("notes");
                return validator.apply(facts);
            }
            if (key.startsWith("original-57-v0-")) {
                assertThat(prompt).contains("六百三", "六万三", "\"subtitleRecognitionVersion\":\"spatial-consensus-v3\"",
                        "\"subtitleSampleIntervalSeconds\":0.5", "representativeTimestampSeconds", "补帧字幕确认六万三");
                return validator.apply(result("original", 57, "甲"));
            }
            ObjectNode consolidation = mapper.createObjectNode().put("kind", "consolidation").put("title", "测试剧名");
            consolidation.putArray("events"); consolidation.putArray("characters"); consolidation.putArray("notes");
            return validator.apply(consolidation);
        });
        doAnswer(invocation -> {
            ObjectNode reviewed = invocation.getArgument(2, JsonNode.class).deepCopy();
            reviewed.putArray("qualityWarnings").add("第57集 content：金额仍有矛盾，需要核对字幕");
            reviewed.putArray("qualityIssues").addObject().put("episode", 57).put("field", "content")
                    .put("code", "contradiction").put("draftQuote", reviewed.path("episodes").get(0).path("content").asText())
                    .put("detail", "金额仍有矛盾").put("evidence", "字幕显示六万三");
            return OutlineWorkflowReviewFixtures.reviewed(reviewed);
        }).when(quality).reviewDetailed(eq(job), anyString(), any(), any());

        JsonNode extracted = extractLegacyAlgorithm(job);

        verifyNoInteractions(evidence);
        verify(subtitles).read(video, 10);
        verify(files).writeJson("original/subtitles-57-v3.json", ocr);
        verify(files).writeJson("original/subtitle-frames-57-v3-" + OutlineSubtitleFrameProcessor.RULES_VERSION + ".json", supplemental);
        assertThat(OutlineWorkflowWorker.lengthWarnings(extracted, 10)).isEmpty();
        assertThat(extracted.path("qualityWarnings")).hasSize(1);
        assertThat(extracted.at("/qualityWarnings/0").asText()).contains("金额仍有矛盾");
        assertThat(extracted.at("/qualityIssues/0/code").asText()).isEqualTo("contradiction");
        assertThat(extracted.path("rulesVersion").asText()).isEqualTo(OutlineWorkflowCheckpoints.ORIGINAL_RULES_VERSION);
    }

    @Test
    void ambiguousMappingStopsBeforeAnyRewriteOrExportAndRetainsReviewData() throws Exception {
        OutlineJob job = replacement(null);
        JsonNode mapping = mapping("ambiguous");
        when(models.run(eq(job), startsWith("replacement-mapping-"), anyString(), anyList(), any())).thenAnswer(invocation -> {
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            return validator.apply(mapping);
        });

        worker.execute(job);

        ArgumentCaptor<JsonNode> saved = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).finish(eq(job), eq("needs_review"), anyString(), isNull(), saved.capture(), isNull());
        assertThat(saved.getValue().path("rows").get(0).path("confidence").asText()).isEqualTo("ambiguous");
        verify(models, never()).run(eq(job), startsWith("replacement-generate-"), anyString(), anyList(), any());
        verify(models, never()).run(eq(job), startsWith("replacement-consolidate-"), anyString(), anyList(), any(), any());
        verify(workbooks, never()).export(any(), any());
        verifyNoInteractions(storage, evidence);
    }

    @Test
    void identifiedRepartitionConflictRetainsOriginalEpisodeMappingButStopsBeforeRewrite() throws Exception {
        OutlineJob job = replacement(null, "原第1至2集", "合并为新第1集卡点");
        ObjectNode mapping = (ObjectNode) mapping("ambiguous");
        ObjectNode row = (ObjectNode) mapping.path("rows").get(0);
        row.putArray("episodes").add(1).add(2);
        row.put("reason", "原第1至2集对应范围明确，但替换要求合并为新第1集，当前执行器不支持重划");
        when(models.run(eq(job), startsWith("replacement-mapping-"), anyString(), anyList(), any())).thenAnswer(invocation -> {
            String prompt = invocation.getArgument(2);
            assertThat(prompt).contains("不支持合并、拆分、压缩或重新编号剧集", "相关 rows 的 ambiguous", "第一集卡点");
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            return validator.apply(mapping);
        });

        worker.execute(job);

        ArgumentCaptor<JsonNode> saved = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).finish(eq(job), eq("needs_review"), anyString(), isNull(), saved.capture(), isNull());
        assertThat(saved.getValue().path("rows").get(0).path("episodes").toString()).isEqualTo("[1,2]");
        verify(models, never()).run(eq(job), startsWith("replacement-generate-"), anyString(), anyList(), any());
        verify(workbooks, never()).export(any(), any());
        verifyNoInteractions(storage, evidence);
    }

    @Test
    void clearMappingRewritesOnlySelectedEpisodesAndConsolidationCannotChangeTheirBody() throws Exception {
        JsonNode mapping = mapping("clear");
        OutlineJob job = replacement(mapping);
        OutlineJob source = store.get(job.sourceJobId());
        JsonNode originalBefore = source.result().deepCopy();
        JsonNode rewritten = result("replacement", 1, "新");
        when(models.run(eq(job), startsWith("replacement-generate-"), anyString(), anyList(), any())).thenAnswer(invocation -> {
            assertThat(invocation.getArgument(2, String.class)).doesNotContain("用户已逐行确认类型和适用集号");
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            return validator.apply(rewritten);
        });
        ObjectNode consolidation = mapper.createObjectNode().put("kind", "consolidation").put("title", "错误标题");
        consolidation.putArray("episodes").addObject().put("episode", 999).put("content", "不能覆盖正文");
        consolidation.putArray("events"); consolidation.putArray("characters"); consolidation.putArray("notes");
        when(models.run(eq(job), startsWith("replacement-consolidate-"), anyString(), anyList(), any())).thenAnswer(invocation -> {
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            return validator.apply(consolidation);
        });
        when(models.run(eq(job), startsWith("replacement-review-"), anyString(), anyList(), any())).thenAnswer(invocation -> {
            assertThat(invocation.getArgument(2, String.class)).doesNotContain("用户已逐行确认类型和适用集号");
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            return validator.apply(OutlineReplacementReviewFixtures.fromPrompt(invocation.getArgument(2)));
        });
        when(models.run(eq(job), startsWith("replacement-final-review-"), anyString(), anyList(), any())).thenAnswer(invocation -> {
            assertThat(invocation.getArgument(2, String.class)).doesNotContain("用户已逐行确认类型和适用集号");
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            return validator.apply(OutlineReplacementReviewFixtures.fromPrompt(invocation.getArgument(2)));
        });
        when(files.read("template.xlsx")).thenReturn(new byte[]{2});
        when(workbooks.export(any(), any())).thenReturn(new byte[]{3});
        when(storage.storeBytes(any(), anyString(), eq("xlsx"))).thenReturn("/generated/replacement.xlsx");

        worker.execute(job);

        verify(models, never()).run(eq(job), startsWith("replacement-mapping-"), anyString(), anyList(), any());
        verify(models).run(eq(job), startsWith("replacement-generate-"), anyString(), anyList(), any());
        verify(models).run(eq(job), startsWith("replacement-review-"), anyString(), anyList(), any(), any());
        verify(models).run(eq(job), startsWith("replacement-final-review-"), anyString(), anyList(), any(), any());
        verify(store).saveMapping(job, mapping);
        ArgumentCaptor<JsonNode> saved = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).finish(eq(job), eq("completed"), isNull(), saved.capture(), eq(mapping), eq("/generated/replacement.xlsx"));
        assertThat(saved.getValue().path("episodes")).isEqualTo(rewritten.path("episodes"));
        assertThat(saved.getValue().path("title").asText()).isEqualTo("测试剧名");
        assertThat(OutlineReplacementQuality.passed(saved.getValue(), true)).isTrue();
        assertThat(source.result()).isEqualTo(originalBefore);
        verifyNoInteractions(evidence);
    }

    @Test
    void independentReviewMappingConflictStopsBeforeRepairConsolidationAndExport() throws Exception {
        JsonNode mapping = mapping("clear");
        OutlineJob job = replacement(mapping);
        JsonNode rewritten = result("replacement", 1, "新");
        when(models.run(eq(job), startsWith("replacement-generate-"), anyString(), anyList(), any())).thenAnswer(invocation -> {
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            return validator.apply(rewritten);
        });
        when(models.run(eq(job), startsWith("replacement-review-"), anyString(), anyList(), any())).thenAnswer(invocation -> {
            String prompt = invocation.getArgument(2);
            JsonNode context = OutlineReplacementReviewFixtures.promptValue(prompt, "context", "currentDraft");
            JsonNode draft = OutlineReplacementReviewFixtures.promptValue(prompt, "currentDraft", "previousReview");
            ObjectNode review = OutlineReplacementReviewFixtures.fromPrompt(prompt);
            OutlineReplacementReviewFixtures.problem(review, draft, context, "/mapping", "mapping_conflict");
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            return validator.apply(review);
        });

        worker.execute(job);

        ArgumentCaptor<JsonNode> saved = ArgumentCaptor.forClass(JsonNode.class);
        // 项目模型的审校冲突必须失败并保留诊断；只有尚未生成正文的集数核对才进入 needs_review。
        verify(store).finish(eq(job), eq("failed"), contains("测试定位问题"), saved.capture(), eq(mapping), isNull());
        assertThat(saved.getValue().path("replacementReviewReceipt").path("passed").asBoolean()).isFalse();
        assertThat(saved.getValue().path("qualityIssues").get(0).path("code").asText()).isEqualTo("mapping_conflict");
        verify(models, never()).run(eq(job), startsWith("replacement-repair-"), anyString(), anyList(), any(), any());
        verify(models, never()).run(eq(job), startsWith("replacement-consolidate-"), anyString(), anyList(), any(), any());
        verify(workbooks, never()).export(any(), any());
        verifyNoInteractions(storage, evidence);
    }

    private OutlineJob replacement(JsonNode mapping) throws IOException {
        return replacement(mapping, "第1集", "新设定");
    }

    private OutlineJob replacement(JsonNode mapping, String scope, String rule) throws IOException {
        var catalog = mock(AiModelService.class);
        var configs = mock(ApiConfigService.class);
        var model = new AiModel();
        model.setId(3L);
        model.setStatus(1);
        model.setModelType(1);
        model.setCode("project-chat");
        model.setApiConfigId(17L);
        when(catalog.getById(3L)).thenReturn(model);
        when(configs.getById(17L)).thenReturn(ApiConfig.builder().id(17L).status(1).build());
        var project = new OutlineProjectReplacement(catalog, configs, store, files, new OutlineWorkbookProcessor(), documents);
        ReflectionTestUtils.setField(project, "manualEngine", "project-model");
        var workflow = new OutlineReplacementWorkflow(store, files, documents, models, workbooks,
                new OutlineReplacementQuality(models, documents, store));
        ReflectionTestUtils.setField(workflow, "projectReplacement", project);
        ReflectionTestUtils.setField(worker, "replacementWorkflow", workflow);

        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        ObjectNode sourceResult = result("original", 1, "原");
        sourceResult.withArray("episodes").add(result("original", 2, "旧").path("episodes").get(0));
        OutlineJob source = new OutlineJob("source", 11, 7, "original", "completed", "", null,
                null, 3L, mapper.createObjectNode(), sourceResult, null, "/original.xlsx", null, LocalDateTime.now());
        when(store.get("source")).thenReturn(source);
        when(store.current(11L)).thenReturn(Map.of("original_job_id", source.id()));

        byte[] bytes;
        try (var workbook = new XSSFWorkbook(); var output = new ByteArrayOutputStream()) {
            var row = workbook.createSheet("替换表").createRow(2);
            row.createCell(0).setCellValue(scope);
            row.createCell(1).setCellValue(rule);
            workbook.write(output);
            bytes = output.toByteArray();
        }
        when(files.read("replacement/rules.xlsx")).thenReturn(bytes);
        ObjectNode payload = mapper.createObjectNode().put("title", "测试剧名").put("tolerancePercent", 0)
                .put("template", "template.xlsx").put("replacementPath", "replacement/rules.xlsx")
                .put("executionEngine", OutlineProjectReplacement.MANUAL_ENGINE)
                .put("executionModel", model.getCode()).put("executionApiId", model.getApiConfigId())
                .put("sourceSha256", OutlineCodexHashes.json(sourceResult)).put("replacementSha256", OutlineCodexHashes.bytes(bytes));
        OutlineJob job = new OutlineJob("replacement", 11, 7, "replacement", "running", "", null,
                "source", 3L, payload, null, mapping, null, "lease", LocalDateTime.now());
        when(store.get(job.id())).thenReturn(job);
        return job;
    }

    private JsonNode mapping(String confidence) {
        ObjectNode result = mapper.createObjectNode().put("kind", "mapping");
        ObjectNode row = result.putArray("rows").addObject().put("sheetName", "替换表").put("rowNumber", 3)
                .put("type", "rule").put("reason", "第1集事件明确对应").put("confidence", confidence);
        row.putArray("episodes").add(1); result.putArray("notes");
        return result;
    }

    private ObjectNode result(String kind, int episode, String letter) {
        ObjectNode result = mapper.createObjectNode().put("kind", kind).put("title", "测试剧名");
        result.putArray("episodes").addObject().put("episode", episode).put("summary", letter.repeat(50))
                .put("synopsis", letter.repeat(200)).put("content", letter.repeat(500));
        result.putArray("events"); result.putArray("characters"); result.putArray("notes");
        return result;
    }
}
