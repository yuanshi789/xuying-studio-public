package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

/** 独审发现取舍删掉重要发展时，应进入事实修订，不能当作格式错误重试或直接通过。 */
class OutlineWholeEpisodeAttributionOmissionReviewTests {
    private static final JsonNodeFactory J = JsonNodeFactory.instance;

    @Test void omittedDevelopmentWithNoDraftQuoteSurvivesReviewCheckpointAndRepairObligations() {
        ObjectNode raw = review(), draft = draft();
        JsonNode saved = validate(raw, false);
        assertFalse(saved.path("passed").asBoolean());
        assertEquals("missing_development", saved.path("issues").get(0).path("code").asText());
        assertEquals("", saved.path("issues").get(0).path("draftQuote").asText());
        assertEquals(saved, validate(saved, true));
        assertFalse(OutlineWholeEpisodeContract.warnings(saved, draft, 1, 10).isEmpty());
        assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft, saved, 10));
        JsonNode obligation = OutlineWholeEpisodeContract.obligations(saved, J.arrayNode(), draft).get(0);
        assertEquals("issues", obligation.path("type").asText());
        assertEquals(saved.path("issues").get(0), obligation.path("detail"));
    }

    @Test void omissionDoesNotPermitFalsePassOrUnboundNonfactualIssues() {
        ObjectNode falsePass = review(); falsePass.put("passed", true);
        reject(falsePass);
        ObjectNode falseSupported = review(); check(falseSupported).put("status", "supported").put("issueIndex", -1);
        reject(falseSupported);
        for (int index : List.of(-1, 1)) {
            ObjectNode outside = review(); check(outside).put("issueIndex", index); reject(outside);
        }
        for (String code : List.of("length", "repetition", "audit_language")) {
            ObjectNode unrelated = review(); issue(unrelated).put("code", code).put("draftQuote", "文"); reject(unrelated);
        }
    }

    @Test void omissionStillNeedsAnExistingCurrentFieldAndActualSourceEvidence() {
        ObjectNode missingField = review(); issue(missingField).put("field", "episodes[1].content"); reject(missingField);
        ObjectNode borrowedQuote = review(); issue(borrowedQuote).put("draftQuote", "旧稿才有的文字"); reject(borrowedQuote);
        ObjectNode invalidTime = review(); issue(invalidTime).put("sourceEndSeconds", 101); reject(invalidTime);
        for (String field : List.of("evidence", "instruction")) {
            ObjectNode blank = review(); issue(blank).put(field, ""); reject(blank);
        }
    }

    private static ObjectNode draft() {
        ObjectNode draft = J.objectNode().put("kind", "original").put("title", "合成取舍遗漏回归");
        draft.putArray("episodes").addObject().put("episode", 1).put("summary", "简".repeat(50))
                .put("synopsis", "梗".repeat(200)).put("content", "文".repeat(500));
        for (String field : List.of("events", "characters", "notes")) draft.putArray(field);
        return draft;
    }

    private static ObjectNode review() {
        ObjectNode result = J.objectNode().put("kind", "raw_quality_review").put("episode", 1)
                .put("passed", false).put("needsAudio", false);
        for (String field : List.of("lookbacks", "readabilityIssues", "noteChecks", "previousIssueChecks",
                "dialogueAttributionChecks", "identityChecks", "nameInventory")) result.putArray(field);
        result.putArray("issues").addObject().put("field", "episodes[0].content").put("code", "missing_development")
                .put("draftQuote", "").put("sourceStartSeconds", 10).put("sourceEndSeconds", 12)
                .put("evidence", "原先当作日常提醒省略的言语包含撤回许可的决定，当前正文没有这一重要变化。")
                .put("instruction", "依原片恢复撤回许可及其影响，不猜造尚未核定的发话者。");
        for (String field : List.of("summary", "synopsis", "content")) {
            boolean missing = field.equals("content");
            result.withArray("narrativeChecks").addObject().put("field", field)
                    .put("status", missing ? "needs_revision" : "supported").put("mainDevelopment", "合成原片的重要决定及后续行动")
                    .put("draftQuote", draft().path("episodes").get(0).path(field).asText().substring(0, 1))
                    .put("sourceStartSeconds", 10).put("sourceEndSeconds", 12)
                    .put("evidence", missing ? "正文漏掉撤回许可，已有行动不能代替这项发展。" : "此档保留必要主线。")
                    .put("issueIndex", missing ? 0 : -1);
        }
        for (JsonNode unit : OutlineWholeEpisodeAttributionScopeTests.scopedUnderstanding().path("units")) {
            int id = unit.path("id").asInt();
            ObjectNode check = result.withArray("understandingChecks").addObject().put("unitId", id)
                    .put("status", id == 2 ? "needs_revision" : "supported").put("issueIndex", id == 2 ? 0 : -1)
                    .put("evidence", id == 2 ? "取舍删掉重要决定，需要恢复原片已给出的发展。" : "该单元当前稿与合成原材料相符。");
            if (id == 2) check.putObject("scopeCheck").put("omissionIsNonessential", false)
                    .put("retainedFactsSupported", true).put("evidence", "保留行动有依据，但省略的许可变化不可丢失。");
        }
        return result;
    }

    private static JsonNode validate(JsonNode review, boolean checkpoint) {
        ObjectNode identities = J.objectNode(); identities.putArray("decisions");
        return OutlineWholeEpisodeUnderstanding.review(review, 1, draft(), 10, 100, 100,
                J.arrayNode(), identities, OutlineWholeEpisodeAttributionScopeTests.scopedUnderstanding(), checkpoint);
    }

    private static ObjectNode check(ObjectNode review) { return (ObjectNode) review.path("understandingChecks").get(1); }
    private static ObjectNode issue(ObjectNode review) { return (ObjectNode) review.path("issues").get(0); }
    private static void reject(ObjectNode review) { assertThrows(BusinessException.class, () -> validate(review, false)); }
}
