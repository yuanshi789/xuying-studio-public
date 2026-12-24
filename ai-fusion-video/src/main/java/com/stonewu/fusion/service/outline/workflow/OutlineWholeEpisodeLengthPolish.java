package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;

import java.util.List;
import java.util.Set;

/** 字数收尾有独立预算，但只在事实与归属审查已无未决问题时使用。 */
final class OutlineWholeEpisodeLengthPolish {
    static final String VERSION = "whole-reviewed-length-v1";

    private OutlineWholeEpisodeLengthPolish() { }

    static boolean eligible(JsonNode draft, JsonNode review, JsonNode identityReceipt, int tolerance) {
        if (identityReceipt.path("correctionBlocked").asBoolean()
                || !OutlineWholeEpisodeIdentities.warnings(draft, identityReceipt).isEmpty()
                || !review.path("needsAudio").isBoolean() || review.path("needsAudio").asBoolean()) return false;
        boolean outside = false;
        for (JsonNode field : OutlineWholeEpisodeContract.lengths(draft, tolerance))
            outside |= !field.path("passed").asBoolean();
        if (!outside) return false;
        for (String field : List.of("lookbacks", "readabilityIssues"))
            if (!review.path(field).isArray() || !review.path(field).isEmpty()) return false;
        if (!review.path("issues").isArray()) return false;
        for (JsonNode issue : review.path("issues"))
            if (!issue.path("code").asText().equals("length")) return false;
        for (String field : List.of("identityChecks", "dialogueAttributionChecks", "narrativeChecks")) {
            if (!review.path(field).isArray()) return false;
            for (JsonNode check : review.path(field))
                if (!check.path("status").asText().equals("supported")) return false;
        }
        for (String field : List.of("noteChecks", "previousIssueChecks")) {
            if (!review.path(field).isArray()) return false;
            for (JsonNode check : review.path(field))
                if (!Set.of("resolved", "context_only").contains(check.path("status").asText())) return false;
        }
        return true;
    }
}
