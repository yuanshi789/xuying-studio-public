package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;

/** Synthetic fixture factory shared by workflow tests. */
final class OutlineEpisodeResultsTests {
    private OutlineEpisodeResultsTests() {
    }

    static ObjectNode draft(int episode, String marker, boolean warning) {
        ObjectNode result = new ObjectMapper().createObjectNode()
                .put("kind", "original")
                .put("title", "Synthetic Project")
                .put("originalCheckpoint", "synthetic-checkpoint");
        result.putArray("episodes").addObject()
                .put("episode", episode)
                .put("summary", "Synthetic summary ".repeat(5).trim())
                .put("synopsis", "Synthetic synopsis ".repeat(20).trim())
                .put("content", "Synthetic content ".repeat(50).trim());
        result.putArray("events").addObject()
                .put("id", 1)
                .put("event", marker + " event")
                .put("episodes", "Episode " + episode)
                .put("characters", marker + " character")
                .put("description", marker + " description")
                .put("result", marker + " result");
        result.putArray("characters").addObject()
                .put("id", 1)
                .put("name", marker + " character")
                .put("identity", marker + " identity")
                .put("traits", "decisive")
                .put("arc", "investigates the situation")
                .put("outcome", "keeps investigating");
        result.putArray("notes").add(marker + " note");
        result.putArray("qualityWarnings");
        if (warning) {
            result.withArray("qualityWarnings").add("Synthetic warning");
        }
        return result;
    }
}
