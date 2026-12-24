package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;

import java.util.Set;
import java.util.regex.Pattern;

/**
 * Keeps an explicitly unrevealed, non-essential explanation as context rather
 * than turning it into a failed attribution task.  This helper deliberately
 * recognizes only the narrow wording used for an absent motive/reason; an
 * unknown speaker, identity, timeline, agency, causality or ending remains a
 * blocking uncertainty and still needs evidence.
 */
final class OutlineWholeEpisodeUnknownState {
    private static final Pattern UNREVEALED_EXPLANATION = Pattern.compile(
            "(?:动机|原因|目的)(?:尚未|仍未|未曾|没有|未被|暂未)?(?:交代|说明|揭示|解释|明确|交待)"
                    + "|(?:动机|原因|目的)(?:不明|未明|未知|不详)"
                    + "|(?:需|要|等待|留待)(?:后续|后文|后集)(?:剧情)?(?:解释|交代|说明|揭示)"
                    + "|原片(?:尚未|未曾|没有|并未|未)"
                    + "(?:说明|交代|揭示|解释)?[^。！？\\n]{0,20}(?:原因|动机|目的)"
                    + "(?:未明|不明|未知|未交代|未说明)?");
    private static final Set<String> BLOCKING_HINTS = Set.of(
            "谁", "身份", "姓名", "发话", "说话", "归属", "时点", "回忆", "主体", "责任", "因果", "结尾", "结果",
            "反驳", "拒绝", "承诺", "行动对象", "受事");

    private OutlineWholeEpisodeUnknownState() { }

    /**
     * Returns true only when the question says that an explanation is absent
     * and does not also ask to identify a person, time, action or consequence.
     * A unit-scoped question is eligible only for an already supported unit;
     * an uncertain unit still requires its located evidence request.
     */
    static boolean isNonBlockingQuestion(JsonNode issue, JsonNode units) {
        if (issue == null || !issue.isObject() || !issue.path("question").isTextual()) return false;
        String question = issue.path("question").asText();
        if (!UNREVEALED_EXPLANATION.matcher(question).find()) return false;
        for (String hint : BLOCKING_HINTS) if (question.contains(hint)) return false;
        JsonNode unitId = issue.path("unitId");
        if (unitId.isNull()) return true;
        if (!unitId.isIntegralNumber() || !unitId.canConvertToInt()) return false;
        int id = unitId.asInt();
        JsonNode unit = id > 0 && id <= units.size() ? units.get(id - 1) : null;
        return unit != null && "supported".equals(unit.path("status").asText());
    }

    static boolean hasBlockingIssue(JsonNode issue, JsonNode units) {
        return !isNonBlockingQuestion(issue, units);
    }
}
