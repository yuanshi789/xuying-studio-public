package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.time.Duration;
import java.time.Instant;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** Authenticated read-only proof for requests rejected before a runner execution existed. */
final class OutlineCodexPreflightRecovery {
    static final String VERSION = "preflight-recovery-v1";
    private static final int MAX_REJECTED_CHAIN = 16;
    private static final Set<String> SECRET_FIELDS = Set.of("workerToken", "previousWorkerToken",
            "apiKey", "authorization", "authToken");
    private static final Set<String> SOURCE_STATE_FIELDS = Set.of("runId", "jobId", "revision",
            "inputFingerprint", "kind", "status", "quiescent", "ownedProcessCount", "runtimeVersion",
            "runtimeFingerprint", "sourceManifestSHA256", "executionManifest", "pipelineProgress",
            "createdAt", "updatedAt", "modelCalls");
    private static final Set<String> EMPTY_PROGRESS_FIELDS = Set.of("kind", "title", "episodes",
            "events", "characters", "notes", "deliveryStage");

    private OutlineCodexPreflightRecovery() { }

    /** This only selects a stricter proof endpoint; absent public fields never prove safety. */
    static boolean requiresProof(OutlineJob job, JsonNode state) {
        JsonNode request = OutlineCodexRuntimeUpgrade.request(job);
        return state != null && state.isObject() && "stopped".equals(state.path("status").asText())
                && (state.path("runtimeFingerprint").isNull() || state.path("runtimeFingerprint").isMissingNode())
                && OutlineCodexHashes.runId(request).equals(state.path("runId").asText())
                && job.id().equals(state.path("jobId").asText())
                && request.path("revision").equals(state.path("revision"))
                && request.path("inputFingerprint").equals(state.path("inputFingerprint"));
    }

    static boolean isProof(JsonNode value) {
        return value != null && value.isObject() && VERSION.equals(value.path("version").asText());
    }

    static void verify(OutlineJob job, JsonNode value) {
        JsonNode request = OutlineCodexRuntimeUpgrade.request(job);
        check(isProof(value) && booleanIs(value, "readOnly", true)
                && booleanIs(value, "modelCallsStarted", false) && booleanIs(value, "resultsReused", false)
                && booleanIs(value, "sourceWasExecuted", true) && !containsSecret(value),
                "预检恢复缺少严格只读证明");
        check(job.id().equals(value.path("jobId").asText())
                && OutlineCodexHashes.runId(request).equals(value.path("rejectedRunId").asText())
                && request.path("revision").equals(value.path("rejectedRevision"))
                && request.path("inputFingerprint").equals(value.path("rejectedInputFingerprint")),
                "预检恢复的当前请求身份不匹配");
        ObjectNode base = baseInput(request.path("input"));
        check(OutlineCodexHashes.json(base).equals(value.path("inputContentFingerprint").asText())
                && configurationFingerprint(request).equals(value.path("configurationFingerprint").asText())
                && hash(value.path("normalizedConfigurationFingerprint"))
                && hash(value.path("sourceRequestHash")), "预检恢复改变了原件或实际运行配置");
        mediaBindings(base, value.path("sourceMediaBindings"));
        chain(job, request, base, value);

        JsonNode source = value.path("sourceState");
        check(source.isObject() && onlyFields(source, SOURCE_STATE_FIELDS)
                && "original".equals(source.path("kind").asText())
                && job.id().equals(source.path("jobId").asText())
                && value.path("sourceRunId").equals(source.path("runId"))
                && value.path("sourceRevision").equals(source.path("revision"))
                && value.path("sourceInputFingerprint").equals(source.path("inputFingerprint"))
                && request.path("expectedRuntimeFingerprint").equals(value.path("sourceRuntimeFingerprint"))
                && value.path("sourceRuntimeFingerprint").equals(source.path("runtimeFingerprint")),
                "预检恢复没有绑定认证原运行");
        if (value.path("sourceRevision").asInt(-1) == 0)
            check(value.path("sourceInputFingerprint").equals(value.path("inputContentFingerprint")),
                    "首次真实运行的原件指纹不匹配");
        OutlineCodexRuntimeUpgrade.terminalProof(request, source);
        check(value.path("sourceFirstStartedAt").equals(source.path("pipelineProgress").path("startedAt")),
                "预检恢复不能重置首次真实开始时间");
        double elapsed = number(value.path("sourceElapsedSeconds"));
        Instant started = instant(source.path("pipelineProgress").path("startedAt"));
        Instant created = instant(source.path("createdAt"));
        Instant updated = instant(source.path("updatedAt"));
        check(!created.isAfter(started) && !updated.isBefore(started), "原运行真实时间顺序无效");
        Duration interval = Duration.between(started, updated);
        double terminalElapsed = interval.getSeconds() + interval.getNano() / 1_000_000_000.0;
        double expected = Math.max(number(source.path("pipelineProgress").path("elapsedSeconds")), terminalElapsed);
        check(Math.abs(elapsed - expected) <= 0.000001,
                "预检恢复没有保留原运行的真实耗时");
        check(emptyProgressResult(job) && job.mapping() == null && job.fileUrl() == null,
                "已有成果的任务不能当作未执行的预检恢复");
    }

    /** The engine persists this exact zero-content progress envelope before any text exists. */
    private static boolean emptyProgressResult(OutlineJob job) {
        JsonNode result = job.result();
        if (result == null) return true;
        if (!result.isObject() || result.size() != EMPTY_PROGRESS_FIELDS.size()
                || !onlyFields(result, EMPTY_PROGRESS_FIELDS)
                || !result.path("kind").isTextual() || !job.kind().equals(result.path("kind").asText())
                || !result.path("title").isTextual() || !job.payload().path("title").equals(result.path("title"))
                || !result.path("deliveryStage").isTextual()
                || !"codex-processing".equals(result.path("deliveryStage").asText())) return false;
        for (String field : List.of("episodes", "events", "characters", "notes"))
            if (!result.path(field).isArray() || !result.path(field).isEmpty()) return false;
        return true;
    }

    static String configurationFingerprint(JsonNode request) {
        ObjectNode config = request.deepCopy();
        config.remove(List.of("workerToken", "previousWorkerToken", "revision", "input", "inputFingerprint"));
        return OutlineCodexHashes.json(config);
    }

    private static ObjectNode baseInput(JsonNode input) {
        check(input.isObject(), "预检恢复缺少原件输入");
        ObjectNode base = input.deepCopy();
        base.remove(List.of("resumeFromRunId", "previousInputFingerprint"));
        Set<String> fields = new HashSet<>();
        base.fieldNames().forEachRemaining(fields::add);
        check(fields.equals(Set.of("expectedEpisodes", "template", "videos")),
                "预检恢复只支持绑定原视频和原模板");
        return base;
    }

    private static void chain(OutlineJob job, JsonNode request, ObjectNode base, JsonNode proof) {
        JsonNode rows = proof.path("rejectedChain");
        check(rows.isArray() && !rows.isEmpty() && rows.size() <= MAX_REJECTED_CHAIN,
                "预检拒绝链缺失或超出恢复边界");
        int revision = request.path("revision").asInt();
        String run = OutlineCodexHashes.runId(request);
        String fingerprint = request.path("inputFingerprint").asText();
        Set<String> seen = new HashSet<>();
        Instant lastCreated = null;
        for (int index = 0; index < rows.size(); index++) {
            JsonNode item = rows.get(index);
            check(item.isObject() && job.id().equals(item.path("jobId").asText())
                    && integral(item.path("revision"), revision) && run.equals(item.path("runId").asText())
                    && fingerprint.equals(item.path("inputFingerprint").asText()) && seen.add(run)
                    && "stopped".equals(item.path("status").asText())
                    && booleanIs(item, "preflightOnly", true) && booleanIs(item, "tombstone", true)
                    && booleanIs(item, "quiescent", true) && booleanIs(item, "hasRequestFile", false)
                    && booleanIs(item, "executionIdPresent", false) && booleanIs(item, "hasResult", false)
                    && integral(item.path("sessionCount"), 0) && integral(item.path("ownedProcessCount"), 0)
                    && integral(item.path("modelCalls"), 0), "预检拒绝链存在真实执行或身份不匹配");
            Instant created = instant(item.path("createdAt"));
            Instant updated = instant(item.path("updatedAt"));
            check(!updated.isBefore(created), "预检拒绝链终止时间早于创建时间");
            check(lastCreated == null || !created.isAfter(lastCreated), "预检拒绝链时间顺序无效");
            lastCreated = created;
            String previous = item.path("inputResumeFromRunId").asText();
            String previousFingerprint = item.path("previousInputFingerprint").asText();
            check(previous.matches("[a-f0-9]{32}") && previousFingerprint.matches("[a-f0-9]{64}")
                    && revision > 0, "预检拒绝链缺少认证前驱");
            if (index == 0) check(previous.equals(request.path("input").path("resumeFromRunId").asText())
                    && previousFingerprint.equals(request.path("input").path("previousInputFingerprint").asText()),
                    "预检拒绝链与已保存恢复引用不一致");
            ObjectNode input = base.deepCopy().put("resumeFromRunId", previous)
                    .put("previousInputFingerprint", previousFingerprint);
            check(OutlineCodexHashes.json(input).equals(fingerprint), "预检拒绝链不能重建原输入指纹");
            revision--;
            ObjectNode identity = request.deepCopy();
            identity.put("revision", revision).put("inputFingerprint", previousFingerprint);
            check(OutlineCodexHashes.runId(identity).equals(previous), "预检拒绝链修订不连续");
            run = previous;
            fingerprint = previousFingerprint;
        }
        check(run.equals(proof.path("sourceRunId").asText())
                && integral(proof.path("sourceRevision"), revision)
                && fingerprint.equals(proof.path("sourceInputFingerprint").asText()),
                "预检拒绝链没有到达认证真实原运行");
        check(lastCreated != null && !lastCreated.isBefore(instant(proof.path("sourceState").path("updatedAt"))),
                "预检拒绝链早于真实来源终止时间");
    }

    private static void mediaBindings(ObjectNode base, JsonNode bindings) {
        JsonNode videos = base.path("videos");
        check(videos.isArray() && !videos.isEmpty() && bindings.isArray()
                && bindings.size() == videos.size() + 1, "预检恢复媒体核验不完整");
        Set<Integer> episodes = new HashSet<>();
        for (int index = 0; index < bindings.size(); index++) {
            JsonNode binding = bindings.get(index);
            JsonNode source = index == 0 ? base.path("template") : videos.get(index - 1);
            check(binding.isObject() && source.isObject() && booleanIs(binding, "verified", true)
                    && (index == 0 ? "template" : "video").equals(binding.path("kind").asText())
                    && source.path("path").isTextual() && !source.path("path").asText().isBlank()
                    && source.path("path").equals(binding.path("path"))
                    && hash(source.path("sha256")) && source.path("sha256").equals(binding.path("sha256")),
                    "预检恢复原文件路径或SHA不匹配");
            if (index > 0) check(source.path("episode").isIntegralNumber()
                    && source.path("episode").canConvertToInt() && source.path("episode").asInt() > 0
                    && source.path("episode").equals(binding.path("episode"))
                    && episodes.add(source.path("episode").asInt()), "预检恢复视频集数重复或不匹配");
        }
        JsonNode expected = base.path("expectedEpisodes");
        check(expected.isArray() && expected.size() == videos.size(), "预检恢复集数不完整");
        for (int index = 0; index < expected.size(); index++)
            check(expected.get(index).isIntegralNumber()
                    && expected.get(index).equals(videos.get(index).path("episode")), "预检恢复视频顺序改变");
    }

    static double elapsedIncrement(OutlineJob job, JsonNode proof) {
        String sourceRunId = proof.path("sourceRunId").asText();
        JsonNode history = job.payload().path(OutlineCodexRuntimeUpgrade.HISTORY);
        if (history.isArray()) for (JsonNode entry : history) {
            String elapsedRunId = entry.path("executionElapsedRunId").asText(entry.path("priorRunId").asText());
            if (sourceRunId.equals(elapsedRunId)) return 0;
        }
        return number(proof.path("sourceElapsedSeconds"));
    }

    static ObjectNode publicProof(JsonNode proof) {
        ObjectNode safe = (ObjectNode) proof.deepCopy();
        safe.retain(List.of("version", "jobId", "readOnly", "rejectedRunId", "rejectedRevision",
                "rejectedInputFingerprint", "inputContentFingerprint", "configurationFingerprint",
                "normalizedConfigurationFingerprint", "rejectedChain", "sourceRunId", "sourceRevision",
                "sourceInputFingerprint", "sourceRuntimeFingerprint", "sourceRequestHash", "sourceState",
                "sourceWasExecuted", "sourceMediaBindings", "sourceFirstStartedAt", "sourceElapsedSeconds",
                "modelCallsStarted", "resultsReused"));
        return safe;
    }

    private static boolean containsSecret(JsonNode value) {
        if (value.isObject()) {
            var fields = value.fields();
            while (fields.hasNext()) {
                var field = fields.next();
                if (SECRET_FIELDS.contains(field.getKey()) || containsSecret(field.getValue())) return true;
            }
        } else if (value.isArray()) for (JsonNode item : value) if (containsSecret(item)) return true;
        return false;
    }

    private static boolean onlyFields(JsonNode value, Set<String> allowed) {
        var names = value.fieldNames();
        while (names.hasNext()) if (!allowed.contains(names.next())) return false;
        return true;
    }

    private static boolean hash(JsonNode value) { return value.isTextual() && value.asText().matches("[a-f0-9]{64}"); }
    private static boolean integral(JsonNode value, int expected) {
        return value.isIntegralNumber() && value.canConvertToInt() && value.asInt(-1) == expected;
    }
    private static boolean booleanIs(JsonNode value, String field, boolean expected) {
        return value.path(field).isBoolean() && value.path(field).asBoolean() == expected;
    }
    private static double number(JsonNode value) {
        check(value.isNumber() && Double.isFinite(value.asDouble()) && value.asDouble() >= 0, "预检恢复耗时无效");
        return value.asDouble();
    }
    private static Instant instant(JsonNode value) {
        check(value.isTextual(), "预检恢复真实时间缺失");
        try { return Instant.parse(value.asText()); }
        catch (RuntimeException invalid) { throw new BusinessException(409, "预检恢复真实时间无效"); }
    }
    private static void check(boolean valid, String message) { if (!valid) throw new BusinessException(409, message); }
}
