package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CancellationException;

/** 正文局部编辑只更改明确原文区间；语义正确性仍由独立事实审核负责。 */
final class OutlineQualityTextEdits {
    static final String VERSION = "quality-text-edits-v2";
    private static final Set<String> TEXT_FIELDS = Set.of("summary", "synopsis", "content");
    private static final Set<String> ROOT_KEYS = Set.of("kind", "episode", "fields", "notes");
    private static final Set<String> EDIT_KEYS = Set.of("op", "issue", "old", "text");
    private static final Set<String> CHECKPOINT_KEYS = Set.of("kind", "version", "response", "draft");

    private OutlineQualityTextEdits() { }

    static JsonNode checkpoint(JsonNode response, int episode, JsonNode before, JsonNode review,
            Set<String> requested, int tolerance) {
        checkRunning();
        JsonNode draft = merge(response, episode, before, review, requested, tolerance);
        ObjectNode saved = ((ObjectNode) before).objectNode();
        saved.put("kind", "quality_edit_checkpoint").put("version", VERSION);
        saved.set("response", response.deepCopy());
        saved.set("draft", draft);
        return saved;
    }

    static JsonNode replay(JsonNode saved, int episode, JsonNode before, JsonNode review,
            Set<String> requested, int tolerance) {
        checkRunning();
        if (saved == null || !saved.isObject() || !keys(saved).equals(CHECKPOINT_KEYS)
                || !saved.path("kind").asText().equals("quality_edit_checkpoint")
                || !saved.path("version").asText().equals(VERSION))
            throw invalid("修正检查点不是当前局部编辑协议，不能作为本轮结果复用");
        JsonNode verified = merge(saved.path("response"), episode, before, review, requested, tolerance);
        if (!verified.equals(saved.path("draft")))
            throw invalid("修正检查点与原始编辑重新应用的结果不一致");
        return saved.deepCopy();
    }

    static JsonNode merge(JsonNode response, int episode, JsonNode before, JsonNode review,
            Set<String> requested, int tolerance) {
        checkRunning();
        if (response == null || !response.isObject() || !keys(response).equals(ROOT_KEYS)
                || !response.path("kind").isTextual() || !response.path("kind").asText().equals("quality_repair")
                || !response.path("episode").isIntegralNumber() || !response.path("episode").canConvertToInt()
                || response.path("episode").asInt() != episode || !response.path("fields").isObject()
                || !keys(response.path("fields")).equals(requested))
            throw invalid("局部修正必须精确对应本集及本次授权字段");
        OutlineQualityIssueGrounding.validate(review, before);
        ObjectNode resolved = response.deepCopy();
        ObjectNode fields = (ObjectNode) resolved.path("fields");
        JsonNode limits = OutlineWorkflowQuality.lengthConstraints(before, tolerance);
        List<String> lengthFailures = new ArrayList<>();
        for (String field : requested) {
            checkRunning();
            if (!TEXT_FIELDS.contains(field)) continue; // 核心表沿用原授权数组契约；不改变专用核心表审核链。
            JsonNode candidates = response.path("fields").path(field);
            JsonNode limit = limits.path(field);
            int expected = limit.path("withinRange").asBoolean() ? 1 : 2;
            if (!candidates.isArray() || candidates.size() != expected)
                throw invalid(field + "须返回" + expected + "组局部编辑候选，不能返回完整正文");
            String original = before.path("episodes").get(0).path(field).asText();
            String chosen = null;
            List<String> budgets = new ArrayList<>();
            // 每个候选均检查结构和授权，不能在前项通过后隐藏非法编辑。
            for (JsonNode candidate : candidates) {
                String text = apply(candidate, original, field, review, limit);
                long count = OutlineWorkflowLengthRepair.count(text);
                budgets.add(candidateBudget(candidate, count, limit));
                if (chosen == null && count >= limit.path("minimum").asLong()
                        && count <= limit.path("maximum").asLong()) chosen = text;
            }
            if (chosen == null) lengthFailures.add(field + "：原稿" + limit.path("actualCount").asLong()
                    + "字，目标" + limit.path("target").asLong() + "字，允许"
                    + limit.path("minimum").asLong() + "–" + limit.path("maximum").asLong()
                    + "字；达到目标需净变化" + signed(limit.path("target").asLong() - limit.path("actualCount").asLong())
                    + "字。候选按顺序为：" + String.join("；", budgets));
            else fields.put(field, chosen);
        }
        if (!lengthFailures.isEmpty()) throw invalid(String.join("\n", lengthFailures)
                + "\n原稿未被覆盖。所有候选仍相对同一份原稿定位，重算replace删改与insert之和；"
                + "依据证据向目标附近留余量，仅返回局部编辑，不得改成完整正文、自动凑字或放宽范围");
        checkRunning();
        return OutlineQualityPatch.validateLengths(OutlineQualityPatch.merge(resolved, episode, before, requested), requested, tolerance);
    }

    /** 只反馈计数，不把用户正文或模型片段复制进校验错误。 */
    private static String candidateBudget(JsonNode candidate, long count, JsonNode limit) {
        List<String> edits = new ArrayList<>();
        for (JsonNode edit : candidate.path("edits")) {
            long removed = edit.path("op").asText().equals("replace")
                    ? OutlineWorkflowLengthRepair.count(edit.path("old").asText()) : 0;
            long added = OutlineWorkflowLengthRepair.count(edit.path("text").asText());
            edits.add(edit.path("op").asText() + "(" + added + "-" + removed + "=" + signed(added - removed) + ")");
        }
        return "实际" + count + "字，净变化" + signed(count - limit.path("actualCount").asLong())
                + "字，距目标需" + signed(limit.path("target").asLong() - count)
                + "字，距下限差" + Math.max(0, limit.path("minimum").asLong() - count)
                + "字，超上限" + Math.max(0, count - limit.path("maximum").asLong())
                + "字，逐项净变化" + edits;
    }

    private static String signed(long value) { return value > 0 ? "+" + value : Long.toString(value); }

    private static String apply(JsonNode candidate, String original, String field, JsonNode review, JsonNode limit) {
        checkRunning();
        if (!candidate.isObject() || !keys(candidate).equals(Set.of("edits"))
                || !candidate.path("edits").isArray() || candidate.path("edits").size() > 24)
            throw invalid(field + "候选须为仅含edits数组的对象，最多24项；误报可返回空数组保留原文");
        List<Edit> edits = new ArrayList<>();
        for (JsonNode edit : candidate.path("edits")) {
            checkRunning();
            if (!edit.isObject() || !keys(edit).equals(EDIT_KEYS)
                    || !edit.path("op").isTextual() || !edit.path("old").isTextual()
                    || edit.path("old").asText().isBlank() || !edit.path("text").isTextual()
                    || !edit.path("issue").isIntegralNumber() || !edit.path("issue").canConvertToInt())
                throw invalid(field + "编辑须精确包含op、issue整数、old原文、text文字");
            String op = edit.path("op").asText();
            String old = edit.path("old").asText();
            String text = edit.path("text").asText();
            int index = original.indexOf(old);
            if (index < 0 || index != original.lastIndexOf(old))
                throw invalid(field + "编辑原文必须逐字存在且唯一，禁止猜测位置或批量替换相同片段");
            if (op.equals("replace") && old.equals(original))
                throw invalid(field + "局部编辑不得替换整个字段；质量问题必须定位到具体片段");
            int issueIndex = edit.path("issue").asInt();
            if (issueIndex == -1) {
                if (limit.path("withinRange").asBoolean()) throw invalid(field + "字数已合格，不能借字数名义改写");
                if (limit.path("missing").asLong() > 0 && op.equals("replace"))
                    throw invalid(field + "字数不足只允许插入已证实内容，不能重写或删除原事实");
                if (limit.path("excess").asLong() > 0 && (!op.equals("replace")
                        || OutlineWorkflowLengthRepair.count(text) >= OutlineWorkflowLengthRepair.count(old)))
                    throw invalid(field + "超字数编辑须局部精简且实际减少计数字数");
            } else {
                if (issueIndex < 0 || issueIndex >= review.path("issues").size())
                    throw invalid("编辑引用了不存在的本轮质量问题");
                JsonNode issue = review.path("issues").get(issueIndex);
                if (!issue.path("field").asText().equals(field))
                    throw invalid(field + "引用的issue=" + issueIndex + "属于其他字段，请按本轮issue索引表定位");
                boolean missing = issue.path("code").asText().equals("missing_development");
                if (missing ? op.equals("replace") : !op.equals("replace"))
                    throw invalid("遗漏问题只允许插入；其他问题须精确替换该问题定位的原句");
                if (!missing) {
                    String quote = issue.path("draftQuote").asText().strip();
                    int quoteStart = original.indexOf(quote);
                    if (quoteStart < 0 || quoteStart != original.lastIndexOf(quote)
                            || !quote.contains(old)
                            || quote.indexOf(old) != quote.lastIndexOf(old)
                            || index < quoteStart || index + old.length() > quoteStart + quote.length())
                        throw invalid("替换范围须为该问题唯一draftQuote内的唯一连续原文，不能扩展到相邻剧情");
                }
            }
            int start = index, end = index + old.length();
            if (op.equals("insert_before")) end = start;
            else if (op.equals("insert_after")) start = end;
            else if (!op.equals("replace")) throw invalid("未知局部编辑操作");
            if (start == end && text.isBlank()) throw invalid("插入内容不能为空");
            if (op.equals("replace") && text.equals(old)) throw invalid("无变化编辑请省略，误报使用空edits数组");
            edits.add(new Edit(start, end, text));
        }
        edits.sort(Comparator.comparingInt(Edit::start).thenComparingInt(Edit::end));
        for (int index = 1; index < edits.size(); index++) {
            Edit left = edits.get(index - 1), right = edits.get(index);
            if (right.start() < left.end() || right.start() == left.start()
                    || right.start() == left.end() && (left.start() == left.end() || right.start() == right.end()))
                throw invalid(field + "编辑位置重叠或插入锚点冲突；所有定位均以同一份原稿为准");
        }
        StringBuilder output = new StringBuilder(original);
        for (int index = edits.size() - 1; index >= 0; index--) {
            Edit edit = edits.get(index);
            output.replace(edit.start(), edit.end(), edit.text());
        }
        return output.toString();
    }

    private static Set<String> keys(JsonNode value) {
        Set<String> keys = new HashSet<>();
        value.fieldNames().forEachRemaining(keys::add);
        return keys;
    }

    private static void checkRunning() {
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("质量局部编辑已中断");
    }

    private static BusinessException invalid(String message) { return new BusinessException(502, message); }
    private record Edit(int start, int end, String text) { }
}
