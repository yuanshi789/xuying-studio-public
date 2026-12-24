package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.TreeSet;

/** 原文规则与上游材料共同决定检查点；媒体文件和历史检查点不随规则升级删除。 */
public final class OutlineWorkflowCheckpoints {
    public static final String ORIGINAL_RULES_VERSION = "20260924-narrative-v1";
    public static final String GENERATION_RULES_VERSION = "20260928-story-v8";
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;

    private OutlineWorkflowCheckpoints() { }

    public static String key(String stage, JsonNode... materials) {
        ObjectNode identity = JSON.objectNode().put("rulesVersion", ORIGINAL_RULES_VERSION);
        ArrayNode inputs = identity.putArray("materials");
        for (JsonNode material : materials) inputs.add(canonical(material));
        // 128 位指纹为后续字数/质量阶段后缀留空间，数据库 step_key 上限为 100 字符。
        return stage + "-narrative-v1-" + fingerprint(identity.toString()).substring(0, 32);
    }

    public static String fingerprint(String value) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                    .digest(value.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException("SHA-256 is unavailable", impossible);
        }
    }

    private static JsonNode canonical(JsonNode value) {
        if (value == null || value.isNull()) return JSON.nullNode();
        if (value.isObject()) {
            ObjectNode sorted = JSON.objectNode();
            TreeSet<String> names = new TreeSet<>();
            value.fieldNames().forEachRemaining(names::add);
            for (String name : names) sorted.set(name, canonical(value.get(name)));
            return sorted;
        }
        if (value.isArray()) {
            ArrayNode array = JSON.arrayNode();
            value.forEach(item -> array.add(canonical(item)));
            return array;
        }
        return value.deepCopy();
    }
}
