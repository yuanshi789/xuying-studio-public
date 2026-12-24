package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.Test;

import java.util.HashSet;
import java.util.List;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.*;

@Disabled("Public release excludes private regression fixtures")
class OutlineWholeEpisodeAttributionClarityTests {
    private static final ObjectMapper J = new ObjectMapper();

    @Test void multipleParticipantIndirectQuestionsMustNameTheirReflexiveObject() {
        for (String text : List.of("甲问乙究竟在帮助同伴还是帮助自己。", "甲嗔怪她只顾照顾自己。", "甲追问男孩为何一直指责自己。")) {
            ArrayNode risks = OutlineWholeEpisodeAttributionClarity.risks(draft(text));
            assertEquals(1, risks.size(), text);
            assertEquals("episodes[0].content", risks.path(0).path("field").asText());
            assertTrue(text.contains(risks.path(0).path("draftQuote").asText()));
        }
    }

    @Test void explicitSubjectsOrdinaryReflexivesAndDirectQuotesRemainValid() {
        for (String text : List.of("甲说自己能完成工作。", "甲告诉乙自己要离开。", "女孩自己收好东西。",
                "甲问乙是否由女孩自己决定。", "甲问自己为什么迟到。", "男孩问她吃饭没有，又说自己饿了。",
                "甲问乙忙不忙，乙随后回答自己有空。", "甲问她吃饭没有，随后解释自己已经吃过。",
                "男孩问她为何这么小，她强调自己已经四岁。", "询问甲为何带回孩子，以乙不及自己腰高回应她的反驳。",
                "甲问乙：‘你是否只顾自己？’", "甲问乙：\"你是否只顾自己？\"", "甲问乙：“你是否只顾自己？”",
                "甲问乙，究竟是谁让乙去帮助甲。", "甲随后说自己会照顾乙。"))
            assertTrue(OutlineWholeEpisodeAttributionClarity.risks(draft(text)).isEmpty(), text);
    }

    @Test void abstractReplyMustHaveAnExplicitSourceButNoSpeakerIsInvented() {
        ObjectNode draft = draft("甲解释原因，随后的回应却将这件事说成关心同伴。");
        JsonNode risk = OutlineWholeEpisodeAttributionClarity.risks(draft).path(0);
        assertTrue(risk.path("draftQuote").asText().startsWith("随后的回应"));
        assertTrue(risk.path("instruction").asText().contains("确认"));
        assertFalse(risk.path("instruction").asText().contains("乙"));
        for (String text : List.of("甲随后的回应说明了原因。", "男孩随后的回答说明了原因。", "她接下来的话解释了安排。", "随后的回答来自乙。",
                "随后的回答是由乙作出的。", "随后的话仍由甲来说。", "随后的回答明确来自乙。", "随后的话由这位父亲继续说完。",
                "甲解释原因，乙随后说明自己的看法。"))
            assertTrue(OutlineWholeEpisodeAttributionClarity.risks(draft(text)).isEmpty(), text);
    }

    @Test void allTablesAreCheckedWithoutTreatingNotesAsNarrative() {
        ObjectNode draft = draft("甲说自己明白。");
        draft.withArray("events").addObject().put("description", "甲问乙是否只顾自己。");
        ((ObjectNode) draft.path("characters").path(0)).put("outcome", "询问乙为何帮助自己。");
        draft.withArray("notes").add("甲问乙是否只顾自己。");
        assertEquals(Set.of("events[0].description", "characters[0].outcome"), fields(OutlineWholeEpisodeAttributionClarity.risks(draft)));
    }

    @Test void realProgramPassesWithAmbiguousWordingAreRejectedOnCheckpointValidation() throws Exception {
        for (int episode : List.of(3, 4)) {
            JsonNode fixture = fixture(episode), originalReview = fixture.path("review");
            assertTrue(originalReview.path("passed").asBoolean());
            JsonNode checked = validate(fixture, originalReview);
            assertFalse(checked.path("passed").asBoolean());
            assertFalse(OutlineWholeEpisodeContract.warnings(checked, fixture.path("draft"), episode, 10).isEmpty());
            assertEquals(checked, validate(fixture, checked));
            assertTrue(originalReview.path("passed").asBoolean());
            Set<String> affected = fields(checked.path("issues"));
            if (episode == 3) assertTrue(affected.containsAll(Set.of("episodes[0].summary", "episodes[0].synopsis", "episodes[0].content",
                    "events[0].description", "characters[1].outcome")));
            else assertTrue(affected.contains("episodes[0].content"));
            for (JsonNode issue : checked.path("issues")) {
                assertEquals("readability", issue.path("code").asText());
                assertTrue(issue.path("evidence").asText().contains("不判断原片事实"));
            }
        }
    }

    @Test void reviewCannotUseVideoKnowledgeToExplainAwayAnAmbiguousDraft() throws Exception {
        JsonNode fixture = fixture(3);
        String prompt = OutlineWholeEpisodePrompts.review(3, 10, J.createObjectNode(), J.createObjectNode(),
                fixture.path("draft"), J.createArrayNode());
        assertTrue(prompt.contains("attributionClarityRisks"));
        assertTrue(prompt.contains("原片替稿件解释反身词"));
        assertTrue(prompt.contains("不能在evidence中补出角色后仍放过原歧义句"));
        String genericPrompt = OutlineWholeEpisodePrompts.original("合成", 1, 10, J.createObjectNode(), J.createObjectNode());
        assertTrue(genericPrompt.contains("施事和动作受事"));
        assertTrue(genericPrompt.contains("不同人物接话时重新点名主语"));
        assertFalse(genericPrompt.contains("汐汐"));
        assertFalse(genericPrompt.contains("听水小锦鲤"));
    }

    private static JsonNode validate(JsonNode fixture, JsonNode review) {
        return OutlineWholeEpisodeUnderstanding.review(review, fixture.path("draft").path("episodes").path(0).path("episode").asInt(),
                fixture.path("draft"), 10, fixture.path("duration").asDouble(), fixture.path("videoEnd").asDouble(),
                (ArrayNode) fixture.path("obligations"), fixture.path("identities"), fixture.path("understanding"), true);
    }

    private static Set<String> fields(JsonNode risks) {
        Set<String> fields = new HashSet<>();
        for (JsonNode risk : risks) fields.add(risk.path("field").asText());
        return fields;
    }

    private static JsonNode fixture(int episode) throws Exception {
        try (var input = OutlineWholeEpisodeAttributionClarityTests.class.getResourceAsStream("/outline-attribution-clarity/real-ep" + episode + "-ambiguous-attribution.json")) {
            assertNotNull(input);
            return J.readTree(input);
        }
    }

    private static ObjectNode draft(String text) {
        ObjectNode draft = J.createObjectNode();
        draft.putArray("episodes").addObject().put("content", text);
        draft.putArray("events"); draft.putArray("notes");
        ArrayNode characters = draft.putArray("characters");
        characters.addObject().put("name", "甲"); characters.addObject().put("name", "乙");
        return draft;
    }
}
