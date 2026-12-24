package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

class OutlineWholeEpisodeNarrativeReviewTests {
    private static final JsonNodeFactory J = JsonNodeFactory.instance;

    @Test void verifiesResponseAndStoredCheckpointWithoutChangingDraft() {
        ObjectNode draft = draft(), original = draft.deepCopy(), raw = review();
        JsonNode saved = validate(raw, draft, false);
        assertEquals(saved, validate(saved, draft, true));
        assertEquals(3, saved.path("narrativeChecks").size());
        assertEquals(original, draft);
        assertTrue(raw.has("nameInventory"));
        assertFalse(saved.has("nameInventory"));
    }

    @Test void oldFactOnlyPassCannotBypassNarrativeChecks() {
        ObjectNode raw = review(); raw.remove("narrativeChecks");
        assertThrows(BusinessException.class, () -> validate(raw, draft(), false));
    }

    @Test void rejectsMissingDuplicateAndWrongFields() {
        ObjectNode raw = review(); raw.withArray("narrativeChecks").remove(2);
        assertThrows(BusinessException.class, () -> validate(raw, draft(), false));
        ObjectNode duplicate = review(); check(duplicate).put("field", "content");
        assertThrows(BusinessException.class, () -> validate(duplicate, draft(), false));
        ObjectNode wrong = review(); check(wrong).put("field", "episodes[0].summary");
        assertThrows(BusinessException.class, () -> validate(wrong, draft(), false));
    }

    @Test void rejectsBorrowedQuoteUnsupportedTimeAndEmptyEvidence() {
        for (String field : List.of("draftQuote", "evidence", "mainDevelopment")) {
            ObjectNode raw = review(); check(raw).put(field, field.equals("draftQuote") ? "梗" : "");
            assertThrows(BusinessException.class, () -> validate(raw, draft(), false));
        }
        ObjectNode raw = review(); check(raw).put("sourceEndSeconds", 101);
        assertThrows(BusinessException.class, () -> validate(raw, draft(), false));
    }

    @Test void failedNarrativeMustPointToAnIssueInTheSameField() {
        ObjectNode raw = review(); issue(raw, "episodes[0].summary");
        check(raw).put("status", "needs_revision").put("issueIndex", 0);
        assertFalse(validate(raw, draft(), false).path("passed").asBoolean());
        check(raw).put("issueIndex", 1);
        assertThrows(BusinessException.class, () -> validate(raw, draft(), false));
        check(raw).put("issueIndex", 0);
        ((ObjectNode) raw.path("issues").get(0)).put("field", "episodes[0].content").put("draftQuote", "文");
        assertThrows(BusinessException.class, () -> validate(raw, draft(), false));
    }

    @Test void rejectsFalsePassAndTamperedCheckpoint() {
        ObjectNode raw = review(); check(raw).put("status", "needs_revision").put("issueIndex", 0);
        assertThrows(BusinessException.class, () -> validate(raw, draft(), false));
        ObjectNode saved = (ObjectNode) validate(review(), draft(), false);
        check(saved).put("draftQuote", "旧稿文字");
        assertThrows(BusinessException.class, () -> validate(saved, draft(), true));
    }

    @Test void narrativeStructureNeedsFullRepairRatherThanLocalEdits() {
        ObjectNode raw = review(); issue(raw, "episodes[0].summary");
        assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft(), raw, 10));
        ((ObjectNode) raw.path("issues").get(0)).put("code", "repetition");
        // The issue quotes the complete 50-character summary: it cannot be deleted locally.
        assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft(), raw, 10));
        assertTrue(OutlineWholeEpisodeLocalRepair.styleOnly(draft(), raw, 10));
    }

    @Test void runtimePromptActuallyIncludesBundledExampleAndStandard() {
        String prompt = OutlineWholeEpisodePrompts.original("合成", 1, 10, J.objectNode(), J.objectNode());
        assertTrue(prompt.contains(OutlineWritingStyle.example()));
        assertTrue(prompt.contains(OutlineNarrativeStandard.instructions()));
        assertFalse(OutlineNarrativeStandard.instructions().contains("汐汐"));
        assertFalse(OutlineNarrativeStandard.instructions().contains("周青"));
        assertTrue(prompt.indexOf("rawMaterial") < prompt.indexOf("输出结构"));
    }

    @Test void finalStylePassCannotSpendExtraBudgetOnFactsOrIdentityOrLength() {
        ObjectNode raw = review(); issue(raw, "episodes[0].summary");
        ObjectNode problem = (ObjectNode) raw.path("issues").get(0);
        for (String code : List.of("audit_language", "repetition")) {
            problem.put("code", code);
            assertTrue(OutlineWholeEpisodeLocalRepair.styleOnly(draft(), raw, 10));
        }
        for (String code : List.of("fact", "identity", "length", "fragmented_narrative")) {
            problem.put("code", code);
            assertFalse(OutlineWholeEpisodeLocalRepair.styleOnly(draft(), raw, 10));
        }
        problem.put("code", "repetition");
        ObjectNode shortDraft = draft();
        ((ObjectNode) shortDraft.path("episodes").get(0)).put("content", "文".repeat(449));
        assertFalse(OutlineWholeEpisodeLocalRepair.styleOnly(shortDraft, raw, 10));
        raw.put("needsAudio", true);
        assertFalse(OutlineWholeEpisodeLocalRepair.styleOnly(draft(), raw, 10));
    }

    @Test void missingNotesFeedbackIdentifiesTheFieldAndItsRequiredEmptyValue() {
        ObjectNode draft = draft(); draft.remove("notes");
        BusinessException failure = assertThrows(BusinessException.class,
                () -> OutlineWholeEpisodeContract.draft(draft, 1, new OutlineWorkflowDocuments()));
        assertTrue(failure.getMessage().contains("缺少字段：[notes]"));
        assertTrue(failure.getMessage().contains("空数组[]"));
        assertTrue(failure.getMessage().contains("多余字段：[]"));
    }

    @Test void editorialLabelsCannotPassWhenTheModelMissesThemAndReplayIsStable() {
        ObjectNode draft = draft();
        ((ObjectNode) draft.path("episodes").path(0)).put("content", "文".repeat(480) + "，本集停在两人争论之际。");
        draft.withArray("events").addObject().put("result", "人物的选择留下悬念。");
        JsonNode saved = validate(review(), draft, false);
        assertFalse(saved.path("passed").asBoolean());
        assertEquals(2, saved.path("issues").size());
        assertEquals("needs_revision", saved.path("narrativeChecks").path(2).path("status").asText());
        assertEquals(saved, validate(saved, draft, true));
    }

    @Test void retainsRealUnfinishedPlansAndNaturalSceneDetails() {
        ObjectNode draft = draft();
        ((ObjectNode) draft.path("episodes").path(0)).put("content", "文".repeat(450) + "家人希望换一条船，但还没攒够钱。男人站在门口，阻止客人离开。");
        assertTrue(validate(review(), draft, false).path("passed").asBoolean());
    }

    private static JsonNode validate(JsonNode review, JsonNode draft, boolean checkpoint) {
        ObjectNode identities = J.objectNode(); identities.putArray("decisions");
        return OutlineWholeEpisodeNarrativeReview.review(review, 1, draft, 10, 100, 100, J.arrayNode(), identities, checkpoint);
    }
    private static ObjectNode check(ObjectNode review) { return (ObjectNode) review.path("narrativeChecks").get(0); }
    private static void issue(ObjectNode review, String field) {
        review.put("passed", false);
        review.withArray("issues").addObject().put("field", field).put("code", "fragmented_narrative")
                .put("draftQuote", "简".repeat(50)).put("sourceStartSeconds", 10).put("sourceEndSeconds", 20)
                .put("evidence", "原片的主线发展被低价值细节挤掉").put("instruction", "重组本栏主线");
    }
    private static ObjectNode draft() {
        ObjectNode draft = J.objectNode().put("kind", "original").put("title", "合成");
        draft.putArray("episodes").addObject().put("episode", 1).put("summary", "简".repeat(50))
                .put("synopsis", "梗".repeat(200)).put("content", "文".repeat(500));
        for (String field : List.of("events", "characters", "notes")) draft.putArray(field);
        return draft;
    }
    private static ObjectNode review() {
        ObjectNode raw = J.objectNode().put("kind", "raw_quality_review").put("episode", 1).put("passed", true).put("needsAudio", false);
        for (String field : List.of("issues", "lookbacks", "readabilityIssues", "noteChecks", "previousIssueChecks",
                "dialogueAttributionChecks", "identityChecks", "nameInventory")) raw.putArray(field);
        for (String field : List.of("summary", "synopsis", "content")) raw.withArray("narrativeChecks").addObject()
                .put("field", field).put("status", "supported").put("mainDevelopment", "合成材料的主要变化")
                .put("draftQuote", draft().path("episodes").path(0).path(field).asText().substring(0, 1))
                .put("sourceStartSeconds", 10).put("sourceEndSeconds", 20).put("evidence", "合成材料支持此栏的取舍").put("issueIndex", -1);
        return raw;
    }
}
