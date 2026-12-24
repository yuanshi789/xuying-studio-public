package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.Locale;
import java.util.List;
import java.util.Set;

/**
 * Classifies terminal failures that can safely resume a persisted Codex run.
 *
 * <p>This deliberately uses a positive allow-list. A failed task is never
 * retried merely because it is old: the native request, its terminal state,
 * and a quiescent runner must all still be present. Content policy, identity,
 * input, budget and authentication errors stay terminal.</p>
 */
final class OutlineAutomaticFailureRecovery {
    static final int MAX_RETRIES = 3;
    private static final String VERSION = "failed-run-v1";

    private OutlineAutomaticFailureRecovery() { }

    static boolean eligible(OutlineJob job) {
        if (job == null || !"failed".equals(job.status()) || !OutlineCodexClient.enabled(job)
                || !OutlineCodexNativeVideoProfile.isRunnableNative(job.payload())) return false;
        JsonNode execution = job.payload().path("codexExecution");
        JsonNode request = execution.path("request");
        JsonNode state = execution.path("lastState");
        if (!terminalMatches(request, state)) return false;
        if (!"failed".equals(state.path("status").asText())
                && !execution.path("failureCleanupObserved").asBoolean(false)) return false;
        return retryable(job.error());
    }

    static boolean terminalMatches(JsonNode request, JsonNode state) {
        if (request == null || !request.isObject() || state == null || !state.isObject()
                || !state.path("quiescent").isBoolean() || !state.path("quiescent").asBoolean()
                || !state.path("ownedProcessCount").isIntegralNumber() || !state.path("ownedProcessCount").canConvertToInt()
                || state.path("ownedProcessCount").asInt(-1) != 0
                || !Set.of("failed", "stopped", "completed", "needs_review").contains(state.path("status").asText())) return false;
        for (String field : List.of("jobId", "revision", "inputFingerprint"))
            if (!request.hasNonNull(field) || !request.path(field).equals(state.path(field))) return false;
        if (!OutlineCodexHashes.runId(request).equals(state.path("runId").asText())) return false;
        return request.path("expectedRuntimeFingerprint").asText().matches("[a-f0-9]{64}")
                && request.path("expectedRuntimeFingerprint").equals(state.path("runtimeFingerprint"))
                && request.path("configVersion").equals(state.path("runtimeVersion"));
    }

    /**
     * Failure cleanup observes the runner that actually stopped.  A failed
     * request may have been started by an older native image, so its runtime
     * fingerprint is intentionally not part of this predicate.  The strict
     * fingerprint contract above remains the gate for automatic retry and
     * delivery recovery.
     */
    static boolean failureCleanupMatches(JsonNode request, JsonNode state) {
        if (request == null || !request.isObject() || state == null || !state.isObject()
                || !state.path("quiescent").isBoolean() || !state.path("quiescent").asBoolean()
                || !state.path("ownedProcessCount").isIntegralNumber()
                || !state.path("ownedProcessCount").canConvertToInt()
                || state.path("ownedProcessCount").asInt(-1) != 0
                || !Set.of("failed", "stopped", "completed", "needs_review").contains(state.path("status").asText())) return false;
        for (String field : List.of("jobId", "revision", "inputFingerprint"))
            if (!request.hasNonNull(field) || !request.path(field).equals(state.path(field))) return false;
        return OutlineCodexHashes.runId(request).equals(state.path("runId").asText());
    }

    static ObjectNode observedExecution(JsonNode execution, JsonNode state) {
        if (!terminalMatches(execution.path("request"), state))
            throw new IllegalArgumentException("执行器终态证明无效");
        ObjectNode observed = (ObjectNode) execution.deepCopy();
        observed.set("lastState", OutlineCodexEngine.meaningfulState(state));
        observed.put("runId", state.path("runId").asText()).put("failureCleanupObserved", true);
        return observed;
    }

    static ObjectNode observedFailureCleanup(JsonNode execution, JsonNode state) {
        if (!failureCleanupMatches(execution.path("request"), state))
            throw new IllegalArgumentException("失败收尾终态证明无效");
        ObjectNode observed = (ObjectNode) execution.deepCopy();
        observed.set("lastState", OutlineCodexEngine.meaningfulState(state));
        observed.put("runId", state.path("runId").asText()).put("failureCleanupObserved", true);
        return observed;
    }

    static boolean retryable(String error) {
        if (error == null || error.isBlank()) return false;
        String value = error.toLowerCase(Locale.ROOT);
        // Never turn an explicit safety or identity decision into an endless
        // loop. These errors require a changed input, provider or user action.
        String[] permanent = {
                "自动恢复未授权", "provider_content_blocked", "prohibited_content", "blocklist", "image_safety", "spii",
                "内容拦截", "安全策略", "敏感内容", "invalid api key", "invalid_api_key", "unauthorized",
                "forbidden", "permission denied", "权限", "鉴权", "认证", "输入指纹", "输入不一致",
                "原件", "超出模型调用", "总任务预算", "总调用预算", "模型调用次数", "http 401", "http 403", "用户停止", "已停止", "执行已中断",
                "模型或大纲技能配置已变更", "源文件不存在", "文件不存在", "无法读取原文件"
        };
        for (String token : permanent) if (value.contains(token)) return false;
        boolean stageTransportTimeout = value.contains("turn_timeout") && value.contains("阶段")
                && (value.contains("remotedisconnected") || value.contains("streaming request failed")
                    || value.contains("连接失败") || value.contains("connection reset") || value.contains("0响应"));
        if (value.contains("预算") && !stageTransportTimeout) return false;
        // Only explicitly transient transport/provider responses enter this
        // queue. A generic business validation error must remain visible.
        String[] transientTokens = {
                "http 408", "http 429", "http 500", "http 502", "http 503", "http 504",
                "status 408", "status 429", "status 500", "status 502", "status 503", "status 504",
                "暂时不可达", "连接超时", "连接失败", "模型请求超时", "model request timeout",
                "streaming request failed", "remotedisconnected", "connection reset",
                "turn_timeout", "timeout", "timed out", "service unavailable"
        };
        for (String token : transientTokens) if (value.contains(token)) return true;
        return false;
    }

    static int attempts(JsonNode payload) {
        int value = payload.path("automaticFailureRecovery").path("attempts").asInt(0);
        return Math.max(0, value);
    }

    static Instant nextAttemptAt(JsonNode payload) {
        String value = payload.path("automaticFailureRecovery").path("nextAttemptAt").asText("");
        if (value.isBlank()) return null;
        try { return Instant.parse(value); }
        catch (RuntimeException ignored) { return Instant.MAX; }
    }

    static boolean ready(JsonNode payload, Instant now) {
        Instant next = nextAttemptAt(payload);
        return next == null || !next.isAfter(now);
    }

    static void record(ObjectNode payload, OutlineJob job, int attempt, Instant now) {
        ObjectNode recovery = payload.with("automaticFailureRecovery");
        recovery.put("version", VERSION).put("attempts", attempt)
                .put("classifiedAt", now.toString())
                // Persist a stable category only. Provider messages can carry
                // input text or credentials and must never become a durable
                // recovery record.
                .put("errorCategory", category(job.error()));
        JsonNode execution = payload.path("codexExecution");
        recovery.put("previousRunId", execution.path("runId").asText());
        if (attempt < MAX_RETRIES) recovery.put("nextAttemptAt", now.plus(backoffSeconds(attempt), ChronoUnit.SECONDS).toString());
        else recovery.putNull("nextAttemptAt");
    }

    static long backoffSeconds(int attempt) {
        return switch (attempt) {
            case 1 -> 30L;
            case 2 -> 60L;
            case 3 -> 120L;
            default -> throw new IllegalArgumentException("invalid automatic recovery attempt");
        };
    }

    private static String category(String error) {
        String value = error == null ? "" : error.toLowerCase(Locale.ROOT);
        if (value.contains("timeout") || value.contains("超时") || value.contains("timed out")) return "timeout";
        if (value.contains("http 429") || value.contains("status 429")) return "rate_limit";
        if (value.contains("http 5") || value.contains("status 5") || value.contains("不可达")
                || value.contains("连接")) return "provider_transport";
        if (value.contains("字数") || value.contains("凭证") || value.contains("尚未完成")) return "delivery_repair";
        return "transient_stage";
    }
}
