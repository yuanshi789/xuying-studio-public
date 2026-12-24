package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.HashSet;
import java.util.Set;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** 三档叙事检查与事实/姓名审查共用一次请求；不接受省略检查或矛盾的通过结论。 */
final class OutlineWholeEpisodeNarrativeReview {
    static final String VERSION = "whole-narrative-review-v3";
    private static final Pattern EDITORIAL = Pattern.compile("(?:本集|结尾)(?:停在|停留在|止于|收束于)[^。！？\\n]*|留下悬念");
    private static final Set<String> FIELDS = Set.of("summary", "synopsis", "content");
    private static final Set<String> CHECK_FIELDS = Set.of("field", "status", "mainDevelopment", "draftQuote",
            "sourceStartSeconds", "sourceEndSeconds", "evidence", "issueIndex");

    private OutlineWholeEpisodeNarrativeReview() { }

    static JsonNode review(JsonNode value, int episode, JsonNode draft, int tolerance, double duration,
            double videoEnd, ArrayNode obligations, JsonNode identities, boolean checkpoint) {
        if (value == null || !value.isObject()) throw invalid("叙事审查必须是对象");
        JsonNode checks = value.path("narrativeChecks");
        if (!checks.isArray() || checks.size() != 3) throw invalid("必须分别检查简介、梗概和本集内容");
        ObjectNode base = value.deepCopy(); base.remove("narrativeChecks");
        ObjectNode checked = (ObjectNode) (checkpoint
                ? OutlineWholeEpisodeIdentities.reviewCheckpoint(base, episode, draft, tolerance, duration, videoEnd, obligations, identities)
                : OutlineWholeEpisodeIdentities.review(base, episode, draft, tolerance, duration, videoEnd, obligations, identities));
        Set<String> seen = new HashSet<>();
        for (JsonNode check : checks) {
            Set<String> names = new HashSet<>(); check.fieldNames().forEachRemaining(names::add);
            if (!check.isObject() || !names.equals(CHECK_FIELDS)) throw invalid("叙事检查字段不完整");
            String field = text(check, "field"), status = text(check, "status");
            if (!FIELDS.contains(field) || !seen.add(field)) throw invalid("叙事检查栏位重复或无效");
            text(check, "mainDevelopment"); text(check, "evidence");
            String quote = text(check, "draftQuote");
            if (!draft.path("episodes").path(0).path(field).asText().contains(quote))
                throw invalid("叙事检查引用必须逐字来自对应的当前正文");
            double start = check.path("sourceStartSeconds").asDouble(Double.NaN);
            double end = check.path("sourceEndSeconds").asDouble(Double.NaN);
            if (!check.path("sourceStartSeconds").isNumber() || !check.path("sourceEndSeconds").isNumber()
                    || !Double.isFinite(start) || !Double.isFinite(end) || start < 0 || end < start || end > duration)
                throw invalid("叙事检查须定位本集原片时间");
            JsonNode index = check.path("issueIndex");
            if (!index.isIntegralNumber() || !index.canConvertToInt()) throw invalid("叙事问题编号必须为整数");
            if (status.equals("supported")) {
                if (index.asInt() != -1) throw invalid("无叙事问题时编号必须为-1");
            } else if (status.equals("needs_revision")) {
                JsonNode issue = checked.path("issues").path(index.asInt());
                if (index.asInt() < 0 || !issue.path("field").asText().equals("episodes[0]." + field))
                    throw invalid("叙事修订必须关联本字段的具体审查问题");
                if (checked.path("passed").asBoolean()) throw invalid("叙事仍需修订时不能通过");
            } else throw invalid("叙事检查状态无效");
        }
        checked.set("narrativeChecks", checks.deepCopy());
        checkEditorialLanguage(checked, draft);
        OutlineWholeEpisodeAttributionClarity.check(checked, draft);
        return checked;
    }

    /** 明确的编排标签由程序定位，不新增剧情判断；仍交给原片修订和独立复审。 */
    private static void checkEditorialLanguage(ObjectNode review, JsonNode draft) {
        for (String table : List.of("episodes", "events", "characters")) {
            for (int row = 0; row < draft.path(table).size(); row++) {
                var fields = draft.path(table).path(row).fields();
                while (fields.hasNext()) {
                    var field = fields.next();
                    if (!field.getValue().isTextual()) continue;
                    Matcher match = EDITORIAL.matcher(field.getValue().asText());
                    if (!match.find()) continue;
                    String path = table + "[" + row + "]." + field.getKey();
                    String quote = match.group();
                    boolean recorded = false;
                    for (JsonNode issue : review.path("issues"))
                        if (issue.path("field").asText().equals(path) && issue.path("code").asText().equals("audit_language")
                                && issue.path("draftQuote").asText().contains(quote)) recorded = true;
                    if (recorded) continue;
                    int index = review.path("issues").size();
                    review.withArray("issues").addObject().put("field", path).put("code", "audit_language")
                            .put("draftQuote", quote).put("sourceStartSeconds", 0).put("sourceEndSeconds", 0)
                            .put("evidence", "程序表达检查：当前字段含编排标签，非新增视频事实判断。")
                            .put("instruction", "将编排说明改为原片支持的人物行动或实际处境；保留真实未决问题，不补后集结果，不用同义编排标签凑字数。");
                    review.put("passed", false);
                    if (table.equals("episodes")) for (JsonNode check : review.path("narrativeChecks")) {
                        if (check.path("field").asText().equals(field.getKey()) && check.path("status").asText().equals("supported"))
                            ((ObjectNode) check).put("status", "needs_revision").put("issueIndex", index)
                                    .put("evidence", check.path("evidence").asText() + " 程序另发现编排标签，须修订后复查。");
                    }
                }
            }
        }
    }
    private static String text(JsonNode value, String field) {
        if (!value.path(field).isTextual() || value.path(field).asText().isBlank())
            throw invalid("叙事检查" + field + "必须是非空文字");
        return value.path(field).asText();
    }
    private static BusinessException invalid(String message) { return new BusinessException(502, message); }
}
