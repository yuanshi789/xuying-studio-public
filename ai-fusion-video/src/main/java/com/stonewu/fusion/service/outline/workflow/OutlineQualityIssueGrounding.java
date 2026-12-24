package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.stonewu.fusion.common.BusinessException;

/** 新审查响应的原句定位；只授权当前字段，不从其他字段、旧稿或核验备注借用原句。 */
final class OutlineQualityIssueGrounding {
    private OutlineQualityIssueGrounding() { }

    /** 在阶段原有结构校验之后调用；不修改审查结果或当前稿件。 */
    static JsonNode validate(JsonNode review, JsonNode draft) {
        if (review == null || !review.isObject() || !review.path("issues").isArray()
                || draft == null || !draft.isObject() || !draft.path("episodes").isArray()
                || draft.path("episodes").size() != 1 || !draft.path("episodes").get(0).isObject())
            throw invalid();
        JsonNode episode = draft.path("episodes").get(0);
        if (!review.path("episode").isIntegralNumber() || !review.path("episode").canConvertToInt()
                || !episode.path("episode").isIntegralNumber() || !episode.path("episode").canConvertToInt()
                || review.path("episode").asInt() <= 0
                || review.path("episode").asInt() != episode.path("episode").asInt())
            throw invalid();
        for (JsonNode issue : review.path("issues")) {
            if (!issue.isObject() || !issue.path("field").isTextual()
                    || !issue.path("code").isTextual() || !issue.path("draftQuote").isTextual())
                throw invalid();
            String field = issue.path("field").asText();
            JsonNode target = switch (field) {
                case "summary", "synopsis", "content" -> episode.path(field);
                case "events", "characters" -> draft.path(field);
                default -> throw invalid();
            };
            boolean core = field.equals("events") || field.equals("characters");
            if (core ? !target.isArray() : !target.isTextual()) throw invalid();
            String quote = issue.path("draftQuote").asText().strip();
            if (quote.isEmpty()) {
                // 遗漏的内容可能没有可引用的原句；其具体缺失事实依据仍由原有 evidence 校验负责。
                if (issue.path("code").asText().equals("missing_development")) continue;
                throw invalid();
            }
            if (!containsInOneTextValue(target, quote))
                throw new BusinessException(502, "质量审查原句未定位到当前" + field + "字段，请按当前稿件重新审核");
        }
        return review;
    }

    private static boolean containsInOneTextValue(JsonNode value, String quote) {
        if (value.isTextual()) return value.asText().contains(quote);
        if (value.isContainerNode()) {
            for (JsonNode child : value) if (containsInOneTextValue(child, quote)) return true;
        }
        return false;
    }

    private static BusinessException invalid() {
        return new BusinessException(502, "质量审查原句定位格式无效，请按当前稿件重新审核");
    }
}
