package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.TreeMap;

final class OutlineCodexHashes {
    private static final ObjectMapper JSON = new ObjectMapper();
    private OutlineCodexHashes() { }
    static String runId(JsonNode request) {
        ArrayNode identity = JSON.createArrayNode().add(request.path("jobId").asText())
                .add(request.path("revision").asInt()).add(request.path("inputFingerprint").asText());
        return json(identity).substring(0, 32);
    }
    static String json(JsonNode value) { return bytes(canonical(value).toString().getBytes(StandardCharsets.UTF_8)); }
    static String bytes(byte[] value) { return HexFormat.of().formatHex(digest().digest(value)); }
    static String file(Path value) {
        MessageDigest hash = digest();
        try (var input = Files.newInputStream(value)) {
            byte[] buffer = new byte[1024 * 1024];
            int read;
            while ((read = input.read(buffer)) != -1) hash.update(buffer, 0, read);
            return HexFormat.of().formatHex(hash.digest());
        } catch (IOException failure) { throw new BusinessException(500, "Codex 输入原文件不可读取，原件已保留"); }
    }
    private static MessageDigest digest() {
        try { return MessageDigest.getInstance("SHA-256"); }
        catch (NoSuchAlgorithmException impossible) { throw new IllegalStateException(impossible); }
    }
    private static JsonNode canonical(JsonNode value) {
        if (value.isObject()) {
            ObjectNode result = JSON.createObjectNode();
            TreeMap<String, JsonNode> sorted = new TreeMap<>();
            value.fields().forEachRemaining(entry -> sorted.put(entry.getKey(), entry.getValue()));
            sorted.forEach((key, child) -> result.set(key, canonical(child)));
            return result;
        }
        if (value.isArray()) {
            ArrayNode result = JSON.createArrayNode();
            value.forEach(child -> result.add(canonical(child)));
            return result;
        }
        return value;
    }
}
