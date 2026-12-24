package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Frame;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Segment;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Chunk;
import java.util.stream.IntStream;

import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineVideoEvidenceProcessor;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient;
import com.stonewu.fusion.service.outline.OutlineSubtitleFrameProcessor;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.LocalDateTime;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.AdditionalAnswers.returnsArgAt;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;

class OutlineWorkflowWorkerTests {
    private final ObjectMapper mapper = new ObjectMapper();

    @Test
    void incompleteSceneCoverageCannotBeHiddenByPassingContentReviewOrMutateSavedDraft() {
        ObjectNode completed = OutlineEpisodeResultsTests.draft(2, "已通过", false);
        ObjectNode before = completed.deepCopy();
        ObjectNode material = mapper.createObjectNode();
        material.putArray("coverageWarnings").add("130个未覆盖镜头，已补120个，剩余10个未核实")
                .add("130个未覆盖镜头，已补120个，剩余10个未核实");
        JsonNode working = OutlineWorkflowWorker.withIdentityEvidence(completed, material, 2);
        assertThat(OutlineWorkflowWorker.qualityWarnings(working)).containsExactly(
                "第2集画面覆盖：130个未覆盖镜头，已补120个，剩余10个未核实");
        assertThat(completed).isEqualTo(before);
        material.put("coverageWarnings", "不能静默忽略");
        assertThatThrownBy(() -> OutlineWorkflowWorker.withIdentityEvidence(completed, material, 2))
                .hasMessageContaining("必须是列表");
    }

    @Test
    void coreIdentityEvidenceUsesOnlyValidatedCrossChunkIdentitiesAndNeverChangesCompletedDraftOrPreviousContext() {
        ObjectNode completed = OutlineEpisodeResultsTests.draft(18, "已通过", false);
        ObjectNode material = mapper.createObjectNode().put("durationSeconds", 10);
        ObjectNode crossChunk = material.putArray("evidence").addObject().put("kind", "evidence")
                .put("episode", 18).put("chunkIndex", 0);
        crossChunk.putArray("facts");
        crossChunk.putArray("notes").add("旧分块未对应姓名，不能当反证");
        crossChunk.putArray("frames").addObject().put("base64", "原图数据不能进入汇总");
        crossChunk.putArray("identities").addObject().put("label", "周女士／接电话女子").put("name", "")
                .put("relationship", "周明凯的姐姐").put("basis", "2—4秒被称周女士，6秒接电话，8秒她承认电话确认")
                .put("resourceUrl", "/internal/frame.jpg");
        ObjectNode unrelated = crossChunk.deepCopy().put("chunkIndex", 1);
        ((ObjectNode) unrelated.path("identities").get(0)).put("name", "分块内暂未确认的名字");
        material.withArray("evidence").add(unrelated);
        JsonNode beforeDraft = completed.deepCopy(), beforeMaterial = material.deepCopy();
        String keyBefore = OutlineWorkflowCheckpoints.key("original-18-v0", material);
        JsonNode previousContext = OutlineWorkflowContinuity.context(List.of(completed), 57);

        JsonNode working = OutlineWorkflowWorker.withIdentityEvidence(completed, material, 18);

        assertThat(working.path("identityEvidence")).hasSize(1);
        assertThat(working.path("identityEvidence").get(0).path("sourceEpisode").asInt()).isEqualTo(18);
        assertThat(working.path("identityEvidence").get(0).path("chunkIndex").asInt()).isZero();
        assertThat(working.path("identityEvidence").toString()).contains("周女士", "8秒她承认电话确认")
                .doesNotContain("旧分块", "分块内暂未确认", "resourceUrl", "base64", "原图数据");
        assertThat(completed).isEqualTo(beforeDraft);
        assertThat(material).isEqualTo(beforeMaterial);
        assertThat(OutlineWorkflowCheckpoints.key("original-18-v0", material)).isEqualTo(keyBefore);
        assertThat(OutlineWorkflowContinuity.context(List.of(working), 57)).isEqualTo(previousContext);
        assertThat(working.path("episodes")).isEqualTo(completed.path("episodes"));
        crossChunk.put("episode", 57);
        assertThatThrownBy(() -> OutlineWorkflowWorker.withIdentityEvidence(completed, material, 18))
                .hasMessageContaining("当前集");
    }

    @Test
    void supplementalEvidenceBindsEverySubtitleFrameWithNeighboringSpeechAndBoundedAttachments() {
        var frames = IntStream.range(0, 18)
                .mapToObj(i -> new Frame(
                        0.5 + i * 2, "/frame" + i, "image/jpeg", "pixels", 6)).toList();
        var before = new Segment(0, 0.3, "为何要付款");
        var after = new Segment(35, 36, "不付");
        var evidence = new OutlineVideoEvidenceRespVO(
                "episode.mp4", "/source", null, null, 36, 2, true, "zh", "", List.of(before, after), List.of(), List.of());

        var chunks = OutlineWorkflowWorker.subtitleChunks(evidence, frames);

        assertThat(chunks).extracting(Chunk::index)
                .containsExactly(1000, 1001, 1002);
        assertThat(chunks.stream().flatMap(c -> c.frames().stream()).toList()).containsExactlyElementsOf(frames);
        assertThat(chunks).allSatisfy(c -> assertThat(c.frames()).hasSizeLessThanOrEqualTo(8));
        assertThat(chunks.getFirst().startSeconds()).isZero();
        assertThat(chunks.getFirst().segments()).contains(before);
        assertThat(chunks.getLast().endSeconds()).isEqualTo(36);
        assertThat(chunks.getLast().segments()).contains(after);
    }

    @Test
    void rechecksSubmittingUsersProjectAccessBeforeReadingFilesOrCallingModels() {
        OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
        OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
        OutlineWorkflowDocuments documents = mock(OutlineWorkflowDocuments.class);
        OutlineWorkflowModelRunner models = mock(OutlineWorkflowModelRunner.class);
        OutlineVideoEvidenceProcessor evidence = mock(OutlineVideoEvidenceProcessor.class);
        OutlineWorkbookProcessor workbooks = mock(OutlineWorkbookProcessor.class);
        MediaStorageService storage = mock(MediaStorageService.class);
        ProjectService projects = mock(ProjectService.class);
        OutlineWorkflowWorker worker = new OutlineWorkflowWorker(store, files, documents, models, mock(OutlineEvidenceParallelism.class), mock(OutlineWorkflowLengthRepair.class),
                evidence, workbooks, storage, projects, mapper, mock(OutlineWorkflowCancellation.class),
                new OutlineEpisodePipeline(mock(OutlineWorkflowCancellation.class)), mock(OutlineWorkflowQuality.class), mock(OutlineSubtitleClient.class), mock(OutlineSubtitleFrameProcessor.class), mock(OutlineActionGapReview.class, returnsArgAt(2)), new OutlineEpisodeConcurrency(1));
        OutlineJob job = new OutlineJob("job", 11, 7, "original", "running", "", null,
                null, 3L, mapper.createObjectNode(), null, null, null, "lease-token", LocalDateTime.now());
        try {
            assertThatThrownBy(() -> worker.execute(job)).isInstanceOf(BusinessException.class).hasMessageContaining("已无权访问项目");
            verify(projects).canAccessProject(11L, 7L);
            verifyNoInteractions(files, documents, models, evidence, workbooks, storage);
        } finally {
            worker.close();
        }
    }

    @Test
    void evidenceAcceptsInclusiveChunkBoundsWithoutChangingFacts() {
        ObjectNode value = evidence();
        ArrayNode facts = (ArrayNode) value.get("facts");
        facts.addObject().put("timestampSeconds", 20).put("type", "action").put("description", "块末尾看到两人离开");
        String before = value.toString();
        JsonNode checked = OutlineWorkflowWorker.validateEvidence(value, 2, 3, 10, 20);
        assertThat(checked).isEqualTo(value);
        assertThat(value.toString()).isEqualTo(before);
    }

    @ParameterizedTest
    @ValueSource(doubles = {9.999, 20.001, -1, 1000000})
    void evidenceRejectsFactsOutsideCurrentChunk(double timestamp) {
        ObjectNode value = evidence();
        ((ObjectNode) value.path("facts").get(0)).put("timestampSeconds", timestamp);
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(value, 2, 3, 10, 20))
                .isInstanceOf(BusinessException.class).hasMessageContaining("时间戳");
    }

    @Test
    void evidenceRejectsMissingAndNonfiniteTimesAndBlankDescriptions() {
        for (double timestamp : List.of(Double.NaN, Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY)) {
            ObjectNode value = evidence();
            ((ObjectNode) value.path("facts").get(0)).put("timestampSeconds", timestamp);
            assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(value, 2, 3, 10, 20)).hasMessageContaining("时间戳");
        }
        ObjectNode missing = evidence();
        ((ObjectNode) missing.path("facts").get(0)).remove("timestampSeconds");
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(missing, 2, 3, 10, 20)).hasMessageContaining("时间戳");
        ObjectNode blank = evidence();
        ((ObjectNode) blank.path("facts").get(0)).put("description", " \n ");
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(blank, 2, 3, 10, 20)).hasMessageContaining("内容");
    }

    @Test
    void evidenceMustMatchCurrentEpisodeAndChunk() {
        ObjectNode wrongEpisode = evidence().put("episode", 1);
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(wrongEpisode, 2, 3, 10, 20)).hasMessageContaining("当前集");
        ObjectNode wrongChunk = evidence().put("chunkIndex", 4);
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(wrongChunk, 2, 3, 10, 20)).hasMessageContaining("时间块");
        ObjectNode wrongKind = evidence().put("kind", "original");
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(wrongKind, 2, 3, 10, 20)).isInstanceOf(BusinessException.class);
    }

    @Test
    void evidenceDoesNotCoerceStringsOrFractionalEpisodeAndChunkIdentifiers() {
        for (String field : List.of("episode", "chunkIndex")) {
            int expected = field.equals("episode") ? 2 : 3;
            ObjectNode decimal = evidence().put(field, expected + 0.5);
            assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(decimal, 2, 3, 10, 20)).isInstanceOf(BusinessException.class);
            ObjectNode string = evidence().put(field, String.valueOf(expected));
            assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(string, 2, 3, 10, 20)).isInstanceOf(BusinessException.class);
            ObjectNode overflow = evidence().put(field, 4_294_967_296L + expected);
            assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(overflow, 2, 3, 10, 20)).isInstanceOf(BusinessException.class);
        }
    }

    @Test
    void evidenceRequiresNumberTimestampsTextDescriptionsAndTextNotes() {
        ObjectNode timestamp = evidence();
        ((ObjectNode) timestamp.path("facts").get(0)).put("timestampSeconds", "10");
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(timestamp, 2, 3, 10, 20)).isInstanceOf(BusinessException.class);
        ObjectNode description = evidence();
        ((ObjectNode) description.path("facts").get(0)).put("description", 123);
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(description, 2, 3, 10, 20)).isInstanceOf(BusinessException.class);
        ObjectNode notes = evidence();
        notes.putArray("notes").add(123);
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(notes, 2, 3, 10, 20)).isInstanceOf(BusinessException.class);
    }

    @Test
    void evidenceRequiresArrayContainersAndCanPreserveLackOfReliableFacts() {
        ObjectNode wrongFacts = evidence();
        wrongFacts.putObject("facts");
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(wrongFacts, 2, 3, 10, 20)).isInstanceOf(BusinessException.class);
        ObjectNode wrongNotes = evidence();
        wrongNotes.put("notes", "说明");
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(wrongNotes, 2, 3, 10, 20)).isInstanceOf(BusinessException.class);
        ObjectNode empty = evidence();
        empty.putArray("facts");
        empty.putArray("notes").add("该时间块画面模糊，不能可靠确定动作");
        assertThat(OutlineWorkflowWorker.validateEvidence(empty, 2, 3, 10, 20).path("facts")).isEmpty();
    }

    @Test
    void evidenceRequiresExplicitRecapClassificationAndSourcedCharacterIdentity() {
        ObjectNode value = evidence();
        ((ObjectNode) value.path("facts").get(0)).put("type", "recap");
        value.withArray("identities").addObject().put("label", "律师朋友").put("name", "小雅")
                .put("relationship", "女主的朋友").put("basis", "本块对白称呼小雅并讨论代理官司");
        assertThat(OutlineWorkflowWorker.validateEvidence(value, 2, 3, 10, 20)).isEqualTo(value);

        ObjectNode unclassified = value.deepCopy();
        ((ObjectNode) unclassified.path("facts").get(0)).remove("type");
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(unclassified, 2, 3, 10, 20)).hasMessageContaining("回顾");
        ObjectNode inventedIdentity = value.deepCopy();
        ((ObjectNode) inventedIdentity.path("identities").get(0)).put("basis", "");
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(inventedIdentity, 2, 3, 10, 20)).hasMessageContaining("身份依据");
        ObjectNode legacy = value.deepCopy();
        legacy.remove("identities");
        assertThatThrownBy(() -> OutlineWorkflowWorker.validateEvidence(legacy, 2, 3, 10, 20)).isInstanceOf(BusinessException.class);
    }

    @Test
    void originalCannotClaimQualitySuccessWithoutTheReviewContract() {
        ObjectNode result = result(50, 200, 500).put("kind", "original");
        assertThatThrownBy(() -> OutlineWorkflowWorker.qualityWarnings(result)).hasMessageContaining("缺少质量检查");
        result.putArray("qualityWarnings").add("第7集重复前集回顾，未交代新增决定");
        assertThat(OutlineWorkflowWorker.qualityWarnings(result)).containsExactly("第7集重复前集回顾，未交代新增决定");
        result.putArray("qualityWarnings").add(7);
        assertThatThrownBy(() -> OutlineWorkflowWorker.qualityWarnings(result)).hasMessageContaining("非空文字");
    }

    @Test
    void codexReplacementUsesItsOwnDeliveryGateWithoutLegacyReceipt() {
        ObjectNode result = result(50, 200, 500).put("kind", "replacement");
        assertThat(OutlineWorkflowWorker.requiresLegacyReplacementGate(true, "replacement", result)).isFalse();
        assertThat(OutlineWorkflowWorker.requiresLegacyReplacementGate(false, "replacement", result)).isTrue();
        assertThat(OutlineWorkflowWorker.requiresLegacyReplacementGate(true, "original", result)).isFalse();
    }

    @Test
    void wordCountsUseUnicodeLettersAndEveryNumberCategoryPerCodePoint() {
        ObjectNode result = result(50, 200, 500);
        // 甲 / A / 𝟘 / Ⅳ / ½ 分别含汉字、字母、补充平面数字、Nl、No；标点与空白不计。
        ((ObjectNode) result.path("episodes").get(0)).put("summary", "甲A𝟘Ⅳ½，！ \n😀".repeat(10));
        assertThat(OutlineWorkflowWorker.lengthWarnings(result, 0)).isEmpty();
    }

    @Test
    void wordLimitsIncludeExactIntegerToleranceBoundaries() {
        assertThat(OutlineWorkflowWorker.lengthWarnings(result(45, 180, 450), 10)).isEmpty();
        assertThat(OutlineWorkflowWorker.lengthWarnings(result(55, 220, 550), 10)).isEmpty();
        // 不使用浮点乘法，防止 200 * 1.13 被 floor 到 225、500 * 0.82 被 ceil 到 411。
        assertThat(OutlineWorkflowWorker.lengthWarnings(result(50, 226, 500), 13)).isEmpty();
        assertThat(OutlineWorkflowWorker.lengthWarnings(result(50, 200, 410), 18)).isEmpty();
    }

    @Test
    void wordWarningsReportActualEpisodeFieldCountAndInclusiveBounds() {
        ObjectNode result = result(44, 179, 551);
        String before = result.toString();
        List<String> warnings = OutlineWorkflowWorker.lengthWarnings(result, 10);
        assertThat(warnings).hasSize(3);
        assertThat(warnings.get(0)).contains("第7集", "summary为44字", "45–55字");
        assertThat(warnings.get(1)).contains("synopsis为179字", "180–220字");
        assertThat(warnings.get(2)).contains("content为551字", "450–550字");
        assertThat(result.toString()).isEqualTo(before);
    }

    private ObjectNode evidence() {
        ObjectNode evidence = mapper.createObjectNode().put("kind", "evidence").put("episode", 2).put("chunkIndex", 3);
        evidence.putArray("facts").addObject().put("timestampSeconds", 10).put("type", "dialogue").put("description", "两人在街边交谈");
        evidence.putArray("identities");
        evidence.putArray("notes").add("说话人身份待确认");
        return evidence;
    }

    private ObjectNode result(int summary, int synopsis, int content) {
        ObjectNode result = mapper.createObjectNode();
        result.putArray("episodes").addObject().put("episode", 7).put("summary", "甲".repeat(summary))
                .put("synopsis", "乙".repeat(synopsis)).put("content", "丙".repeat(content));
        return result;
    }
}
