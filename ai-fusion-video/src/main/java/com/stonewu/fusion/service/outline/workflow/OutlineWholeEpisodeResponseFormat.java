package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.HashSet;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** 明确支持文字与结构化备注两种输入；仅排版，不改正文、不删除疑点、不授予质量通过。 */
final class OutlineWholeEpisodeResponseFormat {
    private static final Pattern FIELD = Pattern.compile("(episodes|events|characters|notes)\\[(0|[1-9]\\d*)](?:\\.([a-zA-Z]+))?");

    private OutlineWholeEpisodeResponseFormat() { }

    static JsonNode draft(JsonNode value) {
        if (!value.isObject() || !value.path("notes").isArray()) return value;
        ObjectNode result = value.deepCopy();
        ArrayNode notes = result.putArray("notes");
        for (JsonNode note : value.path("notes")) {
            if (note.isTextual()) { notes.add(note); continue; }
            exact(note, Set.of("issue", "needsAudio"));
            String issue = text(note, "issue");
            if (!note.path("needsAudio").isBoolean()) throw invalid("结构化备注的补听标记必须是布尔值");
            notes.add((note.path("needsAudio").asBoolean() ? "需补听：" : "无需补听：") + issue);
        }
        return result;
    }

    static JsonNode review(JsonNode value, JsonNode draft, double duration) {
        if (!value.isObject() || !value.path("readabilityIssues").isArray()) return value;
        ObjectNode result = value.deepCopy();
        ArrayNode issues = result.putArray("readabilityIssues");
        for (JsonNode issue : value.path("readabilityIssues")) {
            if (issue.isTextual()) { issues.add(issue); continue; }
            exact(issue, Set.of("field", "draftQuote", "sourceStartSeconds", "sourceEndSeconds", "evidence"));
            String field = text(issue, "field"), quote = text(issue, "draftQuote"), evidence = text(issue, "evidence");
            Matcher matcher = FIELD.matcher(field);
            if (!matcher.matches()) throw invalid("结构化材料疑点必须定位当前稿的文字字段");
            int index;
            try { index = Integer.parseInt(matcher.group(2)); }
            catch (NumberFormatException error) { throw invalid("结构化材料疑点的字段索引越界"); }
            JsonNode target = draft.path(matcher.group(1)).path(index);
            if (matcher.group(3) != null) target = target.path(matcher.group(3));
            if (!target.isTextual() || !target.asText().contains(quote))
                throw invalid("结构化材料疑点的引用必须逐字来自当前字段");
            JsonNode start = issue.path("sourceStartSeconds"), end = issue.path("sourceEndSeconds");
            if (!start.isNumber() || !end.isNumber() || !Double.isFinite(duration) || duration <= 0
                    || !Double.isFinite(start.asDouble()) || !Double.isFinite(end.asDouble())
                    || start.asDouble() < 0 || end.asDouble() < start.asDouble() || end.asDouble() > duration)
                throw invalid("结构化材料疑点的证据时间必须位于本集内");
            // 所有原始字段值均保留在独立备注中；通过状态、声音请求和其他问题完全不变。
            issues.add(field + "；原句：" + quote + "；" + start + "–" + end + "秒；" + evidence);
        }
        return result;
    }

    private static void exact(JsonNode value, Set<String> fields) {
        Set<String> actual = new HashSet<>();
        if (value.isObject()) value.fieldNames().forEachRemaining(actual::add);
        if (!value.isObject() || !actual.equals(fields)) throw invalid("结构化备注字段无效，不能丢弃或猜测未定义字段");
    }

    private static String text(JsonNode value, String field) {
        if (!value.path(field).isTextual() || value.path(field).asText().isBlank())
            throw invalid("结构化备注的" + field + "必须是非空文字");
        return value.path(field).asText();
    }

    private static BusinessException invalid(String message) { return new BusinessException(502, message); }
}
