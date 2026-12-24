package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.HashSet;
import java.util.Set;

/** Execution ceilings prevent runaway work; they are not completion-time targets. */
final class OutlineCodexBudgetPolicy {
    static final String SCALED = "stage-envelope-v2";
    static final String LEGACY_SCALED = "episode-scaled-v1";
    static final String FIXED = "operator-fixed-v1";
    private static final int DEFAULT_SECONDS = 3600;
    private static final int DEFAULT_CALLS = 120;
    static final int MAX_MODEL_CALLS = 32 * 500 + 64;

    private OutlineCodexBudgetPolicy() { }

    static void configure(ObjectNode payload, int episodeCount, int seconds, int calls, String mode) {
        if (seconds < 1 || seconds > 86400)
            throw new BusinessException(500, "Codex 时间预算必须在1至86400秒之间");
        if (calls < 1 || calls > MAX_MODEL_CALLS)
            throw new BusinessException(500, "Codex 模型调用预算必须在1至" + MAX_MODEL_CALLS + "次之间");
        if (!"auto".equals(mode) && !"fixed".equals(mode))
            throw new BusinessException(500, "Codex 预算策略必须为auto或fixed");
        if ("auto".equals(mode) && seconds == DEFAULT_SECONDS && calls == DEFAULT_CALLS) {
            scaled(payload, episodeCount);
        } else {
            payload.put("codexBudgetPolicy", FIXED)
                    .put("codexBudgetSeconds", seconds).put("codexMaxModelCalls", calls);
        }
    }

    /**
     * Compatibility migration for uploads created before the policy marker.
     * Runs only under the existing draft row lock, before the first admission.
     * Persisted custom limits, explicit policies and any execution history win.
     */
    static void upgradeLegacyDraft(OutlineJob job, ObjectNode payload, String mode) {
        if (!"auto".equals(mode) || !"draft".equals(job.status()) || !"original".equals(job.kind())
                || !"codex-v1".equals(payload.path("executionEngine").asText())
                || payload.has("codexBudgetPolicy") || payload.has("codexExecution")
                || payload.has("codexResumeFromRunId") || payload.has("codexPreviousInputFingerprint")
                || payload.path("codexRevision").asInt(0) != 0
                || !payload.path("codexBudgetSeconds").isIntegralNumber()
                || !payload.path("codexMaxModelCalls").isIntegralNumber()
                || payload.path("codexBudgetSeconds").asInt() != DEFAULT_SECONDS
                || payload.path("codexMaxModelCalls").asInt() != DEFAULT_CALLS)
            return;
        scaled(payload, payload.path("expectedEpisodes").size());
        payload.put("codexBudgetUpgrade", "unstarted-legacy-defaults-v1");
    }

    private static void scaled(ObjectNode payload, int episodeCount) {
        if (episodeCount < 1 || episodeCount > 500)
            throw new BusinessException(400, "Codex 预算需要1至500集的有效清单");
        // Match runner defaults for callers that omit limits. Freeze the
        // selected values so retries do not change with later configuration.
        int seconds = episodeCount <= 20 ? DEFAULT_SECONDS : Math.min(86400, episodeCount * 900);
        int calls = scaledModelCalls(episodeCount);
        payload.put("codexBudgetPolicy", SCALED).put("codexBudgetEpisodeCount", episodeCount)
                .put("codexBudgetSeconds", seconds).put("codexMaxModelCalls", calls);
    }

    /**
     * Admission capacity for the existing bounded stages; it grants no new
     * repair or content-recovery attempts. Keep in sync with budget_policy.py.
     * Source <=4, body/length <=9 and bounded text recovery <=6 per episode;
     * remaining capacity covers material-dependent name groups and final tables.
     */
    static int scaledModelCalls(int episodeCount) {
        if (episodeCount < 1 || episodeCount > 500)
            throw new BusinessException(400, "Codex 预算需要1至500集的有效清单");
        return Math.max(DEFAULT_CALLS, episodeCount * 32 + 64);
    }

    /** Called only by the audited runtime-resume path after archiving its predecessor. */
    static boolean upgradeRuntimeBudget(ObjectNode payload) {
        if (!LEGACY_SCALED.equals(payload.path("codexBudgetPolicy").asText())) return false;
        JsonNode expected = payload.path("expectedEpisodes");
        JsonNode recordedCount = payload.path("codexBudgetEpisodeCount");
        if (!expected.isArray() || expected.isEmpty() || expected.size() > 500
                || !recordedCount.isIntegralNumber() || !recordedCount.canConvertToInt()
                || recordedCount.intValue() != expected.size()) throw invalidUpgrade();
        Set<Integer> seen = new HashSet<>();
        for (JsonNode episode : expected) {
            if (!episode.isIntegralNumber() || !episode.canConvertToInt()
                    || episode.intValue() < 1 || !seen.add(episode.intValue())) throw invalidUpgrade();
        }
        int count = expected.size();
        int oldSeconds = count <= 20 ? DEFAULT_SECONDS : Math.min(86400, count * 900);
        int oldCalls = count <= 20 ? DEFAULT_CALLS : Math.min(500, Math.max(DEFAULT_CALLS, count * 5 + 40));
        if (!payload.path("codexBudgetSeconds").isIntegralNumber()
                || !payload.path("codexBudgetSeconds").canConvertToInt()
                || payload.path("codexBudgetSeconds").intValue() != oldSeconds
                || !payload.path("codexMaxModelCalls").isIntegralNumber()
                || !payload.path("codexMaxModelCalls").canConvertToInt()
                || payload.path("codexMaxModelCalls").intValue() != oldCalls) throw invalidUpgrade();
        payload.put("codexBudgetPolicy", SCALED).put("codexMaxModelCalls", scaledModelCalls(count))
                .put("codexBudgetUpgrade", "episode-scaled-v1-to-stage-envelope-v2");
        return true;
    }

    /** Carry only the current, persisted automatic migration outside the immutable input. */
    static void copyRuntimeUpgradeProof(JsonNode payload, ObjectNode request) {
        request.remove("modelCallBudgetUpgrade");
        JsonNode history = payload.path("codexRuntimeUpgrades");
        if (!history.isArray() || history.isEmpty()) return;
        JsonNode record = history.get(history.size() - 1);
        JsonNode upgrade = record.path("modelCallBudgetUpgrade");
        if (upgrade.isMissingNode()) return;
        int revision = proofInt(request.path("revision"), 0, 1_000_000);
        if (proofInt(record.path("nextRevision"), 0, 1_000_000) != revision) return;
        JsonNode input = request.path("input"), source = record.path("priorExecution").path("request");
        JsonNode state = record.has("deploymentRecoveryProof")
                ? record.path("deploymentRecoveryProof").path("sourceState") : record.path("quiescentProof");
        int count = proofInt(payload.path("codexBudgetEpisodeCount"), 1, 500);
        int sourceRevision = proofInt(record.path("priorRevision"), 0, 999_999);
        int priorLimit = proofInt(upgrade.path("priorLimit"), 1, 500);
        int priorCalls = proofInt(upgrade.path("priorModelCalls"), 0, priorLimit);
        int nextLimit = proofInt(upgrade.path("nextLimit"), 1, MAX_MODEL_CALLS);
        int seconds = proofInt(source.path("budgetSeconds"), 1, 86400);
        int oldSeconds = count <= 20 ? DEFAULT_SECONDS : Math.min(86400, count * 900);
        int oldCalls = count <= 20 ? DEFAULT_CALLS : Math.min(500, Math.max(DEFAULT_CALLS, count * 5 + 40));
        String run = proofHex(record.path("priorRunId"), 32);
        String fingerprint = proofHex(record.path("priorInputFingerprint"), 64);
        String fromRuntime = proofHex(record.path("fromRuntimeFingerprint"), 64);
        String toRuntime = proofHex(record.path("toRuntimeFingerprint"), 64);
        if (!upgrade.isObject() || upgrade.size() != 5
                || !LEGACY_SCALED.equals(upgrade.path("fromPolicy").asText())
                || !SCALED.equals(upgrade.path("toPolicy").asText())
                || !SCALED.equals(payload.path("codexBudgetPolicy").asText())
                || revision != sourceRevision + 1 || priorLimit != oldCalls
                || seconds != oldSeconds || nextLimit != scaledModelCalls(count)
                || !payload.path("expectedEpisodes").equals(input.path("expectedEpisodes"))
                || !input.path("expectedEpisodes").isArray() || input.path("expectedEpisodes").size() != count
                || !run.equals(input.path("resumeFromRunId").asText())
                || !fingerprint.equals(input.path("previousInputFingerprint").asText())
                || !toRuntime.equals(request.path("expectedRuntimeFingerprint").asText())
                || !toRuntime.equals(payload.path("codexNativeVideoProfile").path("runtimeFingerprint").asText())
                || proofInt(payload.path("codexRevision"), 0, 1_000_000) != revision
                || proofInt(payload.path("codexMaxModelCalls"), 1, MAX_MODEL_CALLS) != nextLimit
                || proofInt(request.path("maxModelCalls"), 1, MAX_MODEL_CALLS) != nextLimit
                || proofInt(payload.path("codexBudgetSeconds"), 1, 86400) != seconds
                || proofInt(request.path("budgetSeconds"), 1, 86400) != seconds
                || proofInt(source.path("revision"), 0, 999_999) != sourceRevision
                || proofInt(source.path("maxModelCalls"), 1, 500) != priorLimit
                || !fingerprint.equals(source.path("inputFingerprint").asText())
                || !fromRuntime.equals(source.path("expectedRuntimeFingerprint").asText())
                || !request.path("jobId").equals(source.path("jobId"))
                || !run.equals(state.path("runId").asText())
                || !fingerprint.equals(state.path("inputFingerprint").asText())
                || !fromRuntime.equals(state.path("runtimeFingerprint").asText())
                || proofInt(state.path("revision"), 0, 999_999) != sourceRevision
                || proofInt(state.path("maxModelCalls"), 1, 500) != priorLimit
                || proofInt(state.path("modelCalls"), 0, priorLimit) != priorCalls
                || proofInt(state.path("budgetSeconds"), 1, 86400) != seconds)
            throw invalidProof();
        request.putObject("modelCallBudgetUpgrade").put("profile", "stage-envelope-runtime-upgrade-v1")
                .put("fromPolicy", LEGACY_SCALED).put("toPolicy", SCALED)
                .put("sourceRunId", run).put("sourceRevision", sourceRevision)
                .put("sourceInputFingerprint", fingerprint).put("sourceRuntimeFingerprint", fromRuntime)
                .put("sourceMaxModelCalls", priorLimit).put("sourceModelCalls", priorCalls)
                .put("sourceBudgetSeconds", seconds).put("targetRevision", revision)
                .put("targetRuntimeFingerprint", toRuntime).put("targetMaxModelCalls", nextLimit)
                .put("episodeCount", count);
    }

    private static int proofInt(JsonNode value, int minimum, int maximum) {
        if (!value.isIntegralNumber() || !value.canConvertToInt()
                || value.intValue() < minimum || value.intValue() > maximum) throw invalidProof();
        return value.intValue();
    }

    private static String proofHex(JsonNode value, int length) {
        if (!value.isTextual() || !value.asText().matches("[a-f0-9]{" + length + "}")) throw invalidProof();
        return value.asText();
    }

    private static BusinessException invalidProof() {
        return new BusinessException(409, "自动调用预算升级证明与原运行、前驱或当前请求不一致");
    }

    private static BusinessException invalidUpgrade() {
        return new BusinessException(409, "旧自动调用预算与原集数、策略或上限不一致，未自动增加");
    }
}
