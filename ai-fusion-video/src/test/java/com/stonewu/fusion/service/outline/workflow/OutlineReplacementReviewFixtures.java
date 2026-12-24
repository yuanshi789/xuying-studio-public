package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.util.ArrayList;
import java.util.List;

/** 仅测试契约/工作流的可核验引用，不代表模型语义验收。 */
final class OutlineReplacementReviewFixtures {
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private OutlineReplacementReviewFixtures() { }

    static ObjectNode fromPrompt(String prompt) {
        JsonNode context = promptValue(prompt, "context", "currentDraft");
        JsonNode draft = promptValue(prompt, "currentDraft", "previousReview");
        return passing(draft, context, context.path("coreOnly").asBoolean());
    }

    static JsonNode promptValue(String prompt, String field, String next) {
        String marker = "\n" + field + "：\n";
        int start = prompt.lastIndexOf(marker) + marker.length();
        int end = next == null ? prompt.length() : prompt.indexOf("\n" + next + "：\n", start);
        try { return new ObjectMapper().readTree(prompt.substring(start, end)); }
        catch (Exception failure) { throw new IllegalArgumentException("Cannot parse fixture prompt " + field, failure); }
    }

    static ObjectNode passing(JsonNode draft, JsonNode context, boolean coreOnly) {
        ObjectNode review = JSON.objectNode().put("kind", "replacement_quality_review").put("passed", true);
        ArrayNode checks = review.putArray("checks");
        for (String field : OutlineReplacementReviewContract.fields(draft, coreOnly)) {
            ObjectNode check = checks.addObject().put("field", field).put("status", "supported").put("evidence", "测试逐项引用");
            ArrayNode refs = check.putArray("references");
            String document = coreOnly && !field.equals("/mapping") ? "approvedEpisodes" : "source";
            String path = document.equals("source") ? "/episodes/0/content" : "/0/content";
            reference(refs, document, path, context.path(document).at(path).asText().substring(0, 1));
            if (field.equals("/mapping")) addRowReference(refs, context, 0);
            check.putArray("issueIndexes");
        }
        List<Integer> episodes = new ArrayList<>();
        draft.path("episodes").forEach(row -> episodes.add(row.path("episode").asInt()));
        ArrayNode rules = review.putArray("ruleChecks");
        for (JsonNode rule : OutlineReplacementReviewContract.rules(context, episodes)) {
            ObjectNode check = rules.addObject().put("sheetName", rule.path("sheetName").asText())
                    .put("rowNumber", rule.path("rowNumber").asInt()).put("status", "supported").put("evidence", "测试规则引用");
            for (int i = 0; i < context.path("replacementRows").size(); i++)
                if (OutlineReplacementReviewContract.address(rule).equals(OutlineReplacementReviewContract.address(context.path("replacementRows").get(i))))
                    addRowReference(check.putArray("references"), context, i);
            check.putArray("issueIndexes");
        }
        review.putArray("issues");
        return review;
    }

    static void problem(ObjectNode review, JsonNode draft, JsonNode context, String field, String code) {
        review.put("passed", false);
        ArrayNode issues = review.withArray("issues");
        int index = issues.size();
        ObjectNode issue = issues.addObject().put("field", field).put("code", code)
                .put("draftQuote", code.equals("mapping_conflict") ? "" : draft.at(field).asText()).put("detail", "测试定位问题");
        reference(issue.putArray("references"), "source", "/episodes/0/content", context.path("source").at("/episodes/0/content").asText().substring(0, 1));
        for (JsonNode check : review.path("checks")) if (check.path("field").asText().equals(field)) {
            ((ObjectNode) check).put("status", "needs_revision").withArray("issueIndexes").add(index);
        }
    }

    private static void addRowReference(ArrayNode refs, JsonNode context, int row) {
        JsonNode cells = context.path("replacementRows").get(row).path("cells");
        for (int i = 0; i < cells.size(); i++) if (!cells.get(i).asText().isBlank()) {
            reference(refs, "replacementRows", "/" + row + "/cells/" + i, cells.get(i).asText()); return;
        }
    }
    private static void reference(ArrayNode refs, String document, String path, String quote) {
        refs.addObject().put("document", document).put("path", path).put("quote", quote);
    }
}
