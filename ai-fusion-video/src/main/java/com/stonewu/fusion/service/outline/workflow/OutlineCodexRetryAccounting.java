package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.time.Instant;
import java.util.List;

/** Account only authenticated terminal runs; ordinary retries never change the frozen workflow. */
final class OutlineCodexRetryAccounting {
    static final String HISTORY = "codexRetryElapsedHistory";
    private static final List<String> PROOF_FIELDS = List.of("runId", "jobId", "revision", "inputFingerprint",
            "kind", "status", "progress", "issues", "quiescent", "ownedProcessCount", "runtimeVersion",
            "runtimeFingerprint", "sourceManifestSHA256", "executionManifest", "pipelineProgress",
            "createdAt", "updatedAt", "modelCalls");

    private OutlineCodexRetryAccounting() { }

    static JsonNode request(OutlineJob job) {
        check(OutlineCodexClient.enabled(job) && List.of("failed", "needs_review", "stopped").contains(job.status())
                && job.workerToken() == null, "重试前必须终止运行并释放后台租约");
        JsonNode payload = job.payload();
        JsonNode request = payload.path("codexExecution").path("request");
        check(request.isObject(), "重试缺少已保存运行请求");
        OutlineCodexNativeVideoProfile.verifyPersistedRequest(payload, job.kind(), request);
        check(job.id().equals(request.path("jobId").asText())
                && request.path("revision").isIntegralNumber() && request.path("revision").canConvertToInt()
                && request.path("revision").asInt(-1) >= 0
                && payload.path("codexRevision").equals(request.path("revision"))
                && payload.path("title").equals(request.path("title"))
                && payload.path("tolerancePercent").equals(request.path("tolerancePercent"))
                && payload.path("codexModel").equals(request.path("model"))
                && payload.path("codexEffort").equals(request.path("effort"))
                && payload.path("codexConfigVersion").equals(request.path("configVersion"))
                && (!"original".equals(job.kind())
                    || payload.path("expectedEpisodes").equals(request.path("input").path("expectedEpisodes")))
                && request.path("input").isObject() && hash(request.path("inputFingerprint"))
                && OutlineCodexHashes.json(request.path("input")).equals(request.path("inputFingerprint").asText()),
                "重试请求输入、配置或修订号不匹配");
        check(OutlineCodexHashes.runId(request).equals(payload.path("codexExecution").path("runId").asText()),
                "重试运行标识与保存请求不匹配");
        return request;
    }

    static String runId(OutlineJob job) { return OutlineCodexHashes.runId(request(job)); }

    /** Bind either source-only input or a historical runner's explicit resume chain without dropping identity fields. */
    static JsonNode missingPredecessorRequest(OutlineJob job) {
        JsonNode request = request(job);
        JsonNode payload = job.payload();
        JsonNode previous = payload.get("codexResumeFromRunId");
        if (previous == null) return null;
        check(previous.isTextual() && previous.asText().matches("[a-f0-9]{32}"), "重试前驱运行标识无效");
        if (accounted(payload, previous.asText())) return null;
        JsonNode fingerprint = payload.path("codexPreviousInputFingerprint");
        String profile = payload.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD).path("id").asText();
        check(List.of(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE,
                OutlineCodexNativeVideoProfile.GEMINI_ID_FLOW_PROFILE,
                OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE,
                OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE).contains(profile)
                && request.path("revision").asInt() > 0 && hash(fingerprint),
                "未记账前驱不能严格绑定相同原件输入");
        ObjectNode prior = request.deepCopy();
        prior.put("revision", request.path("revision").asInt() - 1);
        JsonNode input = request.path("input");
        boolean lineage = input.has("resumeFromRunId") || input.has("previousInputFingerprint");
        if (lineage) {
            check(previous.equals(input.path("resumeFromRunId"))
                    && fingerprint.equals(input.path("previousInputFingerprint")), "当前请求恢复链与已保存前驱不同");
            prior.set("input", historicalPredecessorInput(payload, request, prior.path("revision").asInt()));
            prior.put("inputFingerprint", OutlineCodexHashes.json(prior.path("input")));
        }
        check(fingerprint.equals(prior.path("inputFingerprint")), "重建前驱原输入指纹不匹配");
        check(previous.asText().equals(OutlineCodexHashes.runId(prior)), "未记账前驱的修订不连续");
        return prior;
    }

    private static ObjectNode historicalPredecessorInput(JsonNode payload, JsonNode current, int revision) {
        JsonNode history = payload.path(OutlineCodexRuntimeUpgrade.HISTORY);
        check(history.isArray(), "恢复链缺少认证升级历史，不能猜测前驱输入");
        JsonNode anchor = null;
        for (JsonNode entry : history) if (entry.path("nextRevision").isIntegralNumber()
                && entry.path("nextRevision").canConvertToInt() && entry.path("nextRevision").asInt(-1) == revision) {
            check(anchor == null, "恢复链升级历史存在重复修订");
            anchor = entry;
        }
        check(anchor != null && revision > 0, "恢复链找不到前驱请求的认证创建记录");
        JsonNode old = anchor.path("priorExecution").path("request");
        check(old.isObject() && old.path("input").isObject() && hash(old.path("inputFingerprint"))
                && OutlineCodexHashes.json(old.path("input")).equals(old.path("inputFingerprint").asText())
                && old.path("revision").isIntegralNumber() && old.path("revision").canConvertToInt()
                && old.path("revision").asInt(-1) == revision - 1
                && old.path("revision").equals(anchor.path("priorRevision"))
                && old.path("inputFingerprint").equals(anchor.path("priorInputFingerprint"))
                && old.path("jobId").equals(current.path("jobId")) && old.path("kind").equals(current.path("kind")),
                "恢复链历史请求身份、修订或完整输入SHA不匹配");
        String oldRunId = OutlineCodexHashes.runId(old);
        check(oldRunId.equals(anchor.path("priorRunId").asText())
                && oldRunId.equals(anchor.path("priorExecution").path("runId").asText())
                && old.path("expectedRuntimeFingerprint").equals(anchor.path("fromRuntimeFingerprint"))
                && current.path("expectedRuntimeFingerprint").equals(anchor.path("toRuntimeFingerprint")),
                "恢复链历史运行或代码升级绑定不匹配");
        OutlineCodexNativeVideoProfile.requestRoute(old);
        check(configuration(old).equals(configuration(current)), "恢复链历史模型或执行配置发生变化");
        ObjectNode base = sourceInput(current.path("input"));
        check(base.equals(sourceInput(old.path("input"))), "恢复链原视频、模板或来源内容发生变化");
        proof(old, anchor.path("quiescentProof"));
        roles(old, anchor.path("quiescentProof"));
        return base.put("resumeFromRunId", oldRunId).put("previousInputFingerprint", old.path("inputFingerprint").asText());
    }

    private static ObjectNode sourceInput(JsonNode input) {
        check(input.isObject(), "恢复链原件输入缺失");
        ObjectNode source = input.deepCopy();
        source.remove(List.of("resumeFromRunId", "previousInputFingerprint"));
        return source;
    }

    private static ObjectNode configuration(JsonNode request) {
        ObjectNode configuration = request.deepCopy();
        configuration.remove(List.of("revision", "input", "inputFingerprint", "workerToken", "previousWorkerToken",
                "expectedRuntimeFingerprint"));
        return configuration;
    }

    static void verify(OutlineJob job, JsonNode current, JsonNode previous) {
        JsonNode request = request(job);
        proof(request, current);
        JsonNode predecessor = missingPredecessorRequest(job);
        check((predecessor == null) == (previous == null), "重试前驱记账证明缺失或多余");
        if (predecessor != null) {
            proof(predecessor, previous);
            check(current.path("sourceManifestSHA256").equals(previous.path("sourceManifestSHA256")),
                    "前驱执行器清单与当前运行不同");
            roles(request, current);
            roles(predecessor, previous);
            check(!instant(previous.path("pipelineProgress").path("startedAt"))
                    .isAfter(instant(current.path("pipelineProgress").path("startedAt"))), "前驱运行开始时间顺序无效");
        }
    }

    private static void proof(JsonNode request, JsonNode state) {
        check(state != null && state.isObject() && OutlineCodexHashes.runId(request).equals(state.path("runId").asText())
                && request.path("jobId").equals(state.path("jobId"))
                && request.path("revision").equals(state.path("revision"))
                && request.path("inputFingerprint").equals(state.path("inputFingerprint"))
                && request.path("kind").equals(state.path("kind")) && hash(state.path("sourceManifestSHA256")),
                "重试真实运行证明身份或清单不匹配");
        OutlineCodexRuntimeUpgrade.terminalProof(request, state);
        check(!state.path("pipelineProgress").has("currentRunElapsedSeconds"), "不能将公开累计耗时作为单次运行耗时");
    }

    private static void roles(JsonNode request, JsonNode state) {
        List<String> names = "original".equals(request.path("kind").asText())
                ? List.of("videoReader", "outlineWriter", "coreWriter") : List.of("outlineWriter", "coreWriter");
        for (String name : names) {
            JsonNode role = state.path("executionManifest").path("roles").path(name);
            JsonNode model = request.path(name.equals("videoReader") ? "nativeSourceModel" : "model");
            JsonNode effort = request.path(name.equals("videoReader") ? "nativeSourceEffort" : "effort");
            check(model.equals(role.path("model")) && effort.equals(role.path("requestedEffort"))
                    && effort.equals(role.path("effectiveEffort")), "前驱实际模型角色与冻结配置不一致");
        }
    }

    static ObjectNode payload(OutlineJob job, JsonNode current, JsonNode previous, Instant now) {
        verify(job, current, previous);
        ObjectNode payload = job.payload().deepCopy();
        number(payload.has("codexRuntimeElapsedBeforeSeconds") ? payload.get("codexRuntimeElapsedBeforeSeconds")
                : payload.numberNode(0));
        JsonNode predecessor = missingPredecessorRequest(job);
        if (predecessor != null) record(payload, job, predecessor, previous, now, true);
        record(payload, job, request(job), current, now, false);
        return payload;
    }

    /** Automatic review uses the already identity-bound state persisted by the engine, with the same strict gate. */
    static ObjectNode automaticPayload(OutlineJob job, Instant now) {
        return payload(job, job.payload().path("codexExecution").path("lastState"), null, now);
    }

    /** Upgrade counts the current run in its own ledger; this repairs only a proven missing predecessor. */
    static ObjectNode beforeUpgrade(OutlineJob job, JsonNode current, JsonNode previous, Instant now) {
        JsonNode predecessor = missingPredecessorRequest(job);
        if (predecessor == null) {
            check(previous == null, "升级前驱证明多余");
            return job.payload().deepCopy();
        }
        verify(job, current, previous);
        ObjectNode payload = job.payload().deepCopy();
        record(payload, job, predecessor, previous, now, true);
        return payload;
    }

    private static void record(ObjectNode payload, OutlineJob job, JsonNode request, JsonNode proof,
            Instant now, boolean recovered) {
        String runId = proof.path("runId").asText();
        if (accounted(payload, runId)) return;
        double elapsed = number(proof.path("pipelineProgress").path("elapsedSeconds"));
        double before = payload.has("codexRuntimeElapsedBeforeSeconds")
                ? number(payload.get("codexRuntimeElapsedBeforeSeconds")) : 0;
        check(Double.isFinite(before + elapsed), "重试累计耗时溢出");
        Instant started = instant(proof.path("pipelineProgress").path("startedAt"));
        check(!started.isAfter(now), "真实运行开始时间晚于记账时间");
        if (payload.has("codexFirstStartedAt"))
            check(!instant(payload.get("codexFirstStartedAt")).isAfter(started), "首次真实开始时间不能重置");
        else payload.put("codexFirstStartedAt", started.toString());
        ArrayNode history = payload.has(HISTORY) ? (ArrayNode) payload.get(HISTORY) : payload.putArray(HISTORY);
        ObjectNode entry = history.addObject().put("version", "authenticated-retry-accounting-v1")
                .put("accountedAt", now.toString()).put("runId", runId).put("revision", request.path("revision").asInt())
                .put("inputFingerprint", request.path("inputFingerprint").asText())
                .put("runtimeFingerprint", request.path("expectedRuntimeFingerprint").asText())
                .put("elapsedSeconds", elapsed).put("elapsedBeforeNextRunSeconds", before + elapsed)
                .put("recoveredPredecessor", recovered).put("priorStatus", proof.path("status").asText());
        entry.set("quiescentProof", publicProof(proof));
        ObjectNode safeRequest = request.deepCopy();
        safeRequest.remove(List.of("workerToken", "previousWorkerToken"));
        entry.set("request", safeRequest);
        if (!recovered) {
            entry.put("priorError", job.error()).put("priorProgress", job.progress());
            entry.set("priorResult", job.result() == null ? payload.nullNode() : job.result().deepCopy());
            entry.set("priorMapping", job.mapping() == null ? payload.nullNode() : job.mapping().deepCopy());
            entry.put("priorFileUrl", job.fileUrl());
        }
        payload.put("codexRuntimeElapsedBeforeSeconds", before + elapsed);
    }

    static boolean accounted(JsonNode payload, String runId) {
        JsonNode retries = payload.get(HISTORY);
        check(retries == null || retries.isArray(), "重试计时历史无效");
        if (retries != null) for (JsonNode entry : retries)
            if (runId.equals(entry.path("runId").asText())) {
                number(entry.path("elapsedSeconds"));
                return true;
            }
        JsonNode upgrades = payload.get(OutlineCodexRuntimeUpgrade.HISTORY);
        check(upgrades == null || upgrades.isArray(), "升级计时历史无效");
        if (upgrades != null) for (JsonNode entry : upgrades)
            if (runId.equals(entry.path("executionElapsedRunId").asText(entry.path("priorRunId").asText()))) {
                number(entry.path("priorElapsedSeconds"));
                return true;
            }
        return false;
    }

    private static ObjectNode publicProof(JsonNode proof) {
        ObjectNode safe = ((ObjectNode) proof).objectNode();
        for (String field : PROOF_FIELDS) if (proof.has(field)) safe.set(field, proof.get(field).deepCopy());
        return safe;
    }

    private static boolean hash(JsonNode value) { return value.isTextual() && value.asText().matches("[a-f0-9]{64}"); }
    private static double number(JsonNode value) {
        check(value.isNumber() && Double.isFinite(value.asDouble()) && value.asDouble() >= 0, "重试真实耗时无效");
        return value.asDouble();
    }
    private static Instant instant(JsonNode value) {
        check(value.isTextual(), "重试真实时间缺失");
        try { return Instant.parse(value.asText()); }
        catch (RuntimeException invalid) { throw new BusinessException(409, "重试真实时间无效"); }
    }
    private static void check(boolean valid, String message) { if (!valid) throw new BusinessException(409, message); }
}
