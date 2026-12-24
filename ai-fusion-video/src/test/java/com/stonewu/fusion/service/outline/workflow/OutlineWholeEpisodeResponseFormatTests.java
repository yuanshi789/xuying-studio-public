package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

class OutlineWholeEpisodeResponseFormatTests {
    private static final JsonNodeFactory J = JsonNodeFactory.instance;

    @Test void preservesStructuredNoteIssueAudioFlagAndAllContent() {
        ObjectNode raw = draft();
        raw.withArray("notes").addObject().put("issue", "对白主体待核，不能补造。").put("needsAudio", true);
        raw.withArray("notes").addObject().put("issue", "动作原因未揭晓。").put("needsAudio", false);
        ObjectNode before = raw.deepCopy();
        JsonNode result = OutlineWholeEpisodeResponseFormat.draft(raw);
        assertEquals("需补听：对白主体待核，不能补造。", result.path("notes").get(0).asText());
        assertEquals("无需补听：动作原因未揭晓。", result.path("notes").get(1).asText());
        for (String key : List.of("kind", "title", "episodes", "events", "characters")) assertEquals(raw.path(key), result.path(key));
        assertEquals(before, raw);
        assertEquals(result, OutlineWholeEpisodeResponseFormat.draft(result));
    }

    @Test void rejectsUnknownNoteFieldsAndInvalidFlagsRatherThanDroppingThem() {
        ObjectNode raw = draft(); ObjectNode note = raw.withArray("notes").addObject().put("issue", "疑点").put("needsAudio", true);
        note.put("extra", "不得丢弃"); assertThrows(BusinessException.class, () -> OutlineWholeEpisodeResponseFormat.draft(raw));
        note.remove("extra"); note.put("needsAudio", "true"); assertThrows(BusinessException.class, () -> OutlineWholeEpisodeResponseFormat.draft(raw));
        note.put("needsAudio", true); note.put("issue", ""); assertThrows(BusinessException.class, () -> OutlineWholeEpisodeResponseFormat.draft(raw));
        raw.putArray("notes").add(1); assertThrows(BusinessException.class, () -> OutlineWholeEpisodeResponseFormat.draft(raw));
    }

    @Test void keepsStrictDraftCheckpointAndNormalizesOnlyTheResponseEntrance() {
        ObjectNode value = J.objectNode(); ObjectNode draft = draft(); value.set("draft", draft); value.putArray("identityCandidates");
        draft.withArray("notes").addObject().put("issue", "待听对白").put("needsAudio", true);
        var documents = new OutlineWorkflowDocuments();
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeIdentities.envelope(value, J.objectNode(), null, 1, "合成", documents));
        JsonNode normalized = OutlineWholeEpisodeIdentities.envelopeResponse(value, J.objectNode(), null, 1, "合成", documents);
        assertEquals(normalized, OutlineWholeEpisodeIdentities.envelope(normalized, J.objectNode(), null, 1, "合成", documents));
        assertTrue(value.path("draft").path("notes").get(0).isObject());
    }

    @Test void richReadabilityKeepsEveryEvidenceValueAndNeverGrantsPass() {
        ObjectNode raw = review(); ObjectNode rich = rich(raw); ObjectNode before = raw.deepCopy();
        JsonNode normalized = OutlineWholeEpisodeResponseFormat.review(raw, draft(), 100);
        String note = normalized.path("readabilityIssues").get(0).asText();
        for (String key : List.of("field", "draftQuote", "evidence")) assertTrue(note.contains(rich.path(key).asText()));
        assertTrue(note.contains("10.5") && note.contains("12.5"));
        assertTrue(normalized.path("needsAudio").asBoolean()); assertFalse(normalized.path("passed").asBoolean());
        assertEquals(before, raw);
        assertEquals(normalized, OutlineWholeEpisodeResponseFormat.review(normalized, draft(), 100));
        ((ObjectNode) normalized).put("passed", true);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeContract.review(normalized, 1, draft(), 10, 100, J.arrayNode()));
    }

    @Test void richReadabilityRejectsFabricatedQuoteTimeAndUnrecognizedFields() {
        ObjectNode raw = review(); ObjectNode issue = rich(raw);
        issue.put("draftQuote", "另一字段原文"); assertThrows(BusinessException.class, () -> OutlineWholeEpisodeResponseFormat.review(raw, draft(), 100));
        issue.put("draftQuote", "文"); issue.put("sourceEndSeconds", 101); assertThrows(BusinessException.class, () -> OutlineWholeEpisodeResponseFormat.review(raw, draft(), 100));
        issue.put("sourceEndSeconds", 12.5); issue.put("extra", "不可静默丢弃"); assertThrows(BusinessException.class, () -> OutlineWholeEpisodeResponseFormat.review(raw, draft(), 100));
        issue.remove("extra"); issue.put("field", "episodes[9].content"); assertThrows(BusinessException.class, () -> OutlineWholeEpisodeResponseFormat.review(raw, draft(), 100));
    }

    @Test void nameOnlyInventoryMapsExactRegisteredSpellingWithoutGuessingAliases() {
        ObjectNode draft = draft(); draft.withArray("characters").addObject().put("name", "顾青");
        ObjectNode receipt = J.objectNode(); receipt.putArray("decisions").addObject().put("characterId", 5).put("canonicalName", "顾青");
        ObjectNode raw = rawIdentity(); raw.withArray("nameInventory").add("顾青");
        JsonNode expanded = OutlineWholeEpisodeIdentities.expandNameInventory(raw, draft, receipt);
        assertEquals(5, expanded.path("nameMentions").get(0).path("characterId").asInt());
        assertEquals("顾青", raw.path("nameInventory").get(0).asText());
        raw.putArray("nameInventory").add("青"); assertThrows(BusinessException.class, () -> OutlineWholeEpisodeIdentities.expandNameInventory(raw, draft, receipt));
        raw.putArray("nameInventory").add("顾青").add("顾青"); assertThrows(BusinessException.class, () -> OutlineWholeEpisodeIdentities.expandNameInventory(raw, draft, receipt));
    }

    @Test void doesNotAssignUnknownNamesOrAmbiguousKnownNames() {
        ObjectNode draft = draft(); draft.withArray("characters").addObject().put("name", "阿宁");
        ObjectNode raw = rawIdentity(); raw.withArray("nameInventory").add("阿宁");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeIdentities.expandNameInventory(raw, draft, J.objectNode()));
        raw.withArray("issues").addObject().put("code", "identity").put("draftQuote", "阿宁").put("field", "characters[0].name");
        assertEquals(0, OutlineWholeEpisodeIdentities.expandNameInventory(raw, draft, J.objectNode()).path("nameMentions").get(0).path("characterId").asInt());
        ObjectNode receipt = J.objectNode(); ArrayNode decisions = receipt.putArray("decisions");
        decisions.addObject().put("characterId", 1).put("canonicalName", "阿宁"); decisions.addObject().put("characterId", 2).put("canonicalName", "阿宁");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeIdentities.expandNameInventory(raw, draft, receipt));
    }

    @Test void commonEldestSonRoleDoesNotBecomeAProperName() {
        ObjectNode draft = draft();
        draft.withArray("characters").addObject().put("id", 1).put("name", "大儿子");
        ArrayNode candidates = J.arrayNode();
        ObjectNode role = candidates.addObject().put("characterId", 1).put("name", "大儿子").put("roleName", "大儿子")
                .put("sourceType", "role").put("priorEvidenceId", "").putNull("timestampSeconds");
        OutlineWholeEpisodeIdentities.validateCandidates(candidates, draft, J.objectNode(), null);
        ((ObjectNode) draft.path("characters").get(0)).put("name", "顾大儿子");
        role.put("name", "顾大儿子").put("roleName", "顾大儿子");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeIdentities.validateCandidates(candidates, draft, J.objectNode(), null));
    }

    private static ObjectNode draft() {
        ObjectNode result = J.objectNode().put("kind", "original").put("title", "合成");
        result.putArray("episodes").addObject().put("episode", 1).put("summary", "简".repeat(50)).put("synopsis", "梗".repeat(200)).put("content", "文".repeat(500));
        result.putArray("events"); result.putArray("characters"); result.putArray("notes"); return result;
    }
    private static ObjectNode review() {
        ObjectNode result = J.objectNode().put("kind", "raw_quality_review").put("episode", 1).put("passed", false).put("needsAudio", true);
        for (String key : List.of("issues", "lookbacks", "readabilityIssues", "noteChecks", "previousIssueChecks", "dialogueAttributionChecks")) result.putArray(key);
        return result;
    }
    private static ObjectNode rawIdentity() {
        ObjectNode result = review(); result.putArray("identityChecks"); result.putArray("nameInventory"); return result;
    }
    private static ObjectNode rich(ObjectNode raw) {
        return raw.withArray("readabilityIssues").addObject().put("field", "episodes[0].content").put("draftQuote", "文")
                .put("sourceStartSeconds", 10.5).put("sourceEndSeconds", 12.5).put("evidence", "字形可读但发话者需核对。");
    }
}
