package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** 字数修订只接收越界正文，核心表和未决备注由程序保留。 */
final class OutlineWholeEpisodeLengthRepair {
    private OutlineWholeEpisodeLengthRepair() { }

    static JsonNode apply(JsonNode value, int episode, JsonNode draft, JsonNode lengths) {
        exact(value, Set.of("kind", "episode", "fields"));
        if (!value.path("kind").asText().equals("length_repair")
                || !value.path("episode").isIntegralNumber() || value.path("episode").asInt() != episode)
            throw invalid("字数修订类型或集号不匹配");
        Set<String> required = new HashSet<>();
        for (String field : List.of("summary", "synopsis", "content"))
            if (!lengths.path(field).path("passed").asBoolean()) required.add(field);
        exact(value.path("fields"), required);
        ObjectNode result = draft.deepCopy();
        ObjectNode row = (ObjectNode) result.path("episodes").get(0);
        for (String field : required) {
            JsonNode text = value.path("fields").path(field);
            if (!text.isTextual() || text.asText().isBlank()) throw invalid("字数修订正文不能为空");
            row.put(field, text.asText());
        }
        return result;
    }

    private static void exact(JsonNode value, Set<String> required) {
        Set<String> actual = new HashSet<>();
        if (value.isObject()) value.fieldNames().forEachRemaining(actual::add);
        if (!value.isObject() || !actual.equals(required)) throw invalid("字数修订只能提交实际越界正文");
    }

    private static BusinessException invalid(String message) { return new BusinessException(502, message); }
}
