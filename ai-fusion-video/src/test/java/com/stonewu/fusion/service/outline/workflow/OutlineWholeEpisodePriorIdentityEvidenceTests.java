package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiMultimodalInputVO;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Prepared;
import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import javax.imageio.ImageIO;
import java.awt.image.BufferedImage;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HexFormat;
import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

@Disabled("Public release excludes private regression fixtures")
class OutlineWholeEpisodePriorIdentityEvidenceTests {
    private static final ObjectMapper JSON = new ObjectMapper();
    @TempDir Path temp;

    @Test void actualPriorImagesAreBoundWithoutChangingTheCurrentMediaRegistry() throws Exception {
        ObjectNode continuity = continuity(true), before = continuity.deepCopy();
        Prepared source = material();
        Prepared result = helper().prepare(job(), 4, source, continuity, List.of(current("current", 10)));
        assertEquals(2, result.inputs().size());
        assertArrayEquals(Files.readAllBytes(temp.resolve("job/whole-episode-media/prior.jpg")),
                Base64.getDecoder().decode(result.inputs().get(1).getData()));
        assertEquals("P1", result.context().path("priorIdentityComparison").path("attached").path(0).path("referenceId").asText());
        assertEquals(1, result.context().path("priorIdentityComparison").path("attached").path(0).path("sourceEpisode").asInt());
        assertFalse(source.context().has("priorIdentityComparison"));
        assertEquals(source.context().path("images"), result.context().path("images"));
        assertEquals(source.context().path("attachmentFiles"), result.context().path("attachmentFiles"));
        assertEquals(before, continuity);
        assertEquals(result.context(), helper().prepare(job(), 4, source, continuity, List.of(current("current", 10))).context());
    }

    @Test void priorAttachmentBudgetsIncludeAllActualCurrentAndIdentityImages() throws Exception {
        ObjectNode continuity = continuity(true);
        List<AiMultimodalInputVO> full = new ArrayList<>();
        for (int i = 0; i < 32; i++) full.add(current("current-" + i, 1));
        for (List<AiMultimodalInputVO> inputs : List.of(full, List.of(current("current", 20L * 1024 * 1024)))) {
            Prepared result = helper().prepare(job(), 4, material(), continuity, inputs);
            assertEquals(inputs, result.inputs());
            assertTrue(result.context().path("priorIdentityComparison").path("attached").isEmpty());
            assertEquals("P1", result.context().path("priorIdentityComparison").path("unavailable").path(0).path("referenceId").asText());
            assertTrue(result.context().path("priorIdentityComparison").path("unavailable").path(0).path("reason").asText().contains("总预算"));
        }
    }

    @Test void unavailableAnchorsAreExplicitButCorruptOrCrossJobAnchorsCannotBeUsed() throws Exception {
        Prepared missing = helper().prepare(job(), 4, material(), continuity(false), List.of(current("current", 1)));
        assertTrue(missing.context().path("priorIdentityComparison").path("unavailable").path(0).path("reason").asText().contains("未保存"));
        assertEquals("required", missing.context().path("priorIdentityComparison").path("applicability").asText());
        assertEquals(1, missing.context().path("priorIdentityComparison").path("candidateCount").asInt());
        ObjectNode corrupt = continuity(true);
        ((ObjectNode) corrupt.at("/knownCharacters/0/identityEvidence/nativeAnchor/frame")).put("sourceSha256", "0".repeat(64));
        assertThrows(BusinessException.class, () -> helper().prepare(job(), 4, material(), corrupt, List.of()));
        ObjectNode outside = continuity(true);
        ((ObjectNode) outside.at("/knownCharacters/0/identityEvidence/nativeAnchor/frame")).put("sourceRef", "another/whole-episode-media/prior.jpg");
        assertThrows(BusinessException.class, () -> helper().prepare(job(), 4, material(), outside, List.of()));
        ObjectNode future = continuity(true);
        ((ObjectNode) future.at("/knownCharacters/0/identityEvidence/nativeAnchor")).put("episode", 4);
        assertThrows(BusinessException.class, () -> helper().prepare(job(), 4, material(), future, List.of()));
    }

    @Test void sameOriginalIsSharedWithoutDuplicatingImagesOrLosingNameReferences() throws Exception {
        ObjectNode continuity = continuity(true);
        ObjectNode second = continuity.path("knownCharacters").path(0).deepCopy();
        second.put("name", "林乙"); ((ObjectNode) second.path("identityEvidence")).put("evidenceId", "b".repeat(64));
        continuity.withArray("knownCharacters").add(second);
        Prepared result = helper().prepare(job(), 4, material(), continuity, List.of());
        assertEquals(1, result.inputs().size());
        var attached = result.context().path("priorIdentityComparison").path("attached");
        assertEquals(2, attached.size());
        assertEquals(attached.path(0).path("images"), attached.path(1).path("images"));
        assertEquals("P2", attached.path(1).path("referenceId").asText());
    }

    @Test void discoveryReviewAndRepairAllRequireEvidenceBasedReuseOfNames() throws Exception {
        Prepared result = helper().prepare(job(), 4, material(), continuity(true), List.of());
        ObjectNode draft = JSON.createObjectNode();
        draft.putArray("episodes").addObject().put("episode", 4).put("summary", "简").put("synopsis", "梗").put("content", "内容");
        draft.putArray("characters"); draft.putArray("events"); draft.putArray("notes");
        String understanding = OutlineWholeEpisodeUnderstanding.prompt("合成", 4, result.context(), continuity(true));
        String review = OutlineWholeEpisodePrompts.review(4, 10, result.context(), continuity(true), draft, JSON.createArrayNode());
        String repair = OutlineWholeEpisodePrompts.identityRepair("合成", 4, 10, result.context(), continuity(true),
                draft, JSON.createObjectNode(), JSON.createArrayNode());
        assertTrue(understanding.contains("主动核对knownCharacters"));
        assertTrue(understanding.contains("prior-identity-P1-0"));
        assertTrue(review.contains("不能仅证明本集称谓合理就跳过前情实名"));
        assertTrue(review.contains("unavailable原因"));
        assertTrue(repair.contains("提交对应verified-prior短引用并保留人物编号"));
        assertFalse(understanding.contains("周青"));
        assertFalse(review.contains("汐汐"));
    }

    @Test void realFirstEpisodeWithoutPriorNamesDoesNotRequestNonexistentEarlierEvidence() throws Exception {
        com.fasterxml.jackson.databind.JsonNode fixture;
        try (var source = getClass().getResourceAsStream("/outline-prior-identity-evidence/real-ep1-empty-prior-review.json")) {
            assertNotNull(source); fixture = JSON.readTree(source);
        }
        var continuity = fixture.path("continuity");
        assertTrue(continuity.path("knownCharacters").isEmpty());
        long falseIssues = java.util.stream.StreamSupport.stream(fixture.path("review").path("issues").spliterator(), false)
                .filter(issue -> issue.path("code").asText().equals("identity") && issue.path("evidence").asText().contains("attached为空")).count();
        assertEquals(2, falseIssues);
        Prepared compared = helper().prepare(job(), 1, material(), continuity, List.of());
        var comparison = compared.context().path("priorIdentityComparison");
        assertEquals("not-applicable", comparison.path("applicability").asText());
        assertEquals(0, comparison.path("candidateCount").asInt());
        assertTrue(comparison.path("attached").isEmpty()); assertTrue(comparison.path("unavailable").isEmpty());
        var draft = fixture.path("draft");
        for (String prompt : List.of(
                OutlineWholeEpisodeUnderstanding.prompt("合成", 1, compared.context(), continuity),
                OutlineWholeEpisodePrompts.original("合成", 1, 10, compared.context(), continuity),
                OutlineWholeEpisodePrompts.review(1, 10, compared.context(), continuity, draft, JSON.createArrayNode()),
                OutlineWholeEpisodePrompts.identityRepair("合成", 1, 10, compared.context(), continuity, draft, fixture.path("review"), JSON.createArrayNode()))) {
            assertTrue(prompt.contains("applicability=not-applicable"));
            assertTrue(prompt.contains("不能仅因attached为空"));
            assertTrue(prompt.contains("本集人物、实名原字、称呼目标和动作归属仍须独立核对"));
            assertTrue(prompt.contains("attached为空不等于没有候选"));
        }
        // 原模型误审仍保留供追溯；不静默删除issues或修改模型判断。
        assertFalse(fixture.path("review").path("passed").asBoolean());
    }

    @Test void roleOnlyHistoryDoesNotInventAConfirmedNameCandidate() throws Exception {
        ObjectNode continuity = continuity(false);
        ((ObjectNode) continuity.path("knownCharacters").path(0)).put("name", "父亲");
        ((ObjectNode) continuity.path("knownCharacters").path(0).path("identityEvidence")).put("status", "role-only");
        Prepared compared = helper().prepare(job(), 4, material(), continuity, List.of());
        assertEquals("not-applicable", compared.context().path("priorIdentityComparison").path("applicability").asText());
        assertEquals(0, compared.context().path("priorIdentityComparison").path("candidateCount").asInt());
    }

    private OutlineWholeEpisodePriorIdentityEvidence helper() {
        return new OutlineWholeEpisodePriorIdentityEvidence(new OutlineWorkflowFiles(JSON, temp.toString()));
    }
    private ObjectNode continuity(boolean image) throws Exception {
        ObjectNode continuity = JSON.createObjectNode();
        ObjectNode character = continuity.putArray("knownCharacters").addObject().put("name", "林甲").put("identity", "女孩称作父亲的男子").put("lastSeenEpisode", 1);
        ObjectNode evidence = character.putObject("identityEvidence").put("status", "subtitle-confirmed").put("evidenceId", "a".repeat(64));
        if (image) {
            Path path = temp.resolve("job/whole-episode-media/prior.jpg"); Files.createDirectories(path.getParent());
            ImageIO.write(new BufferedImage(8, 8, BufferedImage.TYPE_INT_RGB), "jpg", path.toFile());
            String sha = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(path)));
            evidence.putObject("nativeAnchor").put("episode", 1).put("videoSha256", "c".repeat(64)).put("sourceType", "subtitle")
                    .putObject("frame").put("timestampSeconds", 3).put("sourceRef", "job/whole-episode-media/prior.jpg")
                    .put("sourceSha256", sha).put("width", 8).put("height", 8).put("nativeResolution", true);
        }
        return continuity;
    }
    private static Prepared material() {
        ObjectNode context = JSON.createObjectNode().put("episode", 4);
        context.putArray("images").addObject().put("inputId", "current"); context.putArray("attachmentFiles");
        return new Prepared("synthetic", context, List.of(), "d".repeat(64), false);
    }
    private static OutlineJob job() {
        return new OutlineJob("job", 1, 1, "original", "running", "", "", null, 1L, JSON.createObjectNode(), null, null, null, "worker", null);
    }
    private static AiMultimodalInputVO current(String id, long bytes) {
        AiMultimodalInputVO input = new AiMultimodalInputVO(); input.setId(id); input.setSize(bytes); return input;
    }
}
