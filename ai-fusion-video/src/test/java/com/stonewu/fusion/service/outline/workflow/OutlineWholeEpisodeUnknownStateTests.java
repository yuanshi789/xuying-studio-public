package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Prepared;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

/** Regression coverage for facts the source intentionally leaves unexplained. */
class OutlineWholeEpisodeUnknownStateTests {
    private static final JsonNodeFactory J = JsonNodeFactory.instance;

    @Test void anUnrevealedMotiveOnASupportedUnitIsContextOnly() {
        ObjectNode issue = J.objectNode().put("unitId", 1).put("question", "本片未交代花妈妈突然追问往事的动机，需后续剧情解释");
        ArrayNode units = J.arrayNode();
        units.addObject().put("status", "supported");
        assertTrue(OutlineWholeEpisodeUnknownState.isNonBlockingQuestion(issue, units));
        assertFalse(OutlineWholeEpisodeUnknownState.hasBlockingIssue(issue, units));
    }

    @Test void identitySpeakerAndEndingUnknownsRemainBlocking() {
        ArrayNode units = J.arrayNode();
        units.addObject().put("status", "supported");
        for (String question : List.of("发话人未知，不能确认谁在反驳谁", "该人物身份未揭示", "结尾结果尚未明确")) {
            ObjectNode issue = J.objectNode().put("unitId", 1).put("question", question);
            assertFalse(OutlineWholeEpisodeUnknownState.isNonBlockingQuestion(issue, units), question);
        }
    }

    @Test void nonEssentialUnknownDoesNotForceAttributionResolution() {
        ObjectNode value = understanding();
        value.withArray("issues").addObject().put("unitId", 1)
                .put("question", "原片未说明该追问的动机，保持未知即可");
        ObjectNode validated = OutlineWholeEpisodeUnderstanding.validate(value, "未知状态", 1, material(), J.objectNode());
        assertEquals(1, validated.path("issues").size());
        assertDoesNotThrow(() -> OutlineWholeEpisodeAttributionEvidence.requireResolved(validated));
    }

    private static ObjectNode understanding() {
        ObjectNode value = J.objectNode().put("kind", "episode_understanding").put("episode", 1).put("title", "未知状态");
        value.putArray("characters");
        value.putArray("identityCandidates");
        ObjectNode unit = value.putArray("units").addObject().put("id", 1).put("startSeconds", 0).put("endSeconds", 5)
                .putNull("speaker").put("voiceKind", "none").put("timeline", "present")
                .put("status", "supported").put("development", "人物转身离开").put("evidence", "原片显示人物离开");
        unit.putArray("subjects");
        value.putArray("causalLinks");
        value.putArray("issues");
        value.putArray("evidenceRequests");
        return value;
    }

    private static Prepared material() {
        ObjectNode context = J.objectNode().put("episode", 1).put("durationSeconds", 10).put("videoEndSeconds", 10);
        context.putArray("images");
        return new Prepared("unknown-state-test", context, List.of(), "a".repeat(64), false);
    }
}
