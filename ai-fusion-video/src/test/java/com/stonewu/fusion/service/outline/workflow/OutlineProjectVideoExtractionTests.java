package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiMultimodalInputVO;
import com.stonewu.fusion.controller.system.SystemConfigController;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.entity.ai.ApiConfig;
import com.stonewu.fusion.service.ai.AiModelMultimodalCapabilities;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.ai.ApiConfigService;
import com.stonewu.fusion.service.ai.model.AiModelMetadataResolver;
import com.stonewu.fusion.service.ai.provider.AiProviderContextFactory;
import com.stonewu.fusion.service.ai.provider.AiProviderRegistry;
import com.stonewu.fusion.service.ai.provider.AnthropicAiProvider;
import com.stonewu.fusion.service.ai.provider.GeminiAiProvider;
import com.stonewu.fusion.service.ai.provider.OpenAiCompatibleAiProvider;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Prepared;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import com.stonewu.fusion.service.system.SystemConfigService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.util.ReflectionTestUtils;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.nio.file.Files;
import java.time.LocalDateTime;
import java.util.Arrays;
import java.util.Base64;
import java.util.stream.IntStream;
import java.util.function.UnaryOperator;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class OutlineProjectVideoExtractionTests {

    @Test
    void modelFilterRequiresEnabledChatModelWithVideoBase64Transport() {
        AiModel valid = model();
        assertThat(OutlineProjectVideoExtraction.supportsModel(valid)).isTrue();

        valid.setStatus(0);
        assertThat(OutlineProjectVideoExtraction.supportsModel(valid)).isFalse();
        valid.setStatus(1);
        valid.setModelType(2);
        assertThat(OutlineProjectVideoExtraction.supportsModel(valid)).isFalse();
        valid.setModelType(1);
        valid.setMultimodalInputTypes(List.of("image"));
        assertThat(OutlineProjectVideoExtraction.supportsModel(valid)).isFalse();
        valid.setMultimodalInputTypes(List.of("video"));
        valid.setMultimodalInputTransports(Map.of("video", List.of("url")));
        assertThat(OutlineProjectVideoExtraction.supportsModel(valid)).isFalse();
    }

    @Test
    void uploadContractAcceptsOnlyCompleteMp4Under10MiB() {
        byte[] content = video();
        byte[] truncated = new byte[] {0, 0, 0, 24, 'f', 't', 'y', 'p', 1, 2, 3};
        assertThatThrownBy(() -> OutlineProjectVideoExtraction.validateUpload(
                new MockMultipartFile("file", "truncated.mp4", "video/mp4", truncated))).hasMessageContaining("完整MP4");
        var file = new MockMultipartFile("file", "episode-1.mp4", "video/mp4", content);
        OutlineProjectVideoExtraction.validateUpload(file);

        var wrongType = new MockMultipartFile("file", "episode-1.mov", "video/quicktime", content);
        assertThatThrownBy(() -> OutlineProjectVideoExtraction.validateUpload(wrongType))
                .isInstanceOf(BusinessException.class).hasMessageContaining("只接受MP4");

        var wrongHeader = new MockMultipartFile("file", "episode-1.mp4", "video/mp4",
                "not-an-mp4".getBytes(StandardCharsets.UTF_8));
        assertThatThrownBy(() -> OutlineProjectVideoExtraction.validateUpload(wrongHeader))
                .isInstanceOf(BusinessException.class).hasMessageContaining("完整MP4");

        byte[] tooLarge = new byte[OutlineProjectVideoExtraction.MAX_VIDEO_BYTES + 1];
        tooLarge[4] = 'f'; tooLarge[5] = 't'; tooLarge[6] = 'y'; tooLarge[7] = 'p';
        var oversized = new MockMultipartFile("file", "episode-1.mp4", "video/mp4", tooLarge);
        assertThatThrownBy(() -> OutlineProjectVideoExtraction.validateUpload(oversized))
                .isInstanceOf(BusinessException.class).hasMessageContaining("10MiB");
    }

    @Test
    void frameModeAccepts100MiBButDirectVideoKeepsIts10MiBLimit() {
        int maximum = 100 * 1024 * 1024;
        byte[] bytes = videoOfSize(maximum);
        var file = new MockMultipartFile("file", "1.MP4", "video/mp4", bytes);
        assertThat(OutlineProjectVideoExtraction.validateUpload(file, true)).isEqualTo(OutlineCodexHashes.bytes(bytes));
        assertThatThrownBy(() -> OutlineProjectVideoExtraction.validateUpload(file, false)).hasMessageContaining("10MiB");
        var oversized = new MockMultipartFile("file", "1.mp4", "video/mp4", video()) {
            @Override public long getSize() { return maximum + 1L; }
        };
        assertThatThrownBy(() -> OutlineProjectVideoExtraction.validateUpload(oversized, true))
                .isInstanceOf(BusinessException.class).hasMessageContaining("100MiB");
    }

    @ParameterizedTest
    @ValueSource(strings = {"audioOnly", "shortTrack", "extendedOverflow", "emptyData", "trailingGarbage", "wrongLength"})
    void malformedMp4IsRejectedInBothModes(String defect) {
        byte[] bytes = video();
        switch (defect) {
            case "audioOnly" -> ByteBuffer.wrap(bytes).putInt(56, 0x736f756e);
            case "shortTrack" -> ByteBuffer.wrap(bytes).putInt(24, 7);
            case "extendedOverflow" -> ByteBuffer.wrap(bytes).putInt(16, 1).putLong(24, Long.MAX_VALUE);
            case "emptyData" -> bytes = ByteBuffer.wrap(Arrays.copyOf(bytes, 68)).putInt(60, 8).array();
            case "trailingGarbage" -> bytes = Arrays.copyOf(bytes, 70);
            case "wrongLength" -> { }
            default -> throw new AssertionError(defect);
        }
        var file = new MockMultipartFile("file", "1.mp4", "video/mp4", bytes) {
            @Override public long getSize() { return super.getSize() + (defect.equals("wrongLength") ? 1 : 0); }
        };
        for (boolean frames : List.of(false, true)) {
            assertThatThrownBy(() -> OutlineProjectVideoExtraction.validateUpload(file, frames))
                    .isInstanceOf(BusinessException.class).hasMessageContaining("完整MP4");
        }
    }

    private final ObjectMapper mapper = new ObjectMapper();
    private final AiModelService catalog = mock(AiModelService.class);
    private final ApiConfigService api = mock(ApiConfigService.class);
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineWorkflowModelRunner models = mock(OutlineWorkflowModelRunner.class);
    private final OutlineWorkflowDocuments documents = new OutlineWorkflowDocuments();
    private final OutlineWorkbookProcessor workbooks = new OutlineWorkbookProcessor();
    private final MediaStorageService storage = mock(MediaStorageService.class);
    private final ProjectService projects = mock(ProjectService.class);
    private final OutlineWorkflowQuality quality = new OutlineWorkflowQuality(models, documents, store, null);
    @TempDir Path root;
    private OutlineProjectVideoModels videoModels;
    private OutlineProjectVideoExtraction extraction;
    private OutlineWorkflowFiles files;

    private byte[] video() {
        return videoOfSize(69);
    }

    static byte[] videoOfSize(int size) {
        return ByteBuffer.allocate(size).putInt(16).putInt(0x66747970).putInt(0x69736f6d).putInt(0)
                .putInt(44).putInt(0x6d6f6f76).putInt(36).putInt(0x7472616b)
                .putInt(28).putInt(0x6d646961).putInt(20).putInt(0x68646c72).putLong(0).putInt(0x76696465)
                .putInt(size - 60).putInt(0x6d646174).put((byte) 1).array();
    }

    private OutlineJob fixture() throws Exception {
        files = new OutlineWorkflowFiles(mapper, root.toString());
        videoModels = new OutlineProjectVideoModels(catalog, api,
                new AiProviderContextFactory(api, new AiModelMetadataResolver(api)),
                new AiProviderRegistry(List.of(new OpenAiCompatibleAiProvider(), new GeminiAiProvider(), new AnthropicAiProvider())));
        extraction = new OutlineProjectVideoExtraction(models, store, files, documents, quality, mapper, videoModels);
        ReflectionTestUtils.setField(extraction, "configuredMode", "project-video");
        AiModel selected = model();
        selected.setId(3L);
        selected.setApiConfigId(4L);
        when(catalog.getById(3L)).thenReturn(selected);
        when(api.getById(4L)).thenReturn(ApiConfig.builder().id(4L).status(1).textProtocol("openai_compatible").build());
        ObjectNode payload = mapper.createObjectNode().put("title", "灯塔").put("template", files.template("job"));
        extraction.configure(payload, selected);
        payload.putArray("expectedEpisodes").add(1);
        Files.write(root.resolve("job/source.mp4"), video());
        payload.putObject("videos").putObject("1").put("path", "job/source.mp4").put("size", video().length)
                .put("sha256", OutlineCodexHashes.bytes(video()));
        return new OutlineJob("job", 11L, 7L, "original", "running", "", null, null, 3L,
                payload, null, null, null, "lease", LocalDateTime.now());
    }

    @Test
    void rejectsDisabledChangedOrResponsesApiBeforeVideoSubmission() throws Exception {
        OutlineJob job = fixture();
        when(api.getById(4L)).thenReturn(ApiConfig.builder().id(4L).status(0).build());
        assertThatThrownBy(() -> extraction.extract(job)).hasMessageContaining("已停用");
        when(api.getById(4L)).thenReturn(ApiConfig.builder().id(4L).textProtocol("openai_responses").build());
        assertThatThrownBy(() -> extraction.extract(job)).hasMessageContaining("Responses");
        catalog.getById(3L).setApiConfigId(5L);
        when(api.getById(5L)).thenReturn(ApiConfig.builder().id(5L).textProtocol("gemini").build());
        assertThatThrownBy(() -> extraction.extract(job)).hasMessageContaining("已变化");
        verifyNoInteractions(models);
    }

    @Test
    void adminAssignmentAndModelListFollowTheActualProviderRoute() throws Exception {
        OutlineJob job = fixture();
        AiModel selected = catalog.getById(3L);
        ApiConfig provider = api.getById(4L);
        when(catalog.getListByType(1)).thenReturn(List.of(selected));
        when(api.getEnabledList()).thenReturn(List.of(provider));
        var settings = mock(SystemConfigService.class);
        var controller = new SystemConfigController(settings, catalog, api, videoModels);
        ReflectionTestUtils.setField(controller, "extractionEngine", "project-video");
        var assignment = Map.of("outline_extract_model_id", "3");

        for (String options : List.of("{\"useResponsesApi\":true}", "{\"api_mode\":\"responses\"}",
                "{\"openaiApiMode\":\"response\"}", "{\"useResponses\":\"enabled\"}")) {
            selected.setConfig(options);
            assertThat(extraction.availableModelIds()).isEmpty();
            assertThatThrownBy(() -> controller.save(assignment)).hasMessageContaining("Responses");
            assertThatThrownBy(() -> extraction.extract(job)).hasMessageContaining("Responses");
        }
        selected.setModelProtocol("anthropic");
        assertThat(extraction.availableModelIds()).isEmpty();
        assertThatThrownBy(() -> extraction.extract(job)).hasMessageContaining("不能发送视频");
        verifyNoInteractions(settings, models);

        selected.setModelProtocol("gemini");
        assertThat(extraction.availableModelIds()).containsExactly(3L);
        selected.setModelProtocol("openai");
        selected.setConfig("{\"useResponsesApi\":false,\"apiMode\":\"responses\"}");
        assertThat(extraction.availableModelIds()).containsExactly(3L);
        controller.save(assignment);
        verify(settings).saveValues(assignment);
    }

    @Test
    void frameEligibilityRequiresEnabledImageBase64AndBindsTheOriginalInputMode() throws Exception {
        OutlineJob direct = fixture();
        AiModel selected = catalog.getById(3L);
        when(catalog.getListByType(1)).thenReturn(List.of(selected));
        var provider = ApiConfig.builder().id(4L).status(1).textProtocol("openai_compatible").build();
        when(api.getEnabledList()).thenReturn(List.of(provider));
        when(api.getById(4L)).thenReturn(provider);
        selected.setConfig("{\"useResponsesApi\":true}");
        selected.setMultimodalInputTypes(List.of("image", "video"));
        selected.setMultimodalInputTransports(Map.of("image", List.of("base64"), "video", List.of("base64")));
        assertThat(extraction.availableFrameIds()).containsExactly(3L);
        assertThat(extraction.availableModelIds()).isEmpty();
        assertThatThrownBy(() -> extraction.requireModel(direct)).hasMessageContaining("输入能力已变更");
        extraction.configure((ObjectNode) direct.payload(), extraction.model(3L));
        assertThat(OutlineProjectVideoExtraction.frame(direct)).isTrue();
        extraction.requireModel(direct);

        selected.setMultimodalInputTypes(List.of("image"));
        selected.setMultimodalInputTransports(Map.of("image", List.of("url")));
        assertThat(extraction.availableFrameIds()).isEmpty();
        assertThatThrownBy(() -> extraction.requireModel(direct)).isInstanceOf(BusinessException.class);
        selected.setMultimodalInputTransports(Map.of("image", List.of("base64")));
        selected.setStatus(0);
        assertThat(extraction.availableFrameIds()).isEmpty();
        selected.setStatus(1);
        selected.setModelType(2);
        assertThat(extraction.availableFrameIds()).isEmpty();
        selected.setModelType(1);
        provider.setStatus(0);
        assertThat(extraction.availableFrameIds()).isEmpty();
        assertThatThrownBy(() -> extraction.requireModel(direct)).hasMessageContaining("已停用");
        verifyNoInteractions(models);
    }

    static List<AiMultimodalInputVO> images(int count) {
        return IntStream.rangeClosed(1, count).mapToObj(index -> {
            var input = new AiMultimodalInputVO();
            input.setId("frame-" + index);
            input.setName("frame-" + index + ".jpg");
            input.setInputType("image");
            input.setTransport("base64");
            input.setMimeType("image/jpeg");
            input.setData("/9j/2Q==");
            return input;
        }).toList();
    }

    @Test
    void onlyWholeEpisodeRequestsAccept32ImagesAndStillValidateEachInput() {
        AiModel selected = model();
        selected.setMultimodalInputTypes(List.of("image"));
        selected.setMultimodalInputTransports(Map.of("image", List.of("base64")));
        var inputs = images(32);
        AiModelMultimodalCapabilities.validateOutlineWholeEpisodeInputs(selected, inputs);
        assertThatThrownBy(() -> AiModelMultimodalCapabilities.validateInputs(selected, inputs)).hasMessageContaining("8 个");
        assertThatThrownBy(() -> AiModelMultimodalCapabilities.validateOutlineWholeEpisodeInputs(selected, images(33)))
                .hasMessageContaining("32 个");
        inputs.getLast().setData("not!base64");
        assertThatThrownBy(() -> AiModelMultimodalCapabilities.validateOutlineWholeEpisodeInputs(selected, inputs))
                .hasMessageContaining("有效的 Base64");
        inputs.getLast().setTransport("url");
        assertThatThrownBy(() -> AiModelMultimodalCapabilities.validateOutlineWholeEpisodeInputs(selected, inputs))
                .hasMessageContaining("只接受Base64图片");
    }

    @Test
    void neverReinterpretsOldOrForeignEngineJobsAsCurrentVideoTasks() throws Exception {
        OutlineJob job = fixture();
        ReflectionTestUtils.setField(extraction, "configuredMode", "native");
        assertThatThrownBy(() -> extraction.extract(job)).hasMessageContaining("当前环境不支持");
        ReflectionTestUtils.setField(extraction, "configuredMode", "project-video");
        ObjectNode payload = (ObjectNode) job.payload();
        payload.put("projectVideoVersion", "obsolete");
        assertThatThrownBy(() -> extraction.extract(job)).hasMessageContaining("当前环境不支持");
        payload.put("projectVideoVersion", OutlineProjectVideoExtraction.VERSION).put("executionEngine", "codex-v1");
        assertThatThrownBy(() -> extraction.extract(job)).hasMessageContaining("当前环境不支持");
        verifyNoInteractions(models);
    }

    @Test
    void rejectsChangedBytesAndSymlinksBeforeModelAndReleasesBinding() throws Exception {
        OutlineJob job = fixture();
        when(models.configurationFingerprint(job)).thenReturn("config");
        Path path = root.resolve("job/source.mp4");
        byte[] changed = video(); changed[changed.length - 1]++;
        Files.write(path, changed);
        assertThatThrownBy(() -> extraction.extract(job)).hasMessageContaining("指纹不一致");
        Files.delete(path);
        Files.createSymbolicLink(path, Files.write(root.resolve("other.mp4"), video()));
        assertThatThrownBy(() -> extraction.extract(job)).isInstanceOf(BusinessException.class);
        verify(models, times(2)).releaseConfiguration(job, "config");
        verify(models, never()).run(any(), anyString(), anyString(), anyList(), any(), any());
    }

    private void configureFrames(OutlineJob job, OutlineWholeEpisodeMedia media, OutlineWholeEpisodeAudio audio) {
        AiModel selected = catalog.getById(3L);
        selected.setMultimodalInputTypes(List.of("image"));
        selected.setMultimodalInputTransports(Map.of("image", List.of("base64")));
        extraction.configure((ObjectNode) job.payload(), selected);
        ReflectionTestUtils.setField(extraction, "frames", new OutlineProjectFrameInputs(media, audio, store, files, mapper));
    }

    @Test
    void changedVideoAfterFrameCaptureCannotReachTheWriter() throws Exception {
        OutlineJob job = fixture();
        var media = mock(OutlineWholeEpisodeMedia.class);
        var audio = mock(OutlineWholeEpisodeAudio.class);
        configureFrames(job, media, audio);
        when(models.configurationFingerprint(job)).thenReturn("config");
        var frames = new Prepared("images", mapper.createObjectNode(), images(1), OutlineCodexHashes.bytes(video()), false);
        when(media.prepare(job, 1)).thenReturn(frames);
        when(audio.supplement(job, 1, frames)).thenAnswer(call -> {
            byte[] changed = video();
            changed[changed.length - 1]++;
            Files.write(files.path("job/source.mp4"), changed);
            return frames;
        });
        assertThatThrownBy(() -> extraction.extract(job)).isInstanceOf(BusinessException.class).hasMessageContaining("不一致");
        verify(models, never()).run(any(), anyString(), anyString(), anyList(), any(), any());
        verify(models).releaseConfiguration(job, "config");
        verifyNoInteractions(storage);
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void uploadedEvidenceReachesWriterAndBothReviewsBeforeWorkbookExport(boolean frameMode) throws Exception {
        OutlineJob job = fixture();
        var attachments = images(32);
        if (frameMode) {
            var media = mock(OutlineWholeEpisodeMedia.class);
            var audio = mock(OutlineWholeEpisodeAudio.class);
            configureFrames(job, media, audio);
            ObjectNode context = mapper.createObjectNode().put("episode", 1).put("durationSeconds", 32)
                    .put("hasAudio", true).put("sourcePath", "internal-only.mp4");
            context.putArray("coverageNotes");
            context.putArray("segments").addObject().put("text", "灯塔对白");
            var images = context.putArray("images");
            for (int i = 0; i < attachments.size(); i++) {
                images.addObject().put("kind", "whole-frame").put("columns", 1).put("path", "internal-only.jpg")
                        .putArray("frames").addObject().put("timestampSeconds", i);
            }
            var prepared = new Prepared("images", context, attachments, OutlineCodexHashes.bytes(video()), false);
            when(media.prepare(job, 1)).thenReturn(prepared);
            when(audio.supplement(job, 1, prepared)).thenReturn(prepared);
        }
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        when(models.configurationFingerprint(job)).thenReturn("config");
        when(models.run(eq(job), anyString(), anyString(), anyList(), any(), any())).thenAnswer(call -> {
            List<AiMultimodalInputVO> inputs = call.getArgument(3);
            if (frameMode) {
                assertThat(inputs).containsExactlyElementsOf(attachments);
                String prompt = call.getArgument(2, String.class);
                assertThat(prompt).doesNotContain("internal-only");
                if (call.getArgument(1, String.class).startsWith("narrative-quality-")) {
                    assertThat(prompt).contains("独立叙事表达审核").doesNotContain("灯塔对白");
                } else {
                    assertThat(prompt).contains("灯塔对白");
                }
            } else {
                assertThat(inputs).hasSize(1);
                var input = inputs.getFirst();
                assertThat(input.getTransport()).isEqualTo("base64");
                assertThat(input.getInputType()).isEqualTo("video");
                assertThat(input.getMimeType()).isEqualTo("video/mp4");
                assertThat(Base64.getDecoder().decode(input.getData())).isEqualTo(video());
            }
            UnaryOperator<JsonNode> validate = call.getArgument(4);
            if (call.getArgument(1, String.class).startsWith("project-video-extract-")) {
                ObjectNode draft = mapper.createObjectNode().put("kind", "original").put("title", "灯塔");
                draft.putArray("episodes").addObject().put("episode", 1).put("summary", "光".repeat(50))
                        .put("synopsis", "雨".repeat(200)).put("content", "夜".repeat(500));
                draft.putArray("events"); draft.putArray("characters"); draft.putArray("notes");
                return validate.apply(draft);
            }
            return validate.apply(mapper.readTree("{\"kind\":\"quality_review\",\"episode\":1,\"issues\":[]}"));
        });
        when(models.run(eq(job), startsWith("core-quality-"), anyString(), eq(List.of()), any())).thenAnswer(call -> {
            UnaryOperator<JsonNode> validate = call.getArgument(4);
            return validate.apply(mapper.readTree("{\"kind\":\"core_quality_review\",\"issues\":[]}"));
        });
        when(storage.storeBytes(any(), anyString(), eq("xlsx"))).thenReturn("/outline.xlsx");
        var worker = new OutlineWorkflowWorker(store, files, documents, models, null, null, null, workbooks,
                storage, projects, mapper, null, null, quality, null, null, null, null);
        ReflectionTestUtils.setField(worker, "projectVideoExtraction", extraction);
        try { worker.execute(job); } finally { worker.close(); }
        verify(models).bindConfiguration(job, "config");
        verify(models).requireConfiguration(job, "config");
        verify(models).releaseConfiguration(job, "config");
        verify(models, times(3)).run(eq(job), anyString(), anyString(), anyList(), any(), any());
        verify(models).run(eq(job), startsWith("quality-1-"), anyString(), anyList(), any(), any());
        verify(models).run(eq(job), startsWith("narrative-quality-1-"), anyString(), anyList(), any(), any());
        verify(models).run(eq(job), startsWith("core-quality-"), anyString(), eq(List.of()), any());
        ArgumentCaptor<byte[]> saved = ArgumentCaptor.forClass(byte[].class);
        verify(storage).storeBytes(saved.capture(), anyString(), eq("xlsx"));
        JsonNode result = documents.importOriginal(workbooks.parse(saved.getValue()));
        assertThat(result.at("/episodes/0/content").asText()).isEqualTo("夜".repeat(500));
        verify(store).finish(eq(job), eq("completed"), isNull(), any(), isNull(), eq("/outline.xlsx"));
    }

    private AiModel model() {
        AiModel model = new AiModel();
        model.setCode("local-video-model");
        model.setModelType(1);
        model.setStatus(1);
        model.setMultimodalInputTypes(List.of("video"));
        model.setMultimodalInputTransports(Map.of("video", List.of("base64")));
        return model;
    }
}
