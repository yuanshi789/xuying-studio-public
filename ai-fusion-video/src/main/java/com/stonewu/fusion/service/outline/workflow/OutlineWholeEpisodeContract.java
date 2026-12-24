package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** 整集直读流程的独立合同，不借用旧事实流水线的通过凭证。 */
final class OutlineWholeEpisodeContract {
    static final String VERSION = "whole-episode-review-v1";
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private static final List<String> FIELDS = List.of("summary", "synopsis", "content");
    private static final int[] TARGETS = {50, 200, 500};
    private static final Pattern PATH = Pattern.compile("(episodes|events|characters|notes)\\[(0|[1-9]\\d*)](?:\\.([a-zA-Z]+))?");
    private static final Set<String> CODES = Set.of("fact", "missing_development", "identity", "timeline",
            "audit_language", "fragmented_narrative", "repetition", "length", "readability");

    private OutlineWholeEpisodeContract() { }

    static JsonNode draft(JsonNode value, int episode, OutlineWorkflowDocuments documents) {
        exact(value, Set.of("kind", "title", "episodes", "events", "characters", "notes"), "原文大纲");
        JsonNode checked = documents.validateResult(value, List.of(episode), "original");
        if (!checked.equals(value)) throw invalid("整集原文存在未授权字段或字段转换");
        for (String table : List.of("events", "characters")) {
            int id = 1;
            for (JsonNode row : value.path(table))
                if (row.path("id").asInt() != id++) throw invalid("核心表序号必须从1连续编号");
        }
        return checked;
    }

    static ObjectNode lengths(JsonNode draft, int tolerance) {
        if (tolerance < 0 || tolerance > 99) throw invalid("字数浮动比例超出支持范围");
        ObjectNode result = JSON.objectNode();
        JsonNode episode = draft.path("episodes").get(0);
        for (int index = 0; index < FIELDS.size(); index++) {
            String field = FIELDS.get(index);
            long count = OutlineWorkflowLengthRepair.count(episode.path(field).asText());
            long minimum = OutlineWorkflowLengthRepair.minimum(TARGETS[index], tolerance);
            long maximum = OutlineWorkflowLengthRepair.maximum(TARGETS[index], tolerance);
            result.putObject(field).put("count", count).put("target", TARGETS[index])
                    .put("minimum", minimum).put("maximum", maximum).put("passed", count >= minimum && count <= maximum);
        }
        return result;
    }

    static JsonNode review(JsonNode value, int episode, JsonNode draft, int tolerance,
            double duration, ArrayNode obligations) {
        return review(value, episode, draft, tolerance, duration, duration, obligations);
    }

    static JsonNode review(JsonNode value, int episode, JsonNode draft, int tolerance,
            double duration, double videoEnd, ArrayNode obligations) {
        exact(value, Set.of("kind", "episode", "passed", "issues", "lookbacks", "needsAudio",
                "readabilityIssues", "noteChecks", "previousIssueChecks", "dialogueAttributionChecks"), "独立审查");
        if (!value.path("kind").asText().equals("raw_quality_review") || !value.path("episode").isIntegralNumber()
                || !value.path("episode").canConvertToInt() || value.path("episode").asInt() != episode)
            throw invalid("整集审查没有对应本集");
        bool(value, "passed"); bool(value, "needsAudio");
        if (!Double.isFinite(duration) || duration <= 0 || duration > 240) throw invalid("原视频时长无效");
        if (!Double.isFinite(videoEnd) || videoEnd <= 0 || videoEnd > duration + 0.1) throw invalid("原视频画面时长无效");
        for (JsonNode issue : array(value, "issues")) {
            exact(issue, Set.of("field", "code", "draftQuote", "sourceStartSeconds", "sourceEndSeconds", "evidence", "instruction"), "审查问题");
            String field = text(issue, "field", true), code = text(issue, "code", true);
            if (!CODES.contains(code)) throw invalid("审查问题类型无效");
            String quote = text(issue, "draftQuote", !code.equals("missing_development"));
            String target = field(draft, field);
            if (!quote.isEmpty() && !target.contains(quote)) throw invalid("审查引用必须逐字来自其当前字段，不能借用别处正文或备注");
            text(issue, "evidence", true); text(issue, "instruction", true);
            time(issue, "sourceStartSeconds", "sourceEndSeconds", duration, false);
            if (code.equals("length") && !Set.of("episodes[0].summary", "episodes[0].synopsis", "episodes[0].content").contains(field))
                throw invalid("字数问题必须对应三档正文字段");
            if (code.equals("length") && lengths(draft, tolerance).path(field.substring(field.lastIndexOf('.') + 1)).path("passed").asBoolean())
                throw invalid("审查把程序已合格字段误报为字数问题");
        }
        ArrayNode lookbacks = array(value, "lookbacks");
        if (lookbacks.size() > 2) throw invalid("单轮最多请求两个原片窗口");
        for (JsonNode window : lookbacks) {
            exact(window, Set.of("startSeconds", "endSeconds", "question"), "补看片段");
            text(window, "question", true);
            time(window, "startSeconds", "endSeconds", videoEnd, true);
        }
        for (JsonNode issue : array(value, "readabilityIssues"))
            if (!issue.isTextual() || issue.asText().isBlank()) throw invalid("材料可读性问题必须是非空文字");
        checks(array(value, "noteChecks"), draft.path("notes").size(), "noteIndex", duration, true);
        checks(array(value, "previousIssueChecks"), obligations.size(), "issueIndex", duration, false);
        ArrayNode attributions = array(value, "dialogueAttributionChecks");
        if (attributions.size() > 3) throw invalid("台词主体专项检查最多返回三个高风险实例，其他问题写issues");
        boolean uncertainAttribution = false;
        for (JsonNode check : attributions) {
            exact(check, Set.of("field", "draftQuote", "sourceStartSeconds", "sourceEndSeconds", "status", "evidence"), "台词主体专项检查");
            String path = text(check, "field", true), quote = text(check, "draftQuote", true);
            if (!field(draft, path).contains(quote)) throw invalid("台词主体专项检查必须引用当前实际字段原句");
            String status = text(check, "status", true);
            if (!Set.of("supported", "uncertain").contains(status)) throw invalid("台词主体专项检查状态无效");
            uncertainAttribution |= status.equals("uncertain");
            text(check, "evidence", true); time(check, "sourceStartSeconds", "sourceEndSeconds", duration, false);
        }
        boolean clean = value.path("issues").isEmpty() && lookbacks.isEmpty() && !value.path("needsAudio").asBoolean()
                && value.path("readabilityIssues").isEmpty() && !unresolved(value.path("noteChecks"))
                && !unresolved(value.path("previousIssueChecks")) && !uncertainAttribution;
        if (value.path("passed").asBoolean() && !clean) throw invalid("存在未解决的问题或材料疑点时不能标记通过");
        boolean lengthClean = true;
        for (JsonNode item : lengths(draft, tolerance)) lengthClean &= item.path("passed").asBoolean();
        if (!value.path("passed").asBoolean() && clean && lengthClean)
            throw invalid("审查未通过必须列出具体问题，不能无理由拒绝");
        // 确定性字数检查另行阻断发布；不采信模型自报字数或仅凭 passed 布尔值放行。
        return value.deepCopy();
    }

    private static void checks(ArrayNode checks, int count, String key, double duration, boolean notes) {
        if (checks.size() != count) throw invalid("审查必须逐项覆盖全部备注与上一轮未解问题");
        Set<Integer> seen = new HashSet<>();
        for (JsonNode check : checks) {
            exact(check, Set.of(key, "status", "sourceStartSeconds", "sourceEndSeconds", "evidence"), "问题处理记录");
            JsonNode index = check.path(key);
            if (!index.isIntegralNumber() || !index.canConvertToInt() || index.asInt() < 0 || index.asInt() >= count || !seen.add(index.asInt()))
                throw invalid("审查问题索引遗漏、重复或越界");
            String status = text(check, "status", true);
            if (!(notes ? Set.of("resolved", "context_only", "unresolved") : Set.of("resolved", "unresolved")).contains(status))
                throw invalid("审查问题处理状态无效");
            text(check, "evidence", true);
            time(check, "sourceStartSeconds", "sourceEndSeconds", duration, false);
        }
    }

    static ArrayNode obligations(JsonNode previous, ArrayNode previousObligations, JsonNode reviewedDraft) {
        ArrayNode result = JSON.arrayNode();
        if (previous == null) return result;
        for (String key : List.of("issues", "lookbacks", "readabilityIssues"))
            previous.path(key).forEach(item -> result.addObject().put("type", key).set("detail", item.deepCopy()));
        if (previous.path("needsAudio").asBoolean()) result.addObject().put("type", "audio").put("detail", "关键对白或旁白仍缺可靠声音材料");
        for (JsonNode check : previous.path("dialogueAttributionChecks")) if (check.path("status").asText().equals("uncertain"))
            result.addObject().put("type", "dialogueAttribution").set("detail", check.deepCopy());
        for (JsonNode check : previous.path("noteChecks")) if (check.path("status").asText().equals("unresolved")) {
            JsonNode note = reviewedDraft.path("notes").path(check.path("noteIndex").asInt(-1));
            if (!note.isTextual()) throw invalid("上一轮未解备注缺少原始内容");
            ObjectNode obligation = result.addObject().put("type", "note").put("detail", note.asText());
            obligation.set("lastCheck", check.deepCopy());
        }
        for (JsonNode check : previous.path("previousIssueChecks")) if (check.path("status").asText().equals("unresolved")) {
            JsonNode original = previousObligations.path(check.path("issueIndex").asInt(-1));
            if (!original.isObject()) throw invalid("上一轮未解问题缺少原始定位与依据");
            ObjectNode obligation = original.deepCopy();
            obligation.set("lastCheck", check.deepCopy());
            result.add(obligation);
        }
        return result;
    }

    static List<String> warnings(JsonNode review, JsonNode draft, int episode, int tolerance) {
        List<String> warnings = new ArrayList<>();
        for (JsonNode issue : review.path("issues")) warnings.add("第" + episode + "集 " + issue.path("field").asText() + "：" + issue.path("instruction").asText());
        for (JsonNode lookback : review.path("lookbacks")) warnings.add("第" + episode + "集待补核：" + lookback.path("question").asText());
        for (JsonNode issue : review.path("readabilityIssues")) warnings.add("第" + episode + "集材料不足：" + issue.asText());
        if (review.path("needsAudio").asBoolean()) warnings.add("第" + episode + "集关键声音材料仍待核实");
        for (JsonNode check : review.path("dialogueAttributionChecks")) if (check.path("status").asText().equals("uncertain"))
            warnings.add("第" + episode + "集台词归属待核：" + check.path("evidence").asText());
        for (String key : List.of("noteChecks", "previousIssueChecks"))
            for (JsonNode check : review.path(key)) if (check.path("status").asText().equals("unresolved"))
                warnings.add("第" + episode + "集未解疑点：" + check.path("evidence").asText());
        ObjectNode lengths = lengths(draft, tolerance);
        for (String field : FIELDS) {
            JsonNode length = lengths.path(field);
            if (!length.path("passed").asBoolean()) warnings.add("第" + episode + "集 " + field + " 字数" + length.path("count").asLong()
                    + "，要求" + length.path("minimum").asLong() + "–" + length.path("maximum").asLong());
        }
        if (warnings.isEmpty() && !review.path("passed").asBoolean()) warnings.add("第" + episode + "集独立审查未通过");
        return warnings.stream().distinct().toList();
    }

    private static boolean unresolved(JsonNode checks) {
        for (JsonNode check : checks) if (check.path("status").asText().equals("unresolved")) return true;
        return false;
    }

    private static String field(JsonNode draft, String path) {
        Matcher matcher = PATH.matcher(path);
        if (!matcher.matches()) throw invalid("审查字段路径无效");
        int index;
        try { index = Integer.parseInt(matcher.group(2)); }
        catch (NumberFormatException invalidIndex) { throw invalid("审查字段路径越界"); }
        JsonNode value = draft.path(matcher.group(1)).path(index);
        if (matcher.group(3) != null) value = value.path(matcher.group(3));
        if (!value.isTextual()) throw invalid("审查必须定位当前稿中实际存在的文字字段");
        return value.asText();
    }

    private static void time(JsonNode value, String startKey, String endKey, double duration, boolean window) {
        JsonNode startNode = value.path(startKey), endNode = value.path(endKey);
        double start = startNode.asDouble(Double.NaN), end = endNode.asDouble(Double.NaN);
        if (!startNode.isNumber() || !endNode.isNumber() || !Double.isFinite(start) || !Double.isFinite(end)
                || start < 0 || end < start || end > duration || window && (end <= start || end - start > 6))
            throw invalid("原片证据时间必须位于本集内，补看窗口必须大于0且不超过6秒");
    }

    private static void exact(JsonNode value, Set<String> expected, String label) {
        if (value == null || !value.isObject()) throw invalid(label + "必须是对象");
        Set<String> names = new HashSet<>(); value.fieldNames().forEachRemaining(names::add);
        if (!names.equals(expected)) {
            Set<String> missing = new HashSet<>(expected); missing.removeAll(names);
            Set<String> extra = new HashSet<>(names); extra.removeAll(expected);
            throw invalid(label + "字段不符合整集独立合同；缺少字段：" + missing + "；多余字段：" + extra
                    + (missing.contains("notes") ? "。notes必须位于大纲对象内；没有疑点也要返回空数组[]，不能省略。" : ""));
        }
    }

    private static ArrayNode array(JsonNode value, String key) {
        if (!value.path(key).isArray()) throw invalid(key + "必须是数组");
        return (ArrayNode) value.path(key);
    }

    private static String text(JsonNode value, String key, boolean required) {
        if (!value.path(key).isTextual() || required && value.path(key).asText().isBlank()) throw invalid(key + "必须是有效文字");
        return value.path(key).asText();
    }

    private static void bool(JsonNode value, String key) {
        if (!value.path(key).isBoolean()) throw invalid(key + "必须是真实布尔值");
    }

    private static BusinessException invalid(String message) { return new BusinessException(502, message); }
}
