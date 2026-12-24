package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

/** Mocked independent reviewer: its explicit finding is bound to the draft's episode. */
final class OutlineWorkflowReviewFixtures {
    private OutlineWorkflowReviewFixtures() { }

    static OutlineWorkflowQuality.ReviewOutcome reviewed(JsonNode draft) {
        int episode = draft.path("episodes").get(0).path("episode").asInt();
        ObjectNode reviewed = draft.deepCopy();
        if (!reviewed.has("qualityWarnings")) reviewed.putArray("qualityWarnings");
        ObjectNode review = JsonNodeFactory.instance.objectNode().put("kind", "quality_review").put("episode", episode);
        review.putArray("issues");
        for (JsonNode issue : draft.path("qualityIssues")) {
            ObjectNode finding = issue.deepCopy();
            finding.remove("warningText");
            review.withArray("issues").add(finding);
        }
        return new OutlineWorkflowQuality.ReviewOutcome(reviewed, review);
    }
}
