package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.concurrent.CancellationException;

/** 只读核验已完成的局部编辑能否从可信前稿得到收据稿。旧收据不含当轮审校意见，不能据此授权新编辑。 */
final class OutlineProjectVideoEditCheck {
    private OutlineProjectVideoEditCheck() { }

    static boolean reproduces(JsonNode receipt, ObjectNode before, int episode, int tolerance) {
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("分集稿恢复已中断");
        if (receipt == null || !receipt.isObject() || receipt.size() != 4
                || !"quality_edit_checkpoint".equals(receipt.path("kind").asText())
                || !OutlineQualityTextEdits.VERSION.equals(receipt.path("version").asText())
                || !receipt.path("draft").isObject() || !receipt.path("response").isObject()) return false;
        ObjectNode response = (ObjectNode) receipt.path("response");
        JsonNode number = response.path("episode");
        if (!"quality_repair".equals(response.path("kind").asText()) || !number.isIntegralNumber()
                || !number.canConvertToInt() || number.intValue() != episode
                || !response.path("fields").isObject() || response.path("fields").isEmpty()) return false;

        ObjectNode resolved = response.deepCopy();
        ObjectNode fields = (ObjectNode) resolved.get("fields");
        var requested = new HashSet<String>();
        fields.fieldNames().forEachRemaining(requested::add);
        JsonNode limits = OutlineWorkflowQuality.lengthConstraints(before, tolerance);
        for (String field : List.of("summary", "synopsis", "content")) {
            if (!fields.has(field)) continue;
            String original = before.path("episodes").path(0).path(field).asText();
            String chosen = resolve(original, fields.get(field), limits.path(field));
            if (chosen == null) return false;
            fields.put(field, chosen);
        }
        // 复用正式合并契约，同时比较备注、核心表以及所有未编辑字段。绝不把编辑指令写回阶段稿。
        try {
            JsonNode merged = OutlineQualityPatch.merge(resolved, episode, before, requested);
            return merged.equals(receipt.get("draft"));
        } catch (BusinessException mismatch) {
            return false;
        }
    }

    private static String resolve(String original, JsonNode candidates, JsonNode limit) {
        int count = limit.path("withinRange").asBoolean() ? 1 : 2;
        if (!candidates.isArray() || candidates.size() != count) return null;
        String selected = null;
        for (JsonNode candidate : candidates) {
            if (!candidate.isObject() || candidate.size() != 1 || !candidate.path("edits").isArray()
                    || candidate.path("edits").size() > 24) return null;
            String text = apply(original, candidate.path("edits"), limit);
            if (text == null) return null;
            long length = OutlineWorkflowLengthRepair.count(text);
            if (selected == null && length >= limit.path("minimum").asLong()
                    && length <= limit.path("maximum").asLong()) selected = text;
        }
        return selected;
    }

    private static String apply(String original, JsonNode edits, JsonNode limit) {
        var spans = new ArrayList<Span>();
        for (JsonNode edit : edits) {
            JsonNode issue = edit.path("issue");
            if (!edit.isObject() || edit.size() != 4 || !issue.isIntegralNumber() || !issue.canConvertToInt()
                    || issue.intValue() < -1 || !edit.path("op").isTextual() || !edit.path("old").isTextual()
                    || !edit.path("text").isTextual()) return null;
            String old = edit.get("old").textValue(), text = edit.get("text").textValue();
            int start = original.indexOf(old), end = start + old.length();
            if (old.isBlank() || start < 0 || start != original.lastIndexOf(old)) return null;
            switch (edit.get("op").textValue()) {
                case "replace" -> {
                    if (old.equals(original) || old.equals(text)) return null;
                    if (issue.intValue() == -1 && (limit.path("excess").asLong() == 0
                            || OutlineWorkflowLengthRepair.count(text) >= OutlineWorkflowLengthRepair.count(old))) return null;
                }
                case "insert_before" -> end = start;
                case "insert_after" -> start = end;
                default -> { return null; }
            }
            if (start == end && (text.isBlank() || issue.intValue() == -1 && limit.path("missing").asLong() == 0)) return null;
            spans.add(new Span(start, end, text));
        }
        // 所有位置相对同一份前稿计算；倒序套用才能保持偏移和插入边界。
        spans.sort(Comparator.comparingInt(Span::start).reversed());
        StringBuilder result = new StringBuilder(original);
        Span next = null;
        for (Span span : spans) {
            if (next != null && (span.end() > next.start() || span.end() == next.start()
                    && (span.start() == span.end() || next.start() == next.end()))) return null;
            result.replace(span.start(), span.end(), span.text());
            next = span;
        }
        return result.toString();
    }

    private record Span(int start, int end, String text) { }
}
