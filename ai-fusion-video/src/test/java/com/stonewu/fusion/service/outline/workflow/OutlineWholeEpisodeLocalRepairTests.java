package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

@Disabled("Public release excludes private regression fixtures")
class OutlineWholeEpisodeLocalRepairTests {
    private static final JsonNodeFactory J = JsonNodeFactory.instance;

    @Test void selectsOnlyGroundedSmallTextCorrectionsWithValidLengths() {
        assertTrue(OutlineWholeEpisodeLocalRepair.eligible(draft(), review(), 10));
        ObjectNode draft = draft(); ((ObjectNode) draft.path("episodes").get(0)).put("synopsis", "短");
        assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft, review(), 10));
        draft = draft(); draft.withArray("notes").add("尚未核实的问题");
        assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft, review(), 10));
    }

    @Test void excludesIdentityCoreTableOmissionsAndUncertainEvidence() {
        for (String code : new String[]{"identity", "missing_development", "fragmented_narrative", "length", "readability"}) {
            ObjectNode review = review(); ((ObjectNode) review.path("issues").get(0)).put("code", code);
            assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft(), review, 10));
        }
        ObjectNode review = review(); ((ObjectNode) review.path("issues").get(0)).put("field", "events[0].description");
        assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft(), review, 10));
        review = review(); review.put("needsAudio", true);
        assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft(), review, 10));
        review = review(); review.withArray("identityChecks").addObject().put("status", "uncertain");
        assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft(), review, 10));
        review = review(); review.withArray("previousIssueChecks").addObject().put("status", "unresolved");
        assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft(), review, 10));
    }

    @Test void permitsHistoricalUnresolvedChecksWhenCurrentIssuesAreStyleOnly() {
        ObjectNode review = review();
        ((ObjectNode) review.path("issues").get(0)).put("code", "repetition");
        review.withArray("previousIssueChecks").addObject().put("status", "unresolved");
        assertTrue(OutlineWholeEpisodeLocalRepair.eligible(draft(), review, 10));
    }

    @Test void lowSlackRepetitionUsesFieldRewriteWithoutLosingTheBoundedStyleBudget() {
        ObjectNode draft = draft(), review = review();
        ((ObjectNode) draft.path("episodes").get(0)).put("content", "待核实情节" + "文".repeat(445));
        ((ObjectNode) review.path("issues").get(0)).put("code", "repetition");
        assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft, review, 10));
        assertTrue(OutlineWholeEpisodeLocalRepair.styleOnly(draft, review, 10));
        assertTrue(OutlineWholeEpisodeLocalRepair.repetitionRemovalNeedsFieldRewrite(draft, review, 10));
        ((ObjectNode) draft.path("episodes").get(0)).put("content", "待核实情节" + "文".repeat(450));
        assertTrue(OutlineWholeEpisodeLocalRepair.eligible(draft, review, 10));
    }

    @Test void overlappingQuotesDoNotDoubleCountRemovalAndFactsStillCannotUseStyleBudget() {
        ObjectNode draft = draft(), review = review();
        ((ObjectNode) draft.path("episodes").get(0)).put("content", "甲乙丙丁戊" + "文".repeat(451));
        ((ObjectNode) review.path("issues").get(0)).put("code", "repetition").put("draftQuote", "甲乙丙丁");
        review.withArray("issues").addObject().put("field", "episodes[0].content").put("code", "repetition").put("draftQuote", "丙丁戊");
        assertTrue(OutlineWholeEpisodeLocalRepair.eligible(draft, review, 10));
        ((ObjectNode) review.path("issues").get(1)).put("code", "fact");
        assertFalse(OutlineWholeEpisodeLocalRepair.styleOnly(draft, review, 10));
    }

    @Test void realEpisodeFiveCannotForceDeletionIntoAnImpossibleLocalLengthContract() throws Exception {
        JsonNode fixture = realLengthConflict(), draft = fixture.path("draft"), review = fixture.path("review");
        assertEquals(469, OutlineWholeEpisodeContract.lengths(draft, 10).path("content").path("count").asInt());
        assertTrue(OutlineWholeEpisodeLocalRepair.styleOnly(draft, review, 10));
        assertFalse(OutlineWholeEpisodeLocalRepair.eligible(draft, review, 10));
        JsonNode scoped = OutlineWholeEpisodeLocalRepair.review(review);
        BusinessException failure = assertThrows(BusinessException.class, () -> OutlineWholeEpisodeLocalRepair.checkpoint(
                fixture.path("deletionResponse"), 5, draft, scoped, 10));
        assertTrue(failure.getMessage().contains("实际429字"));
        String prompt = OutlineWholeEpisodePrompts.identityRepair(draft.path("title").asText(), 5, 10,
                J.objectNode(), J.objectNode(), draft, review, J.arrayNode());
        assertTrue(prompt.contains("允许重组这个受影响字段"));
        assertTrue(prompt.contains("不推测心理、动机、停顿、僵持或后续结果"));
    }

    @Test void realInflatedRepetitionCannotPassByMeetingTheWordCountOrReuseAnOldCheckpoint() throws Exception {
        JsonNode fixture = realLengthConflict(), draft = fixture.path("draft");
        JsonNode scoped = OutlineWholeEpisodeLocalRepair.review(fixture.path("review"));
        BusinessException failure = assertThrows(BusinessException.class, () -> OutlineWholeEpisodeLocalRepair.checkpoint(
                fixture.path("inflatedResponse"), 5, draft, scoped, 10));
        assertTrue(failure.getMessage().contains("局部去重不能增加"));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeLocalRepair.replay(
                fixture.path("inflatedCheckpoint"), 5, draft, scoped, 10));
        assertFalse(OutlineWholeEpisodeContract.warnings(fixture.path("afterReview"),
                fixture.path("inflatedCheckpoint").path("draft"), 5, 10).isEmpty());
    }

    @Test void appliesAuthorizedFragmentAndPreservesAllOtherBytes() {
        ObjectNode before = draft(); JsonNode sourceReview = review();
        JsonNode normalized = OutlineWholeEpisodeLocalRepair.review(sourceReview);
        assertEquals("episodes[0].content", sourceReview.path("issues").get(0).path("field").asText());
        JsonNode saved = OutlineWholeEpisodeLocalRepair.checkpoint(edit(), 1, before, normalized, 10);
        ObjectNode expected = before.deepCopy();
        ((ObjectNode) expected.path("episodes").get(0)).put("content", "已证实情节" + "文".repeat(495));
        assertEquals(expected, saved.path("draft"));
        assertEquals(before.path("events"), saved.path("draft").path("events"));
        assertEquals(saved, OutlineWholeEpisodeLocalRepair.replay(saved, 1, before, normalized, 10));
        assertFalse(saved.path("draft").has("passed"));
    }

    @Test void rejectsUnrelatedEditsAndWholeDraftResponses() {
        JsonNode review = OutlineWholeEpisodeLocalRepair.review(review()); ObjectNode raw = edit();
        ((ObjectNode) raw.path("fields").path("content").get(0).path("edits").get(0)).put("old", "文文");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeLocalRepair.checkpoint(raw, 1, draft(), review, 10));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeLocalRepair.checkpoint(draft(), 1, draft(), review, 10));
    }

    @Test void rejectsLengthRegressionAndTamperedCheckpoint() {
        JsonNode review = OutlineWholeEpisodeLocalRepair.review(review()); ObjectNode raw = edit();
        ((ObjectNode) raw.path("fields").path("content").get(0).path("edits").get(0)).put("text", "长".repeat(60));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeLocalRepair.checkpoint(raw, 1, draft(), review, 10));
        JsonNode saved = OutlineWholeEpisodeLocalRepair.checkpoint(edit(), 1, draft(), review, 10);
        ((ObjectNode) saved.path("draft").path("episodes").get(0)).put("synopsis", "被擅改");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeLocalRepair.replay(saved, 1, draft(), review, 10));
    }

    @Test void preservesUnresolvedNotesAndPermitsLeavingFalsePositiveUntouched() {
        ObjectNode response = edit(); response.withArray("notes").add("原片仍有疑点");
        JsonNode review = OutlineWholeEpisodeLocalRepair.review(review());
        assertEquals("原片仍有疑点", OutlineWholeEpisodeLocalRepair.checkpoint(response, 1, draft(), review, 10)
                .path("draft").path("notes").get(0).asText());
        response = edit(); ((ObjectNode) response.path("fields").path("content").get(0)).putArray("edits");
        assertEquals(draft(), OutlineWholeEpisodeLocalRepair.checkpoint(response, 1, draft(), review, 10).path("draft"));
    }

    private static ObjectNode draft() {
        ObjectNode raw = J.objectNode().put("kind", "original").put("title", "合成");
        raw.putArray("episodes").addObject().put("episode", 1).put("summary", "简".repeat(50))
                .put("synopsis", "梗".repeat(200)).put("content", "待核实情节" + "文".repeat(495));
        raw.putArray("events"); raw.putArray("characters"); raw.putArray("notes"); return raw;
    }

    private static ObjectNode review() {
        ObjectNode raw = J.objectNode().put("kind", "raw_quality_review").put("episode", 1).put("passed", false).put("needsAudio", false);
        raw.putArray("issues").addObject().put("field", "episodes[0].content").put("code", "fact").put("draftQuote", "待核实情节");
        for (String field : new String[]{"lookbacks", "readabilityIssues", "identityChecks", "dialogueAttributionChecks", "noteChecks", "previousIssueChecks"}) raw.putArray(field);
        return raw;
    }

    private static ObjectNode edit() {
        ObjectNode raw = J.objectNode().put("kind", "quality_repair").put("episode", 1);
        raw.putObject("fields").putArray("content").addObject().putArray("edits").addObject()
                .put("op", "replace").put("issue", 0).put("old", "待核实情节").put("text", "已证实情节");
        raw.putArray("notes"); return raw;
    }

    private static JsonNode realLengthConflict() throws Exception {
        try (var input = OutlineWholeEpisodeLocalRepairTests.class.getResourceAsStream("/outline-local-repair/real-ep5-length-conflict.json")) {
            assertNotNull(input);
            return new ObjectMapper().readTree(input);
        }
    }
}
