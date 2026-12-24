package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/** 质量意见只授权对应字段；其余原稿、阶段元数据及已有备注由应用原样保留。 */
final class OutlineQualityPatch {
    private static final List<String> FIELD_ORDER = List.of("summary", "synopsis", "content", "events", "characters");
    private static final Set<String> RESPONSE_KEYS = Set.of("kind", "episode", "fields", "notes");
    private static final Set<String> EPISODE_FIELDS = Set.of("summary", "synopsis", "content");

    private OutlineQualityPatch() { }

    static Set<String> requestedFields(JsonNode review) {
        if (review == null || !review.isObject() || !review.path("issues").isArray())
            throw invalid("质量修正缺少已定位的字段问题");
        Set<String> requested = new HashSet<>();
        for (JsonNode issue : review.path("issues")) {
            JsonNode field = issue.path("field");
            if (!issue.isObject() || !field.isTextual() || !FIELD_ORDER.contains(field.asText()))
                throw invalid("质量问题包含未授权的修正字段");
            requested.add(field.asText());
        }
        LinkedHashSet<String> ordered = new LinkedHashSet<>();
        FIELD_ORDER.stream().filter(requested::contains).forEach(ordered::add);
        return Collections.unmodifiableSet(ordered);
    }

    static JsonNode merge(JsonNode response, int episode, JsonNode before, Set<String> requested) {
        validateRequested(requested);
        if (episode <= 0 || episode != episode(before) || response == null || !response.isObject()
                || !keys(response).equals(RESPONSE_KEYS) || !response.path("kind").isTextual()
                || !response.path("kind").asText().equals("quality_repair")
                || !response.path("episode").isIntegralNumber() || !response.path("episode").canConvertToInt()
                || response.path("episode").asInt() != episode || !response.path("fields").isObject()
                || !keys(response.path("fields")).equals(requested))
            throw invalid("质量修正必须精确对应本集及已授权字段，不能返回整稿或额外字段");
        requireNotes(before.path("notes"));
        requireNotes(response.path("notes"));
        ObjectNode merged = before.deepCopy();
        for (String field : requested) {
            JsonNode value = response.path("fields").get(field);
            requireField(field, value);
            target(merged, field).set(field, value.deepCopy());
        }
        Set<String> existing = new HashSet<>();
        merged.path("notes").forEach(note -> existing.add(note.asText()));
        ArrayNode notes = (ArrayNode) merged.get("notes");
        response.path("notes").forEach(note -> {
            if (existing.add(note.asText())) notes.add(note.asText());
        });
        new OutlineWorkflowDocuments().validateResult(merged, List.of(episode), "original");
        return merged;
    }

    static JsonNode validateCheckpoint(JsonNode saved, JsonNode before, Set<String> requested) {
        validateRequested(requested);
        int episode = episode(before);
        new OutlineWorkflowDocuments().validateResult(before, List.of(episode), "original");
        if (saved == null || !saved.isObject()) throw invalid("质量修正检查点不是完整原稿");
        new OutlineWorkflowDocuments().validateResult(saved, List.of(episode), "original");
        requireNotes(before.path("notes"));
        requireNotes(saved.path("notes"));
        JsonNode originalNotes = before.path("notes");
        JsonNode savedNotes = saved.path("notes");
        if (savedNotes.size() < originalNotes.size()) throw invalid("质量修正检查点删除了已有备注");
        Set<String> seen = new HashSet<>();
        for (int index = 0; index < originalNotes.size(); index++) {
            if (!originalNotes.get(index).equals(savedNotes.get(index)))
                throw invalid("质量修正检查点改变了已有备注或备注顺序");
            seen.add(originalNotes.get(index).asText());
        }
        for (int index = originalNotes.size(); index < savedNotes.size(); index++) {
            if (!seen.add(savedNotes.get(index).asText())) throw invalid("质量修正检查点重复追加了备注");
        }
        ObjectNode comparable = saved.deepCopy();
        for (String field : requested) {
            requireField(field, target(comparable, field).get(field));
            target(comparable, field).set(field, target((ObjectNode) before, field).get(field).deepCopy());
        }
        comparable.set("notes", originalNotes.deepCopy());
        if (!comparable.equals(before)) throw invalid("质量修正检查点改变了未授权的原稿字段或质量状态");
        return saved.deepCopy();
    }

    /** 修订稿需先通过实际字数验收；拒绝的响应由阶段运行器有限重试，不覆盖上一份稿件。 */
    static JsonNode validateLengths(JsonNode draft, Set<String> requested, int tolerance) {
        validateRequested(requested);
        JsonNode lengths = OutlineWorkflowQuality.lengthConstraints(draft, tolerance);
        StringBuilder feedback = new StringBuilder();
        for (String field : FIELD_ORDER) {
            if (!requested.contains(field) || !EPISODE_FIELDS.contains(field)) continue;
            JsonNode limit = lengths.path(field);
            if (limit.path("withinRange").asBoolean()) continue;
            if (!feedback.isEmpty()) feedback.append("；");
            feedback.append(field).append(" 实际").append(limit.path("actualCount").asLong())
                    .append("字，要求").append(limit.path("minimum").asLong()).append("–")
                    .append(limit.path("maximum").asLong()).append("字，目标")
                    .append(limit.path("target").asLong()).append("字");
        }
        if (!feedback.isEmpty()) throw invalid("修订稿字数未通过，响应未被接纳：" + feedback
                + "。仅使用现有证据重新组织完整授权字段，保留事实与因果；不补写剧情、不重复凑字。汉字、字母、数字计数，标点和空白不计。");
        return draft;
    }

    private static ObjectNode target(ObjectNode value, String field) {
        return EPISODE_FIELDS.contains(field) ? (ObjectNode) value.path("episodes").get(0) : value;
    }

    private static int episode(JsonNode before) {
        if (before == null || !before.isObject() || !before.path("kind").asText().equals("original")
                || !before.path("episodes").isArray() || before.path("episodes").size() != 1
                || !before.path("episodes").get(0).isObject())
            throw invalid("质量定向修正必须且只能处理一集原稿");
        JsonNode episode = before.path("episodes").get(0).path("episode");
        if (!episode.isIntegralNumber() || !episode.canConvertToInt() || episode.asInt() <= 0)
            throw invalid("质量定向修正的原稿集号无效");
        return episode.asInt();
    }

    private static void requireField(String field, JsonNode value) {
        if (value == null || (EPISODE_FIELDS.contains(field)
                ? !value.isTextual() || value.asText().isBlank() : !value.isArray()))
            throw invalid("质量修正字段必须是非空正文或核心表数组：" + field);
    }

    private static void requireNotes(JsonNode notes) {
        if (!notes.isArray()) throw invalid("质量修正备注必须是文字数组");
        for (JsonNode note : notes) if (!note.isTextual() || note.asText().isBlank())
            throw invalid("质量修正备注必须是非空文字");
    }

    private static void validateRequested(Set<String> requested) {
        if (requested == null) throw invalid("质量修正缺少授权字段");
        for (String field : requested) if (field == null || !FIELD_ORDER.contains(field))
            throw invalid("质量修正包含未授权字段");
    }

    private static Set<String> keys(JsonNode object) {
        Set<String> keys = new HashSet<>();
        object.fieldNames().forEachRemaining(keys::add);
        return keys;
    }

    private static BusinessException invalid(String message) { return new BusinessException(502, message); }
}
