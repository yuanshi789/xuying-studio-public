package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** 汇总替换了逐集核心表后，只解除有原句来源且经最终复核消失的备注告警。 */
final class OutlineCoreWarningResolution {
    private static final String RULES_VERSION = "core-warning-resolution-v1";

    private OutlineCoreWarningResolution() { }

    static ObjectNode resolve(JsonNode draft, JsonNode source, JsonNode finalReview) {
        ObjectNode output = draft.deepCopy();
        if (!finalReview.path("kind").asText().equals("core_quality_review")
                || !finalReview.path("issues").isArray() || !finalReview.path("issues").isEmpty()
                || !OutlineWorkflowQuality.withCoreAuditIssues(finalReview, draft).path("issues").isEmpty()
                || !source.path("qualityIssues").isArray() || !draft.path("qualityWarnings").isArray()) return output;

        Map<String, List<JsonNode>> grouped = new LinkedHashMap<>();
        for (JsonNode issue : source.path("qualityIssues")) {
            if (!issue.path("warningText").isTextual()) continue;
            String warning = issue.path("warningText").asText();
            grouped.computeIfAbsent(warning, ignored -> new ArrayList<>()).add(issue);
        }
        ArrayNode remaining = output.arrayNode();
        ArrayNode resolutions = output.withArray("qualityResolutions");
        for (JsonNode warning : draft.path("qualityWarnings")) {
            List<JsonNode> issues = grouped.get(warning.asText());
            if (issues == null || !issues.stream().allMatch(issue -> resolved(issue, source, draft))) {
                remaining.add(warning.deepCopy());
                continue;
            }
            for (JsonNode issue : issues) {
                ObjectNode record = output.objectNode().put("rules", RULES_VERSION).put("status", "resolved")
                        .put("reason", "最终核心表独立审校及备注检查通过，原问题引文已不在对应核心字段中；原问题保留供回查");
                record.set("sourceIssue", issue.deepCopy());
                boolean existing = false;
                for (JsonNode previous : resolutions) existing |= previous.equals(record);
                if (!existing) resolutions.add(record);
            }
        }
        output.set("qualityWarnings", remaining);
        return output;
    }

    private static boolean resolved(JsonNode issue, JsonNode source, JsonNode draft) {
        String field = issue.path("field").asText();
        if (!List.of("events", "characters").contains(field) || !issue.path("code").asText().equals("audit_language")
                || !issue.path("episode").isIntegralNumber() || !issue.path("episode").canConvertToInt()
                || issue.path("episode").asInt() <= 0 || !source.path(field).isArray() || !draft.path(field).isArray()) return false;
        for (String name : List.of("draftQuote", "detail", "evidence", "warningText"))
            if (!issue.path(name).isTextual() || issue.path(name).asText().isBlank()) return false;
        boolean episodeExists = false, warningExists = false;
        for (JsonNode episode : source.path("episodes")) episodeExists |= episode.path("episode").asInt() == issue.path("episode").asInt();
        for (JsonNode warning : source.path("qualityWarnings")) warningExists |= warning.equals(issue.path("warningText"));
        String rendered = "第" + issue.path("episode").asInt() + "集 " + field + "：" + issue.path("detail").asText()
                + "（依据：" + issue.path("evidence").asText() + "）";
        String quote = issue.path("draftQuote").asText();
        return episodeExists && warningExists && rendered.equals(issue.path("warningText").asText())
                && containsText(source.path(field), quote) && !containsText(draft.path(field), quote);
    }

    private static boolean containsText(JsonNode value, String quote) {
        if (value.isTextual()) return value.asText().contains(quote);
        if (value.isContainerNode()) for (JsonNode child : value) if (containsText(child, quote)) return true;
        return false;
    }
}
