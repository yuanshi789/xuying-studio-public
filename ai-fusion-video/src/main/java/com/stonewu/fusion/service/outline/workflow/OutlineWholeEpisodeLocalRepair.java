package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.List;
import java.util.Set;

/** 已合格长度的小范围正文问题采用局部编辑；仍需后续全原片审校，不能授予通过。 */
final class OutlineWholeEpisodeLocalRepair {
    static final String VERSION = "whole-local-repair-v3";
    static final String STYLE_POLISH_VERSION = "whole-style-polish-v1";
    private static final Set<String> FIELDS = Set.of("episodes[0].summary", "episodes[0].synopsis", "episodes[0].content");
    // 叙事结构失衡需要重新组织段落，不能交给禁止整段修改的局部编辑器。
    private static final Set<String> CODES = Set.of("fact", "timeline", "audit_language", "repetition");

    private OutlineWholeEpisodeLocalRepair() { }

    /** 事实、姓名及字数均已核对时，最多再清理一次明确的重复或编排说明。 */
    static boolean styleOnly(JsonNode draft, JsonNode review, int tolerance) {
        if (!reviewedTextEligible(draft, review, tolerance)) return false;
        for (JsonNode issue : review.path("issues"))
            if (!Set.of("audit_language", "repetition").contains(issue.path("code").asText())) return false;
        return true;
    }

    static boolean eligible(JsonNode draft, JsonNode review, int tolerance) {
        return reviewedTextEligible(draft, review, tolerance)
                && !repetitionRemovalNeedsFieldRewrite(draft, review, tolerance);
    }

    private static boolean reviewedTextEligible(JsonNode draft, JsonNode review, int tolerance) {
        if (!draft.path("notes").isArray() || !draft.path("notes").isEmpty()
                || !review.path("issues").isArray() || review.path("issues").isEmpty()
                || !review.path("needsAudio").isBoolean() || review.path("needsAudio").asBoolean()) return false;
        for (String field : List.of("lookbacks", "readabilityIssues"))
            if (!review.path(field).isArray() || !review.path(field).isEmpty()) return false;
        for (JsonNode limit : OutlineWholeEpisodeContract.lengths(draft, tolerance))
            if (!limit.path("passed").asBoolean()) return false;
        for (JsonNode issue : review.path("issues")) {
            String field = issue.path("field").asText(), quote = issue.path("draftQuote").asText().strip();
            if (!FIELDS.contains(field) || !CODES.contains(issue.path("code").asText()) || quote.isEmpty()) return false;
            String text = draft.path("episodes").path(0).path(field.substring("episodes[0].".length())).asText();
            if (text.indexOf(quote) < 0 || text.indexOf(quote) != text.lastIndexOf(quote)) return false;
        }
        for (String field : List.of("identityChecks", "dialogueAttributionChecks")) {
            if (!review.path(field).isArray()) return false;
            for (JsonNode check : review.path(field)) if (!check.path("status").asText().equals("supported")) return false;
        }
        // A prior repetition warning may remain unresolved while the current review
        // supplies its exact new quote; allow the final style pass to remove it.
        // Any fact, identity or timeline issue still requires the identity repair path.
        boolean onlyStyleIssues = true;
        for (JsonNode issue : review.path("issues"))
            onlyStyleIssues &= Set.of("audit_language", "repetition").contains(issue.path("code").asText());
        for (String field : List.of("noteChecks", "previousIssueChecks")) {
            if (!review.path(field).isArray()) return false;
            for (JsonNode check : review.path(field))
                if (!Set.of("resolved", "context_only").contains(check.path("status").asText())
                        && !(onlyStyleIssues && "unresolved".equals(check.path("status").asText()))) return false;
        }
        return true;
    }

    /** 去重后不足下限时，必须允许重组本字段，不能把扩写任务锁死在重复句内。 */
    static boolean repetitionRemovalNeedsFieldRewrite(JsonNode draft, JsonNode review, int tolerance) {
        JsonNode lengths = OutlineWholeEpisodeContract.lengths(draft, tolerance);
        for (String path : FIELDS) {
            String field = path.substring("episodes[0].".length());
            String text = draft.path("episodes").path(0).path(field).asText();
            boolean[] removed = new boolean[text.length()];
            boolean found = false;
            for (JsonNode issue : review.path("issues")) {
                if (!path.equals(issue.path("field").asText())
                        || !"repetition".equals(issue.path("code").asText())) continue;
                String quote = issue.path("draftQuote").asText().strip();
                int start = text.indexOf(quote);
                if (quote.isEmpty() || start < 0 || start != text.lastIndexOf(quote)) continue;
                found = true;
                for (int index = start; index < start + quote.length(); index++) removed[index] = true;
            }
            if (!found) continue;
            StringBuilder remaining = new StringBuilder();
            for (int index = 0; index < text.length(); index++) if (!removed[index]) remaining.append(text.charAt(index));
            if (OutlineWorkflowLengthRepair.count(remaining.toString()) < lengths.path(field).path("minimum").asLong()) return true;
        }
        return false;
    }

    static ObjectNode review(JsonNode source) {
        ObjectNode result = source.deepCopy();
        for (JsonNode issue : result.path("issues")) {
            String path = issue.path("field").asText();
            if (!FIELDS.contains(path)) throw new IllegalArgumentException("Local repair requires an episode text field");
            ((ObjectNode) issue).put("field", path.substring("episodes[0].".length()));
        }
        return result;
    }

    static JsonNode checkpoint(JsonNode response, int episode, JsonNode draft, JsonNode review, int tolerance) {
        JsonNode saved = OutlineQualityTextEdits.checkpoint(response, episode, draft, review,
                OutlineQualityPatch.requestedFields(review), tolerance);
        rejectRepetitionExpansion(response, review);
        return saved;
    }

    static JsonNode replay(JsonNode saved, int episode, JsonNode draft, JsonNode review, int tolerance) {
        JsonNode checked = OutlineQualityTextEdits.replay(saved, episode, draft, review,
                OutlineQualityPatch.requestedFields(review), tolerance);
        rejectRepetitionExpansion(checked.path("response"), review);
        return checked;
    }

    private static void rejectRepetitionExpansion(JsonNode response, JsonNode review) {
        for (JsonNode candidates : response.path("fields")) for (JsonNode candidate : candidates)
            for (JsonNode edit : candidate.path("edits")) {
                JsonNode issue = review.path("issues").path(edit.path("issue").asInt(-1));
                if ("repetition".equals(issue.path("code").asText())
                        && OutlineWorkflowLengthRepair.count(edit.path("text").asText())
                        > OutlineWorkflowLengthRepair.count(edit.path("old").asText()))
                    throw new BusinessException(502, "局部去重不能增加被审查重复片段的字数；请合并或删除重复内容，不得用心理、停顿或同义总结扩写补足篇幅");
            }
    }
}
