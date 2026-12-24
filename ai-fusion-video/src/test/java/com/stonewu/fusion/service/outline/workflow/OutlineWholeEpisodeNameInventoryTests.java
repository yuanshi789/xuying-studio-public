package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Set;
import java.util.stream.Collectors;
import java.util.stream.StreamSupport;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/** Synthetic protocol tests: no release artifacts, media files, network or model requests. */
class OutlineWholeEpisodeNameInventoryTests {
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;

    @Test
    void findsEveryContentColumnWithoutIncludingNotesTitleOrNumbers() {
        ObjectNode draft = draft();
        for (String table : List.of("episodes", "events", "characters")) {
            ObjectNode row = (ObjectNode) draft.path(table).get(0);
            List<String> fields = StreamSupport.stream(row.spliterator(), false).filter(JsonNode::isTextual)
                    .map(JsonNode::asText).toList();
            assertFalse(fields.isEmpty());
            row.fieldNames().forEachRemaining(key -> { if (row.path(key).isTextual()) row.put(key, "沈明月与沈明月"); });
        }
        draft.put("title", "沈明月"); draft.withArray("notes").add("沈明月");
        ObjectNode raw = raw(); add(raw, "沈明月", 1);
        ObjectNode before = draft.deepCopy(), reviewBefore = raw.deepCopy();
        JsonNode result = expand(raw, draft, receipt());
        assertEquals(13, result.path("nameMentions").size());
        assertEquals(Set.of("episodes[0].summary", "episodes[0].synopsis", "episodes[0].content", "events[0].event",
                "events[0].episodes", "events[0].characters", "events[0].description", "events[0].result", "characters[0].name",
                "characters[0].identity", "characters[0].traits", "characters[0].arc", "characters[0].outcome"), paths(result, "沈明月"));
        assertEquals(before, draft); assertEquals(reviewBefore, raw);
    }

    @Test
    void neverInfersShortNameFromFullNameOrAssignsItsIdentity() {
        ObjectNode draft = draft();
        ((ObjectNode) draft.path("events").get(0)).put("description", "沈明月离开");
        ObjectNode raw = raw(); add(raw, "明月", 0); issue(raw, "events[0].description", "明月", "identity");
        assertThrows(BusinessException.class, () -> expand(raw, draft, receipt()));
        ((ObjectNode) draft.path("events").get(0)).put("description", "明月沈明月明月");
        JsonNode result = expand(raw, draft, receipt());
        assertEquals(Set.of("events[0].description"), paths(result, "明月"));
        assertEquals(0, result.path("nameMentions").get(0).path("characterId").asInt());
        add(raw, "沈明月", 1);
        JsonNode rejectedQuality = validate(raw, draft, receipt());
        assertFalse(rejectedQuality.path("passed").asBoolean());
        assertFalse(OutlineWholeEpisodeIdentities.reviewWarnings(rejectedQuality).isEmpty());
        ((ObjectNode) raw.path("nameInventory").get(0)).put("characterId", 1);
        assertThrows(BusinessException.class, () -> validate(raw, draft, receipt()));
    }

    @Test
    void unknownNameRequiresIdentityIssueAndNeverPasses() {
        ObjectNode draft = draft();
        ((ObjectNode) draft.path("events").get(0)).put("description", "明月独立离开");
        ObjectNode raw = raw(); add(raw, "沈明月", 1); add(raw, "明月", 0);
        assertThrows(BusinessException.class, () -> validate(raw, draft, receipt()));
        issue(raw, "events[0].description", "明月", "fact");
        assertThrows(BusinessException.class, () -> validate(raw, draft, receipt()));
        ((ObjectNode) raw.path("issues").get(0)).put("code", "identity");
        JsonNode failed = validate(raw, draft, receipt());
        assertFalse(failed.path("passed").asBoolean());
        raw.put("passed", true);
        assertThrows(BusinessException.class, () -> validate(raw, draft, receipt()));
        ObjectNode canonical = failed.deepCopy(); canonical.put("passed", true); canonical.putArray("issues");
        assertThrows(BusinessException.class, () -> checkpoint(canonical, draft, receipt()));
    }

    @Test
    void knownNamesCannotBeOmittedAndUnknownNamesAreNeverInvented() {
        ObjectNode draft = draft(); ObjectNode raw = raw();
        raw.put("passed", true);
        assertTrue(expand(raw, draft, receipt()).path("nameMentions").isEmpty());
        assertThrows(BusinessException.class, () -> validate(raw, draft, receipt()));
        add(raw, "沈明月", 1);
        ((ObjectNode) draft.path("events").get(0)).put("description", "未登记的人物小竹来到院中");
        JsonNode normalized = validate(raw, draft, receipt());
        assertTrue(paths(normalized, "小竹").isEmpty());
        // Unknown proper-name completeness remains an independent model review obligation; this is not NER.
        assertEquals(1, normalized.path("nameMentions").size());
        ((ObjectNode) raw.path("nameInventory").get(0)).put("characterId", 2);
        assertThrows(BusinessException.class, () -> validate(raw, draft, receipt()));
    }

    @Test
    void rejectsDuplicatesNotesOnlyNonexistentAndNonIntegerIds() {
        ObjectNode draft = draft(); draft.withArray("notes").add("朱长风");
        ObjectNode raw = raw(); add(raw, "朱长风", 1);
        assertThrows(BusinessException.class, () -> expand(raw, draft, receipt()));
        ((ObjectNode) raw.path("nameInventory").get(0)).put("name", "不存在");
        assertThrows(BusinessException.class, () -> expand(raw, draft, receipt()));
        ((ObjectNode) raw.path("nameInventory").get(0)).put("name", "沈明月"); add(raw, "沈明月", 0);
        assertThrows(BusinessException.class, () -> expand(raw, draft, receipt()));
        ((ArrayNode) raw.path("nameInventory")).remove(1);
        for (JsonNode id : List.of(JSON.numberNode(-1), JSON.numberNode(1.2), JSON.numberNode(2147483648L), JSON.textNode("1"))) {
            ((ObjectNode) raw.path("nameInventory").get(0)).set("characterId", id);
            assertThrows(BusinessException.class, () -> expand(raw, draft, receipt()));
        }
    }

    @Test
    void keepsRawAndCheckpointProtocolsSeparate() {
        ObjectNode draft = draft(); ObjectNode raw = raw(); raw.put("passed", true); add(raw, "沈明月", 1);
        JsonNode canonical = validate(raw, draft, receipt());
        assertEquals(canonical, checkpoint(canonical, draft, receipt()));
        assertThrows(BusinessException.class, () -> validate(canonical, draft, receipt()));
        assertThrows(BusinessException.class, () -> checkpoint(raw, draft, receipt()));
        ObjectNode groups = raw.deepCopy(); groups.remove("nameInventory"); groups.putArray("nameMentionGroups");
        assertThrows(BusinessException.class, () -> validate(groups, draft, receipt()));
        assertThrows(BusinessException.class, () -> checkpoint(groups, draft, receipt()));
        raw.putArray("nameMentionGroups");
        assertThrows(BusinessException.class, () -> validate(raw, draft, receipt()));
    }

    @Test
    void capsExpandedReferencesAndRejectsInventedFields() {
        ObjectNode draft = JSON.objectNode(); ArrayNode events = draft.putArray("events");
        for (int index = 0; index < 256; index++) events.addObject().put("description", "沈明月");
        ObjectNode raw = raw(); add(raw, "沈明月", 1);
        assertEquals(256, expand(raw, draft, receipt()).path("nameMentions").size());
        events.addObject().put("description", "沈明月");
        assertThrows(BusinessException.class, () -> expand(raw, draft, receipt()));
        ((ObjectNode) raw.path("nameInventory").get(0)).putArray("fields").add("events[0].description");
        assertThrows(BusinessException.class, () -> expand(raw, draft(), receipt()));
    }

    private static ObjectNode draft() {
        ObjectNode value = JSON.objectNode().put("kind", "original").put("title", "合成剧目");
        value.putArray("episodes").addObject().put("episode", 1).put("summary", "简".repeat(50))
                .put("synopsis", "梗".repeat(200)).put("content", "文".repeat(500));
        value.putArray("events").addObject().put("id", 1).put("event", "出门").put("episodes", "第1集")
                .put("characters", "女子").put("description", "女子离开").put("result", "离开院落");
        value.putArray("characters").addObject().put("id", 1).put("name", "沈明月").put("identity", "女子")
                .put("traits", "").put("arc", "离开").put("outcome", "离开院落");
        value.putArray("notes"); return value;
    }
    private static ObjectNode receipt() {
        ObjectNode value = JSON.objectNode(); value.putArray("decisions").addObject().put("characterId", 1).put("canonicalName", "沈明月"); return value;
    }
    private static ObjectNode raw() {
        ObjectNode value = JSON.objectNode().put("kind", "raw_quality_review").put("episode", 1).put("passed", false).put("needsAudio", false);
        for (String key : List.of("issues", "lookbacks", "readabilityIssues", "noteChecks", "previousIssueChecks", "dialogueAttributionChecks", "nameInventory")) value.putArray(key);
        value.putArray("identityChecks").addObject().put("characterId", 1).put("canonicalName", "沈明月").put("status", "supported")
                .put("sourceStartSeconds", 1).put("sourceEndSeconds", 2).put("evidence", "合成身份对应"); return value;
    }
    private static void add(ObjectNode value, String name, int id) { value.withArray("nameInventory").addObject().put("name", name).put("characterId", id); }
    private static void issue(ObjectNode value, String field, String quote, String code) {
        value.withArray("issues").addObject().put("field", field).put("draftQuote", quote).put("code", code)
                .put("sourceStartSeconds", 1).put("sourceEndSeconds", 2).put("evidence", "姓名未登记").put("instruction", "核实姓名");
    }
    private static ObjectNode expand(JsonNode raw, JsonNode draft, JsonNode receipt) { return OutlineWholeEpisodeIdentities.expandNameInventory(raw, draft, receipt); }
    private static JsonNode validate(JsonNode raw, JsonNode draft, JsonNode receipt) { return OutlineWholeEpisodeIdentities.review(raw, 1, draft, 10, 100, 100, JSON.arrayNode(), receipt); }
    private static JsonNode checkpoint(JsonNode raw, JsonNode draft, JsonNode receipt) { return OutlineWholeEpisodeIdentities.reviewCheckpoint(raw, 1, draft, 10, 100, 100, JSON.arrayNode(), receipt); }
    private static Set<String> paths(JsonNode review, String name) {
        return StreamSupport.stream(review.path("nameMentions").spliterator(), false)
                .filter(mention -> mention.path("name").asText().equals(name)).map(mention -> mention.path("field").asText()).collect(Collectors.toSet());
    }
}
