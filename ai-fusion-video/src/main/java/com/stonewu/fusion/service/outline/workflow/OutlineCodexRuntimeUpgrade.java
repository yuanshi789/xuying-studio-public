package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.time.Instant;
import java.time.Duration;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** Bounded code-only runtime migration with immutable input and failure history. */
final class OutlineCodexRuntimeUpgrade {
    static final String HISTORY = "codexRuntimeUpgrades";
    /**
     * Keep runtime migrations bounded while allowing exactly one further repair
     * after the original task has consumed ten historical upgrade slots.
     * Loop detection and immutable input/runtime checks remain enforced.
     */
    private static final int MAX_UPGRADES = 26;
    private static final String VERSION = "explicit-evidence-runtime-upgrade-v1";
    private static final String DEPLOYMENT_RECOVERY = "same-job-zero-call-runtime-recovery-v1";
    private static final String SAME_JOB_RUNTIME_RECOVERY = "same-job-terminal-runtime-recovery-v1";
    private static final String SAME_JOB_PROFILE = "sameJobRuntimeRecoveryProfile";
    private static final String SAME_JOB_TARGET = "sameJobTargetRuntimeFingerprint";
    private static final String DESKTOP_SOURCE_TARGET = "desktopSourceTargetProfile";
    private static final String CURRENT_PROVIDER_ORIGIN = "https://sub2.xlbby.com";
    private static final String LEGACY_PROVIDER_ORIGIN = "https://sub2.jubaohuyuxlb.com";

    /** Validate persisted current or historical provider provenance without rewriting it. */
    private static boolean providerOriginAllowed(String value) {
        return CURRENT_PROVIDER_ORIGIN.equals(value) || LEGACY_PROVIDER_ORIGIN.equals(value);
    }

    private OutlineCodexRuntimeUpgrade() { }

    static boolean desktopPersistedEffortMatches(JsonNode saved, JsonNode actual, JsonNode payload, JsonNode request) {
        return saved.equals(actual) || ("ultra".equals(saved.asText()) && "max".equals(actual.asText())
                && desktopEffortMapping(payload, request));
    }

    static boolean desktopConfiguredEffortMatches(String saved, Object actual, JsonNode payload, JsonNode request) {
        return saved.equals(actual) || ("ultra".equals(saved) && "max".equals(actual)
                && desktopEffortMapping(payload, request));
    }

    private static boolean desktopEffortMapping(JsonNode payload, JsonNode request) {
        String profile = "original-native-mp4-gemini-gpt-evidence-flow-v1";
        return "codex-v1".equals(payload.path("executionEngine").asText())
                && "desktop-agent-v1".equals(request.path("desktopAgentWorkflow").asText())
                && "original".equals(request.path("kind").asText())
                && profile.equals(payload.path("codexNativeVideoProfile").path("id").asText())
                && profile.equals(request.path("nativeWorkflowProfile").asText())
                && "native-original-v1".equals(payload.path("codexNativeVideoProfile").path("runnerRoute").asText())
                && "native-original-v1".equals(request.path("runnerRoute").asText())
                && "gpt-6.1-sol".equals(payload.path("codexModel").asText())
                && "gpt-6.1-sol".equals(request.path("model").asText())
                && "codex-outline-v1".equals(payload.path("codexConfigVersion").asText())
                && "codex-outline-v1".equals(request.path("configVersion").asText())
                && "ultra".equals(payload.path("codexEffort").asText())
                && "max".equals(request.path("effort").asText())
                && request.path("originalNativeOnePass").isBoolean()
                && request.path("originalNativeOnePass").asBoolean()
                && request.path("originalNativeVideoEvidence").isBoolean()
                && request.path("originalNativeVideoEvidence").asBoolean()
                && "gemini-3.1-pro-low".equals(request.path("nativeSourceModel").asText())
                && "provider_default".equals(request.path("nativeSourceEffort").asText());
    }

    static JsonNode request(OutlineJob job) {
        check("original".equals(job.kind()) && job.sourceJobId() == null && OutlineCodexClient.enabled(job),
                "只允许升级当前原视频证据流任务");
        check(List.of("failed", "stopped", "completed").contains(job.status()) && job.workerToken() == null,
                "任务必须失败、已停止或已完成，并且后台租约已经释放");
        JsonNode payload = job.payload();
        check(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE.equals(
                payload.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD).path("id").asText())
                || OutlineCodexNativeVideoProfile.GPT_DESKTOP_SOURCE_PROFILE.equals(
                payload.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD).path("id").asText())
                || OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(
                payload.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD).path("id").asText())
                || OutlineCodexNativeVideoProfile.isGeminiWriterProfile(
                payload.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD).path("id").asText()),
                "只有当前原视频证据流协议支持显式代码升级");
        OutlineCodexNativeVideoProfile.route(payload);
        JsonNode request = payload.path("codexExecution").path("request");
        check(request.isObject(), "任务缺少原运行请求，不能升级");
        OutlineCodexNativeVideoProfile.verifyPersistedRequest(payload, job.kind(), request);
        check(job.id().equals(request.path("jobId").asText())
                && request.path("revision").isIntegralNumber()
                && request.path("revision").asInt(-1) == payload.path("codexRevision").asInt(-2)
                && payload.path("title").equals(request.path("title"))
                && payload.path("tolerancePercent").equals(request.path("tolerancePercent"))
                && payload.path("codexModel").equals(request.path("model"))
                && desktopPersistedEffortMatches(payload.path("codexEffort"), request.path("effort"), payload, request)
                && payload.path("codexConfigVersion").equals(request.path("configVersion"))
                && payload.path("expectedEpisodes").equals(request.path("input").path("expectedEpisodes"))
                && request.path("input").isObject()
                && request.path("inputFingerprint").asText().matches("[a-f0-9]{64}")
                && OutlineCodexHashes.json(request.path("input")).equals(request.path("inputFingerprint").asText()),
                "原运行输入或修订号不匹配，不能升级");
        if ("completed".equals(job.status())) completedOriginal(job, request);
        return request;
    }

    /** Completed output can be reopened only by the explicit version-bound upgrade API.
     * The ordinary retry remains an idempotent no-op for completed tasks. */
    private static void completedOriginal(OutlineJob job, JsonNode request) {
        check("desktop-agent-v1".equals(request.path("desktopAgentWorkflow").asText())
                && !job.payload().path("cleanup").hasNonNull("completedAt")
                && job.result() != null && job.result().isObject()
                && "original".equals(job.result().path("kind").asText())
                && request.path("title").equals(job.result().path("title"))
                && job.fileUrl() != null && !job.fileUrl().isBlank()
                && (job.mapping() == null || job.mapping().isNull()),
                "已完成原文必须保留原片、成品和下载文件，才能进行代码升级纠错");
        var expected = OutlineWorkflowApplication.integerList(request.path("input").path("expectedEpisodes"));
        var delivered = new HashSet<Integer>();
        for (JsonNode row : job.result().path("episodes"))
            check(row.path("episode").isIntegralNumber() && row.path("episode").canConvertToInt()
                    && expected.contains(row.path("episode").asInt())
                    && delivered.add(row.path("episode").asInt()), "已完成原文的分集清单无效");
        check(!expected.isEmpty() && delivered.size() == expected.size(), "已完成原文的分集成品不完整");
    }

    static String runId(OutlineJob job) {
        JsonNode request = request(job);
        String calculated = OutlineCodexHashes.runId(request);
        String recorded = job.payload().path("codexExecution").path("runId").asText(calculated);
        check(calculated.equals(recorded), "原运行标识与输入不一致");
        return recorded;
    }

    /** Rebuild the exactly bound predecessor; changing only the revision loses retry input identity. */
    static ObjectNode deploymentPredecessor(JsonNode current) {
        check(current.isObject() && current.path("revision").isIntegralNumber()
                && current.path("revision").canConvertToInt() && current.path("revision").asInt() > 0
                && current.path("revision").asInt() <= MAX_UPGRADES * 4
                && current.path("input").isObject() && current.path("inputFingerprint").isTextual()
                && OutlineCodexHashes.json(current.path("input")).equals(current.path("inputFingerprint").asText()),
                "预检前驱修订或完整输入指纹无效");
        ObjectNode previous = current.deepCopy();
        previous.remove(List.of("workerToken", "previousWorkerToken"));
        JsonNode savedInput = current.path("input");
        if (!savedInput.has("resumeFromRunId") && !savedInput.has("previousInputFingerprint")) {
            // Older runners used source-only input for every revision.
            previous.put("revision", current.path("revision").asInt() - 1);
            return previous;
        }
        check(savedInput.path("resumeFromRunId").isTextual()
                && savedInput.path("resumeFromRunId").asText().matches("[a-f0-9]{32}")
                && savedInput.path("previousInputFingerprint").isTextual()
                && savedInput.path("previousInputFingerprint").asText().matches("[a-f0-9]{64}"),
                "预检恢复链缺少精确前驱绑定");
        ObjectNode base = savedInput.deepCopy();
        base.remove(List.of("resumeFromRunId", "previousInputFingerprint"));
        previous.put("revision", 0).put("inputFingerprint", OutlineCodexHashes.json(base));
        previous.set("input", base);
        for (int revision = 0; revision < current.path("revision").asInt(); revision++) {
            if (OutlineCodexHashes.runId(previous).equals(savedInput.path("resumeFromRunId").asText())
                    && previous.path("inputFingerprint").equals(savedInput.path("previousInputFingerprint")))
                return previous;
            if (revision == current.path("revision").asInt() - 1) break;
            ObjectNode input = base.deepCopy().put("resumeFromRunId", OutlineCodexHashes.runId(previous))
                    .put("previousInputFingerprint", previous.path("inputFingerprint").asText());
            previous.put("revision", revision + 1).put("inputFingerprint", OutlineCodexHashes.json(input));
            previous.set("input", input);
        }
        check(OutlineCodexHashes.runId(previous).equals(savedInput.path("resumeFromRunId").asText())
                && previous.path("inputFingerprint").equals(savedInput.path("previousInputFingerprint")),
                "预检恢复链无法精确重建前驱输入，未自动续跑");
        return previous;
    }

    /** Rebuild the deterministic lineage only when the normal retry has never registered a request. */
    static OutlineJob preparedPriorJob(OutlineJob job, JsonNode nextRequest) {
        JsonNode saved = job.payload();
        check("original".equals(job.kind()) && job.sourceJobId() == null
                && List.of("failed", "stopped").contains(job.status()) && job.workerToken() == null
                && !saved.has("codexExecution") && (job.mapping() == null || job.mapping().isNull()) && job.fileUrl() == null
                && saved.path("codexRevision").isIntegralNumber() && saved.path("codexRevision").canConvertToInt()
                && saved.path("codexRevision").asInt() > 0 && saved.path("codexRevision").asInt() <= MAX_UPGRADES * 4,
                "只能恢复已停止且尚未登记执行请求的原文修订");
        validatePreparedPreview(job, null);
        OutlineCodexNativeVideoProfile.verifyPersistedRequest(saved, job.kind(), nextRequest);
        check(desktopGeminiWriterRequest(saved, nextRequest)
                && job.id().equals(nextRequest.path("jobId").asText())
                && saved.path("codexRevision").equals(nextRequest.path("revision"))
                && saved.path("title").equals(nextRequest.path("title"))
                && saved.path("tolerancePercent").equals(nextRequest.path("tolerancePercent"))
                && saved.path("codexConfigVersion").equals(nextRequest.path("configVersion"))
                && saved.path("expectedEpisodes").equals(nextRequest.path("input").path("expectedEpisodes"))
                && nextRequest.path("input").isObject()
                && OutlineCodexHashes.json(nextRequest.path("input")).equals(nextRequest.path("inputFingerprint").asText())
                && saved.path("codexResumeFromRunId").equals(nextRequest.path("input").path("resumeFromRunId"))
                && saved.path("codexPreviousInputFingerprint").equals(nextRequest.path("input").path("previousInputFingerprint")),
                "待续修订的原件、模型或恢复链不一致");
        ObjectNode base = nextRequest.path("input").deepCopy();
        base.remove(List.of("resumeFromRunId", "previousInputFingerprint"));
        ObjectNode previous = nextRequest.deepCopy();
        previous.remove(List.of("workerToken", "previousWorkerToken"));
        previous.put("revision", 0).put("inputFingerprint", OutlineCodexHashes.json(base));
        previous.set("input", base);
        // Each normal retry hashes the same source plus its immediate predecessor.
        // Historical chains with different semantics fail the exact saved SHA check.
        for (int revision = 1; revision < saved.path("codexRevision").asInt(); revision++) {
            ObjectNode input = base.deepCopy().put("resumeFromRunId", OutlineCodexHashes.runId(previous))
                    .put("previousInputFingerprint", previous.path("inputFingerprint").asText());
            previous.put("revision", revision).put("inputFingerprint", OutlineCodexHashes.json(input));
            previous.set("input", input);
        }
        String priorRun = OutlineCodexHashes.runId(previous);
        check(priorRun.equals(saved.path("codexResumeFromRunId").asText())
                && previous.path("inputFingerprint").equals(saved.path("codexPreviousInputFingerprint")),
                "无法精确重建已保存的上一运行输入，未自动续跑");
        JsonNode retries = saved.get("codexRetryElapsedHistory");
        check(retries == null || retries.isArray(), "重试计时历史无效");
        if (retries != null) for (JsonNode entry : retries)
            check(!priorRun.equals(entry.path("runId").asText()), "上一运行已经计入历史，不能重复记账");
        for (JsonNode entry : saved.path(HISTORY))
            check(!priorRun.equals(entry.path("executionElapsedRunId").asText(entry.path("priorRunId").asText())),
                    "上一运行已经计入历史，不能重复记账");
        ObjectNode payload = saved.deepCopy();
        payload.put("codexRevision", previous.path("revision").asInt());
        payload.remove(List.of("codexResumeFromRunId", "codexPreviousInputFingerprint"));
        if (previous.path("input").has("resumeFromRunId")) {
            payload.set("codexResumeFromRunId", previous.path("input").path("resumeFromRunId"));
            payload.set("codexPreviousInputFingerprint", previous.path("input").path("previousInputFingerprint"));
        }
        payload.putObject("codexExecution").put("runId", priorRun).set("request", previous);
        OutlineJob prior = new OutlineJob(job.id(), job.projectId(), job.userId(), job.kind(), job.status(),
                job.progress(), job.error(), job.sourceJobId(), job.modelId(), payload, job.result(), null, null, null, job.updatedAt());
        request(prior);
        return prior;
    }

    static void preparedPriorProof(OutlineJob prior, JsonNode state) {
        terminalProof(prior, state);
        validatePreparedPreview(prior, state.path("preview"));
        JsonNode request = request(prior), manifest = state.path("executionManifest");
        check(manifest.isObject() && request.path("nativeWorkflowProfile").equals(manifest.path("sourceWorkflowProfile"))
                && "desktop-agent-v1".equals(manifest.path("profile").asText())
                && "gemini-native".equals(manifest.path("engine").asText())
                && request.path("expectedRuntimeFingerprint").equals(manifest.path("runtimeFingerprint"))
                && request.path("budgetSeconds").equals(state.path("budgetSeconds"))
                && request.path("maxModelCalls").equals(state.path("maxModelCalls")),
                "上一运行的配置或预算与重建请求不同");
        for (String name : List.of("videoReader", "outlineWriter", "coreWriter")) {
            JsonNode role = manifest.path("roles").path(name);
            check(request.path("model").equals(role.path("model"))
                    && request.path("effort").equals(role.path("requestedEffort"))
                    && "provider_default".equals(role.path("effectiveEffort").asText())
                    && "gemini-generate-content".equals(role.path("transport").asText())
                    && providerOriginAllowed(role.path("providerOrigin").asText())
                    && request.path("nativeGatewayTransportRoute").equals(role.path("networkRoute")),
                    "上一运行的实际模型角色发生变化");
        }
    }

    /** The saved processing preview is display-only and must match the authenticated source run. */
    private static void validatePreparedPreview(OutlineJob job, JsonNode source) {
        JsonNode preview = job.result();
        if (preview == null || preview.isNull()) return;
        check(preview.isObject() && preview.size() == 7
                && "codex-processing".equals(preview.path("deliveryStage").asText())
                && job.kind().equals(preview.path("kind").asText())
                && job.payload().path("title").equals(preview.path("title"))
                && preview.path("episodes").isArray()
                && preview.path("events").isArray() && preview.path("events").isEmpty()
                && preview.path("characters").isArray() && preview.path("characters").isEmpty()
                && preview.path("notes").isArray() && preview.path("notes").isEmpty(),
                "已保存内容不是可续跑的原文阶段预览");
        var seen = new HashSet<Integer>();
        List<Integer> allowed = OutlineWorkflowApplication.integerList(job.payload().path("expectedEpisodes"));
        for (JsonNode row : preview.path("episodes")) {
            check(row.isObject() && row.size() == 4 && row.path("episode").isIntegralNumber()
                    && row.path("episode").canConvertToInt() && allowed.contains(row.path("episode").asInt())
                    && seen.add(row.path("episode").asInt()), "阶段预览包含无效或重复集数");
            for (String field : List.of("summary", "synopsis", "content"))
                check(row.path(field).isTextual() && !row.path(field).asText().isBlank()
                        && row.path(field).asText().length() <= 10000, "阶段预览正文格式无效");
            if (source != null) {
                check(source.isObject() && source.path("episodes").isArray()
                        && preview.path("kind").equals(source.path("kind"))
                        && preview.path("title").equals(source.path("title")), "阶段预览没有同任务原运行来源");
                int matches = 0;
                for (JsonNode original : source.path("episodes")) {
                    if (!row.path("episode").equals(original.path("episode"))) continue;
                    matches++;
                    for (String field : List.of("summary", "synopsis", "content"))
                        check(row.path(field).equals(original.path(field)), "阶段预览正文与原运行不一致");
                }
                check(matches == 1, "阶段预览在原运行中缺失或重复");
            }
        }
    }

    static ObjectNode preparedPayload(OutlineJob job, JsonNode nextRequest, JsonNode state, String target, Instant now) {
        OutlineJob prior = preparedPriorJob(job, nextRequest);
        preparedPriorProof(prior, state);
        ObjectNode proof = sameJobRuntimeRecovery(prior, state, target);
        ObjectNode payload = payload(prior, proof, target, now);
        check(payload.path("codexRevision").equals(job.payload().path("codexRevision"))
                && payload.path("codexResumeFromRunId").equals(job.payload().path("codexResumeFromRunId"))
                && payload.path("codexPreviousInputFingerprint").equals(job.payload().path("codexPreviousInputFingerprint")),
                "待续修订的恢复来源不能改变");
        return payload;
    }

    static void configured(OutlineJob job, boolean enabled, String profile, String model,
            String effort, String configVersion, String target) {
        configured(job, enabled, profile, model, effort, configVersion, target, true);
    }

    /** Deployment recovery is a same-job continuation, not an explicit upgrade. */
    static void configuredDeploymentRecovery(OutlineJob job, boolean enabled, String profile, String model,
            String effort, String configVersion, String target) {
        configured(job, enabled, profile, model, effort, configVersion, target, false);
    }

    private static void configured(OutlineJob job, boolean enabled, String profile, String model,
            String effort, String configVersion, String target, boolean enforceUpgradeLimit) {
        JsonNode request = request(job);
        boolean originalConfiguration = OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE.equals(profile)
                && "ultra".equals(effort)
                && OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE.equals(request.path("nativeWorkflowProfile").asText());
        boolean desktopGptConfiguration = OutlineCodexNativeVideoProfile.GPT_DESKTOP_SOURCE_PROFILE.equals(profile)
                && "max".equals(effort)
                && (desktopSourceTransition(job, request, profile)
                    || desktopGptRequest(job.payload(), request));
        boolean desktopFlashConfiguration = OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(profile)
                && "max".equals(effort) && (desktopSourceTransition(job, request, profile)
                    || desktopFlashRequest(job.payload(), request));
        boolean writerTransition = desktopGemini4Transition(job, request, profile);
        boolean desktopGeminiWriterConfiguration = OutlineCodexNativeVideoProfile.isGeminiWriterProfile(profile)
                && OutlineCodexNativeVideoProfile.geminiWriterModel(profile).equals(model)
                && "provider_default".equals(effort) && (writerTransition || desktopGeminiWriterRequest(job.payload(), request));
        check(enabled && (desktopGeminiWriterConfiguration
                    || (originalConfiguration || desktopGptConfiguration || desktopFlashConfiguration)
                        && "gpt-6.1-sol".equals(model))
                && (writerTransition || model.equals(request.path("model").asText()))
                && desktopConfiguredEffortMatches(effort, request.path("effort").asText(), job.payload(), request)
                && "codex-outline-v1".equals(configVersion) && configVersion.equals(request.path("configVersion").asText()),
                "服务器模型、强度或协议与原任务不一致，不能借升级切换输入规则");
        check(target != null && target.matches("[a-f0-9]{64}")
                && !target.equals(request.path("expectedRuntimeFingerprint").asText()),
                "服务器尚未配置新的执行器代码指纹");
        JsonNode history = job.payload().get(HISTORY);
        check(history == null || history.isArray(), "历史升级记录无效");
        if (enforceUpgradeLimit)
            check(history == null || history.size() < MAX_UPGRADES, "显式代码升级次数已达到上限，原始失败记录已保留");
        if (history != null) for (JsonNode entry : history)
            check(!target.equals(entry.path("fromRuntimeFingerprint").asText())
                    && !target.equals(entry.path("toRuntimeFingerprint").asText()), "不能循环升级到历史执行器版本");
    }

    static void proof(OutlineJob job, JsonNode state) {
        if (state != null && (state.has(SAME_JOB_PROFILE) || state.has(SAME_JOB_TARGET))) {
            check(state.path(SAME_JOB_PROFILE).isTextual()
                    && SAME_JOB_RUNTIME_RECOVERY.equals(state.path(SAME_JOB_PROFILE).asText())
                    && state.path(SAME_JOB_TARGET).isTextual(), "同任务部署续跑标识无效");
            // Rebuilding the same tree only restored the two checked markers.
            // Validate the exact original proof without copying its evidence/history.
            validateSameJobRuntimeRecovery(job, state, state.path(SAME_JOB_TARGET).asText());
            return;
        }
        if (DEPLOYMENT_RECOVERY.equals(state.path("profile").asText())) {
            JsonNode rebuilt = deploymentRecovery(job, state.path("rejectedRuns"), state.path("sourceState"),
                    state.path("targetRuntimeFingerprint").asText());
            check(rebuilt.equals(state), "部署续跑证明被改写");
            return;
        }
        terminalProof(job, state);
    }

    private static void terminalProof(OutlineJob job, JsonNode state) {
        JsonNode request = request(job);
        check(state != null && state.isObject() && runId(job).equals(state.path("runId").asText())
                && job.id().equals(state.path("jobId").asText())
                && request.path("revision").equals(state.path("revision"))
                && request.path("inputFingerprint").equals(state.path("inputFingerprint")),
                "执行器返回的原运行身份不匹配");
        terminalProof(request, state, List.of("failed", "completed").contains(job.status()));
        if ("completed".equals(job.status())) {
            check("completed".equals(state.path("status").asText())
                    && state.path("result").equals(job.result())
                    && OutlineCodexHashes.json(job.result()).equals(state.path("receipt").path("resultSha256").asText()),
                    "已完成原文与原运行交付凭证不一致，未开始纠错");
            for (String key : List.of("jobId", "revision", "inputFingerprint", "model", "effort", "kind"))
                check(state.path("receipt").path(key).equals(request.path(key)), "原成品交付身份不同：" + key);
        }
    }

    static void terminalProof(JsonNode request, JsonNode state) {
        terminalProof(request, state, false);
    }

    private static void terminalProof(JsonNode request, JsonNode state, boolean allowCompleted) {
        OutlineCodexNativeVideoProfile.verifyRuntime(request, state);
        // A completed Native run can be persisted as a failed application job
        // after backend delivery validation. It is terminal and quiescent, so
        // permit this exact recovery pair while retaining every process guard.
        check(state.path("quiescent").isBoolean() && state.path("quiescent").asBoolean()
                && (List.of("failed", "needs_review", "stopped").contains(state.path("status").asText())
                    || ("completed".equals(state.path("status").asText())
                        && allowCompleted))
                && state.path("ownedProcessCount").isIntegralNumber()
                && state.path("ownedProcessCount").canConvertToLong()
                && state.path("ownedProcessCount").asLong(-1) == 0,
                "原运行尚未确认进程全部退出，不能升级");
        JsonNode progress = state.path("pipelineProgress");
        check(progress.path("elapsedSeconds").isNumber()
                && Double.isFinite(progress.path("elapsedSeconds").asDouble())
                && progress.path("elapsedSeconds").asDouble() >= 0
                && progress.path("startedAt").isTextual(), "原运行缺少真实开始时间和累计耗时");
        try { Instant.parse(progress.path("startedAt").asText()); }
        catch (RuntimeException invalid) { throw new BusinessException(409, "原运行开始时间无效"); }
    }

    static ObjectNode payload(OutlineJob job, JsonNode state, String target, Instant now) {
        return payload(job, state, null, target, now);
    }

    static ObjectNode payload(OutlineJob job, JsonNode state, JsonNode previousProof, String target, Instant now) {
        JsonNode request = request(job);
        proof(job, state);
        String targetProfile = state.path(DESKTOP_SOURCE_TARGET).asText(
                request.path("nativeWorkflowProfile").asText());
        if (state.has(DESKTOP_SOURCE_TARGET))
            check(desktopSourceTransition(job, request, targetProfile) || desktopGemini4Transition(job, request, targetProfile), "原视频来源角色转换凭证无效");
        boolean recovery = DEPLOYMENT_RECOVERY.equals(state.path("profile").asText());
        boolean sameJobRecovery = SAME_JOB_RUNTIME_RECOVERY.equals(state.path(SAME_JOB_PROFILE).asText());
        if (sameJobRecovery)
            check(target.equals(state.path(SAME_JOB_TARGET).asText()), "同任务部署续跑目标与当前配置不同");
        if (recovery || sameJobRecovery) configuredDeploymentRecovery(job, true, targetProfile,
                migrationModel(targetProfile), migrationEffort(targetProfile),
                "codex-outline-v1", target);
        else configured(job, true, targetProfile,
                migrationModel(targetProfile), migrationEffort(targetProfile),
                "codex-outline-v1", target);
        ObjectNode payload = previousProof == null ? job.payload().deepCopy()
                : OutlineCodexRetryAccounting.beforeUpgrade(job, state, previousProof, now);
        ArrayNode history = payload.has(HISTORY) ? (ArrayNode) payload.get(HISTORY) : payload.putArray(HISTORY);
        double elapsed = recovery ? state.path("elapsedIncrementSeconds").asDouble()
                : sameJobRecovery ? exactElapsed(state)
                : state.path("pipelineProgress").path("elapsedSeconds").asDouble();
        double elapsedBefore = payload.path("codexRuntimeElapsedBeforeSeconds").asDouble(0);
        check(Double.isFinite(elapsedBefore) && elapsedBefore >= 0, "历史累计耗时无效");
        ObjectNode record = history.addObject().put("version", VERSION).put("upgradedAt", now.toString())
                .put("fromRuntimeFingerprint", request.path("expectedRuntimeFingerprint").asText())
                .put("toRuntimeFingerprint", target).put("priorRunId", runId(job))
                .put("priorRevision", request.path("revision").asInt()).put("nextRevision", request.path("revision").asInt() + 1)
                .put("priorInputFingerprint", request.path("inputFingerprint").asText())
                .put("priorStatus", job.status()).put("priorError", job.error()).put("priorProgress", job.progress())
                .put("priorUpdatedAt", job.updatedAt().toString()).put("priorElapsedSeconds", elapsed)
                .put("elapsedBeforeNextRunSeconds", elapsedBefore + elapsed)
                .put("priorFileUrl", job.fileUrl()).put("oldApprovalsReused", false);
        ObjectNode priorExecution = payload.objectNode();
        for (String field : List.of("runId", "threadId", "turnId"))
            if (payload.path("codexExecution").has(field)) priorExecution.set(field, payload.path("codexExecution").get(field).deepCopy());
        ObjectNode priorRequest = request.deepCopy();
        priorRequest.remove(List.of("workerToken", "previousWorkerToken"));
        priorExecution.set("request", priorRequest);
        priorExecution.set("lastState", publicProof(payload.path("codexExecution").path("lastState"), payload));
        record.set("priorExecution", priorExecution);
        record.set("quiescentProof", publicProof(state, payload));
        if (recovery) record.set("deploymentRecoveryProof", state.deepCopy());
        boolean geminiSourceRecovery = recovery && OutlineCodexNativeVideoProfile.isGeminiWriterProfile(targetProfile);
        if (geminiSourceRecovery) record.put("executionElapsedRunId", state.path("sourceRunId").asText());
        if (sameJobRecovery) record.putObject("sameJobRuntimeRecovery")
                .put("profile", SAME_JOB_RUNTIME_RECOVERY).put("targetRuntimeFingerprint", target)
                .put("sourceRunId", state.path("runId").asText())
                .put("sourceInputFingerprint", state.path("inputFingerprint").asText())
                .put("sourceFactsManuallyChanged", false).put("oldApprovalsReused", false);
        record.set("priorResult", job.result() == null ? payload.nullNode() : job.result().deepCopy());
        record.set("priorMapping", job.mapping() == null ? payload.nullNode() : job.mapping().deepCopy());
        if ("completed".equals(job.status())) record.put("purpose", "completed-original-correction-v1")
                .put("priorResultSha256", OutlineCodexHashes.json(job.result()))
                .put("sourceFactsManuallyChanged", false);
        if (payload.has(OutlineWorkbookDelivery.FIELD)) {
            ObjectNode delivery = OutlineWorkbookDelivery.verify(payload);
            check("completed".equals(job.status())
                    && delivery.path("fileUrl").asText().equals(job.fileUrl())
                    && delivery.path("resultSha256").asText().equals(OutlineCodexHashes.json(job.result()))
                    && delivery.path("mapping").isNull(),
                    "只有与已完成原文及Excel一致的交付检查点才能归档纠错");
            // Keep the full old delivery receipt, including failed attempts and
            // recovery windows, in immutable upgrade history. A new revision
            // must not resume or deliver the predecessor's workbook.
            record.set("priorWorkbookDelivery", payload.remove(OutlineWorkbookDelivery.FIELD));
        }
        payload.put("codexRuntimeElapsedBeforeSeconds", elapsedBefore + elapsed);
        if (!payload.has("codexFirstStartedAt"))
            payload.put("codexFirstStartedAt", (recovery ? state.path("sourceState") : state)
                    .path("pipelineProgress").path("startedAt").asText());
        payload.put("codexResumeFromRunId", geminiSourceRecovery ? state.path("sourceRunId").asText() : runId(job))
                .put("codexPreviousInputFingerprint", geminiSourceRecovery
                        ? state.path("sourceInputFingerprint").asText() : request.path("inputFingerprint").asText())
                .put("codexRevision", request.path("revision").asInt() + 1);
        payload.remove("codexExecution");
        ((ObjectNode) payload.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD)).put("runtimeFingerprint", target);
        if (state.has(DESKTOP_SOURCE_TARGET) && desktopGemini4Transition(job, request, targetProfile)) {
            record.put("sourceTransitionProfile", "desktop-gemini-model-transition-v1")
                    .put("fromNativeWorkflowProfile", request.path("nativeWorkflowProfile").asText())
                    .put("toNativeWorkflowProfile", targetProfile)
                    .put("fromSourceModel", request.path("nativeSourceModel").asText())
                    .put("toSourceModel", OutlineCodexNativeVideoProfile.GEMINI_4_SOURCE_MODEL);
            OutlineCodexNativeVideoProfile.upgradeDesktopGemini4Writer(payload);
        } else if (state.has(DESKTOP_SOURCE_TARGET)) {
            boolean flash = OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(targetProfile);
            record.put("sourceTransitionProfile", flash ? "desktop-source-to-gemini-flash-v1" : "desktop-gemini-to-gpt-media-v1")
                    .put("fromNativeWorkflowProfile", request.path("nativeWorkflowProfile").asText())
                    .put("toNativeWorkflowProfile", targetProfile)
                    .put("fromSourceModel", request.path("nativeSourceModel").asText())
                    .put("toSourceModel", flash ? OutlineCodexNativeVideoProfile.GEMINI_FLASH_SOURCE_MODEL : "gpt-6.1-sol")
                    .put("toSourceEffort", flash ? "provider_default" : "max");
            if (flash) OutlineCodexNativeVideoProfile.upgradeDesktopGeminiFlashSource(payload);
            else OutlineCodexNativeVideoProfile.upgradeDesktopGptSource(payload);
        } else if (!OutlineCodexNativeVideoProfile.isGeminiWriterProfile(targetProfile))
            OutlineCodexNativeVideoProfile.upgradeEvidenceOptions(payload);
        // Writer code-only recovery keeps its already-validated frozen options.
        OutlineCodexNativeVideoProfile.route(payload);
        if (OutlineCodexBudgetPolicy.LEGACY_SCALED.equals(payload.path("codexBudgetPolicy").asText())) {
            check(request.path("maxModelCalls").equals(job.payload().path("codexMaxModelCalls"))
                    && request.path("budgetSeconds").equals(job.payload().path("codexBudgetSeconds")),
                    "原运行请求与保存的自动调用预算不一致，未自动增加");
            JsonNode sourceState = recovery ? state.path("sourceState") : state;
            check(sourceState.path("maxModelCalls").equals(request.path("maxModelCalls"))
                    && sourceState.path("budgetSeconds").equals(request.path("budgetSeconds")),
                    "原执行器证明与原请求调用预算不一致，未自动增加");
            JsonNode priorCalls = sourceState.path("modelCalls");
            check(priorCalls.isIntegralNumber() && priorCalls.canConvertToInt()
                    && priorCalls.intValue() >= 0
                    && priorCalls.intValue() <= request.path("maxModelCalls").asInt(),
                    "原运行真实调用计数无效，未自动增加");
            if (OutlineCodexBudgetPolicy.upgradeRuntimeBudget(payload)) {
                ObjectNode budgetUpgrade = record.putObject("modelCallBudgetUpgrade")
                        .put("fromPolicy", OutlineCodexBudgetPolicy.LEGACY_SCALED)
                        .put("toPolicy", OutlineCodexBudgetPolicy.SCALED);
                budgetUpgrade.set("priorModelCalls", priorCalls.deepCopy());
                budgetUpgrade.set("priorLimit", request.path("maxModelCalls").deepCopy());
                budgetUpgrade.set("nextLimit", payload.path("codexMaxModelCalls").deepCopy());
            }
        }
        return payload;
    }

    /** Normal retry authenticates this old terminal run before continuing the same immutable input. */
    static ObjectNode sameJobRuntimeRecovery(OutlineJob job, JsonNode source, String target) {
        check(source != null && source.isObject() && !source.has(SAME_JOB_PROFILE)
                && !source.has(SAME_JOB_TARGET)
                && !DEPLOYMENT_RECOVERY.equals(source.path("profile").asText()),
                "同任务部署续跑不能包装已有恢复证明");
        validateSameJobRuntimeRecovery(job, source, target);
        ObjectNode result = source.deepCopy();
        return result.put(SAME_JOB_PROFILE, SAME_JOB_RUNTIME_RECOVERY).put(SAME_JOB_TARGET, target);
    }

    private static void validateSameJobRuntimeRecovery(OutlineJob job, JsonNode source, String target) {
        // Markers may decorate a terminal proof, never a zero-call recovery envelope.
        check(source != null && source.isObject()
                && !DEPLOYMENT_RECOVERY.equals(source.path("profile").asText()),
                "同任务部署续跑不能包装已有恢复证明");
        terminalProof(job, source);
        JsonNode request = request(job);
        configuredDeploymentRecovery(job, true, request.path("nativeWorkflowProfile").asText(),
                migrationModel(request.path("nativeWorkflowProfile").asText()),
                migrationEffort(request.path("nativeWorkflowProfile").asText()), "codex-outline-v1", target);
        exactElapsed(source);
        String sourceRun = source.path("runId").asText();
        for (JsonNode history : job.payload().path(HISTORY)) {
            check(!sourceRun.equals(history.path("priorRunId").asText())
                    && !sourceRun.equals(history.path("deploymentRecoveryProof").path("sourceRunId").asText()),
                    "原运行已经计入历史耗时，不能重复恢复记账");
            for (JsonNode saved : history.path("deploymentRecoveryProof").path("rejectedRuns"))
                check(!sourceRun.equals(saved.path("runId").asText()), "预检运行已经计入历史耗时，不能重复恢复记账");
        }
    }

    /** Authentication occurs in the normal application API; this validates its exact public proof. */
    static void zeroCallDeploymentProof(JsonNode request, JsonNode state, String target) {
        if (OutlineCodexNativeVideoProfile.isGeminiWriter(request)) {
            zeroCallGeminiWriterDeploymentProof(request, state, target);
            return;
        }
        check(target != null && target.matches("[a-f0-9]{64}")
                && !target.equals(request.path("expectedRuntimeFingerprint").asText())
                && state.isObject() && OutlineCodexHashes.runId(request).equals(state.path("runId").asText())
                && request.path("jobId").equals(state.path("jobId"))
                && request.path("revision").equals(state.path("revision"))
                && request.path("inputFingerprint").equals(state.path("inputFingerprint"))
                && "original".equals(state.path("kind").asText())
                && "stopped".equals(state.path("status").asText()) && booleanIs(state, "quiescent", true)
                && integerIs(state, "ownedProcessCount", 0) && integerIs(state, "modelCalls", 0)
                && request.path("configVersion").equals(state.path("runtimeVersion"))
                && state.path("runtimeFingerprint").asText().matches("[a-f0-9]{64}")
                && !request.path("expectedRuntimeFingerprint").equals(state.path("runtimeFingerprint")),
                "部署预检恢复缺少相同任务、原件与零调用静止证明");
        for (String key : List.of("result", "receipt", "mapping", "preview"))
            check(state.path(key).isNull(), "有模型产出或成果的运行不能视为零调用预检");
        JsonNode ledger = state.path("currentSessionLedger"), sessions = state.path("sessions");
        check(sessions.isObject() && sessions.isEmpty() && booleanIs(ledger, "known", true)
                && booleanIs(ledger, "identitiesKnown", true)
                && "native-current-session-timing-v1".equals(ledger.path("profile").asText())
                && ledger.path("executionId").equals(state.path("executionId"))
                && !state.path("executionId").asText().isBlank()
                && OutlineCodexHashes.json(sessions).equals(ledger.path("sessionsSha256").asText())
                && integerIs(ledger, "currentModelCalls", 0) && integerIs(ledger, "runModelCalls", 0)
                && integerIs(ledger, "currentSessionCount", 0) && integerIs(ledger, "retainedSessionCount", 0)
                && ledger.path("currentModelSeconds").isNumber() && ledger.path("currentModelSeconds").asDouble() == 0
                && booleanIs(ledger, "allCurrentDurationsComplete", true), "部署预检恢复不能省略实际会话与调用账本");
        JsonNode progress = state.path("pipelineProgress"), manifest = state.path("executionManifest");
        check(integerIs(progress, "videoReadCount", 0) && integerIs(progress, "generatedCount", 0)
                && "queued".equals(progress.path("stage").asText()), "已进入视频读取或写作的运行不能走预检恢复");
        int expected = request.path("input").path("expectedEpisodes").size();
        check(integerIs(progress, "totalEpisodes", expected) && progress.path("episodeStages").isArray()
                && progress.path("episodeStages").size() == expected, "部署预检恢复选集范围不同");
        var seen = new HashSet<Integer>();
        for (JsonNode episode : progress.path("episodeStages"))
            check(episode.path("episode").isIntegralNumber() && seen.add(episode.path("episode").asInt())
                    && OutlineWorkflowApplication.integerList(request.path("input").path("expectedEpisodes"))
                        .contains(episode.path("episode").asInt())
                    && "queued".equals(episode.path("stage").asText()), "部署预检恢复隐藏了实际分集阶段");
        check(manifest.isObject() && "outline-execution-config-v1".equals(manifest.path("schema").asText())
                && "native-http-v1".equals(manifest.path("engine").asText())
                && request.path("nativeWorkflowProfile").equals(manifest.path("profile"))
                && request.path("workflowPlanVersion").equals(manifest.path("planVersion"))
                && state.path("runtimeFingerprint").equals(manifest.path("runtimeFingerprint"))
                && state.path("sourceManifestSHA256").asText().matches("[a-f0-9]{64}")
                && state.path("sourceManifestSHA256").equals(manifest.path("sourceManifestSHA256"))
                && manifest.path("gatewayObservations").isArray() && manifest.path("gatewayObservations").isEmpty(),
                "部署预检恢复缺实际配置与未调用来源证明");
        for (String name : List.of("videoReader", "outlineWriter", "coreWriter")) {
            JsonNode role = manifest.path("roles").path(name);
            boolean nativeRole = name.equals("videoReader");
            check(role.path("model").equals(request.path(nativeRole ? "nativeSourceModel" : "model"))
                    && role.path("requestedEffort").equals(request.path(nativeRole ? "nativeSourceEffort" : "effort"))
                    && (nativeRole ? "provider_default" : "max").equals(role.path("effectiveEffort").asText())
                    && (nativeRole ? "gemini-generate-content" : "chat-completions").equals(role.path("transport").asText())
                    && request.path("nativeGatewayTransportRoute").equals(role.path("networkRoute"))
                    && providerOriginAllowed(role.path("providerOrigin").asText()),
                    "部署预检恢复改变了模型、强度或网络来源");
        }
        JsonNode media = manifest.path("media");
        check("complete-original-mp4-with-audio".equals(media.path("input").asText())
                && integerIs(media, "localFramesExtracted", 0) && integerIs(media, "requestedFps", 2)
                && "MEDIA_RESOLUTION_HIGH".equals(media.path("requestedResolution").asText())
                && booleanIs(media, "providerSamplingVerified", false)
                && integerIs(manifest, "tolerancePercent", 10)
                && manifest.path("templateNetCharacters").equals(((ObjectNode) state).arrayNode().add(50).add(200).add(500))
                && booleanIs(manifest, "modelReviewPerformed", false)
                && booleanIs(manifest, "programValidationOnly", true), "部署预检恢复改变了媒体或质量要求");
        exactElapsed(state);
    }

    /**
     * Gemini writer runs publish a slightly different, but equally strict,
     * zero-call snapshot: the public preview is an empty object and the
     * pipeline may have reached the read-video stage before the runner was
     * stopped.  Preserve those facts while rejecting every result or session.
     */
    private static void zeroCallGeminiWriterDeploymentProof(JsonNode request, JsonNode state, String target) {
        String profile = request.path("nativeWorkflowProfile").asText();
        String model = OutlineCodexNativeVideoProfile.geminiWriterModel(profile);
        check(target != null && target.matches("[a-f0-9]{64}")
                && !target.equals(request.path("expectedRuntimeFingerprint").asText())
                && state != null && state.isObject()
                && OutlineCodexHashes.runId(request).equals(state.path("runId").asText())
                && request.path("jobId").equals(state.path("jobId"))
                && request.path("revision").equals(state.path("revision"))
                && request.path("inputFingerprint").equals(state.path("inputFingerprint"))
                && "original".equals(state.path("kind").asText())
                && "stopped".equals(state.path("status").asText())
                && booleanIs(state, "quiescent", true) && integerIs(state, "ownedProcessCount", 0)
                && integerIs(state, "modelCalls", 0)
                && "gemini-native".equals(state.path("actualEngine").asText())
                && "desktop-agent-v1".equals(state.path("desktopAgentWorkflow").asText())
                && request.path("configVersion").equals(state.path("runtimeVersion"))
                && state.path("runtimeFingerprint").asText().matches("[a-f0-9]{64}")
                && !request.path("expectedRuntimeFingerprint").equals(state.path("runtimeFingerprint")),
                "Gemini部署预检恢复缺少相同任务、原件与零调用静止证明");
        for (String key : List.of("result", "receipt", "mapping"))
            check(state.path(key).isNull(), "有模型产出或成果的Gemini运行不能视为零调用预检");
        JsonNode preview = state.path("preview");
        check(preview.isNull() || (preview.isObject() && preview.isEmpty())
                || emptyGeminiPreview(request, preview),
                "Gemini部署预检包含正文预览");
        for (String field : List.of("desktopAgentSessions", "desktopMediaReads"))
            check(state.path(field).isObject() && state.path(field).isEmpty(),
                    "Gemini部署预检包含桌面读取或会话");
        for (String field : List.of("budgetSeconds", "maxModelCalls"))
            check(request.path(field).isIntegralNumber() && request.path(field).equals(state.path(field)),
                    "Gemini部署预检预算与冻结请求不同");

        JsonNode ledger = state.path("currentSessionLedger"), sessions = state.path("sessions");
        check(sessions.isObject() && sessions.isEmpty() && booleanIs(ledger, "known", true)
                && booleanIs(ledger, "identitiesKnown", true)
                && "native-current-session-timing-v1".equals(ledger.path("profile").asText())
                && ledger.path("executionId").equals(state.path("executionId"))
                && !state.path("executionId").asText().isBlank()
                && OutlineCodexHashes.json(sessions).equals(ledger.path("sessionsSha256").asText())
                && integerIs(ledger, "currentModelCalls", 0) && integerIs(ledger, "runModelCalls", 0)
                && integerIs(ledger, "currentSessionCount", 0) && integerIs(ledger, "retainedSessionCount", 0)
                && ledger.path("currentModelSeconds").isNumber() && ledger.path("currentModelSeconds").asDouble() == 0
                && booleanIs(ledger, "allCurrentDurationsComplete", true),
                "Gemini部署预检恢复不能省略实际会话与调用账本");

        JsonNode progress = state.path("pipelineProgress");
        check(integerIs(progress, "videoReadCount", 0) && integerIs(progress, "generatedCount", 0)
                && Set.of("queued", "read-video").contains(progress.path("stage").asText()),
                "Gemini部署预检已产生读取或写作结果");
        int expected = request.path("input").path("expectedEpisodes").size();
        check(integerIs(progress, "totalEpisodes", expected) && progress.path("episodeStages").isArray()
                && progress.path("episodeStages").size() == expected,
                "Gemini部署预检恢复选集范围不同");
        var seen = new HashSet<Integer>();
        for (JsonNode episode : progress.path("episodeStages"))
            check(episode.path("episode").isIntegralNumber() && seen.add(episode.path("episode").asInt())
                    && OutlineWorkflowApplication.integerList(request.path("input").path("expectedEpisodes"))
                        .contains(episode.path("episode").asInt())
                    && Set.of("queued", "read-video").contains(episode.path("stage").asText()),
                    "Gemini部署预检隐藏了实际分集阶段");

        JsonNode manifest = state.path("executionManifest");
        check(manifest.isObject() && "outline-execution-config-v1".equals(manifest.path("schema").asText())
                && "gemini-native".equals(manifest.path("engine").asText())
                && "desktop-agent-v1".equals(manifest.path("profile").asText())
                && request.path("nativeWorkflowProfile").equals(manifest.path("sourceWorkflowProfile"))
                && "source-tools-parallel-drafts-local-repair-core-last".equals(manifest.path("planVersion").asText())
                && state.path("runtimeFingerprint").equals(manifest.path("runtimeFingerprint"))
                && state.path("sourceManifestSHA256").asText().matches("[a-f0-9]{64}")
                && state.path("sourceManifestSHA256").equals(manifest.path("sourceManifestSHA256"))
                && manifest.path("gatewayObservations").isArray() && manifest.path("gatewayObservations").isEmpty(),
                "Gemini部署预检恢复缺实际配置与未调用来源证明");
        for (String name : List.of("videoReader", "outlineWriter", "coreWriter")) {
            JsonNode role = manifest.path("roles").path(name);
            check(model.equals(role.path("model").asText())
                    && request.path("effort").equals(role.path("requestedEffort"))
                    && "provider_default".equals(role.path("effectiveEffort").asText())
                    && "gemini-generate-content".equals(role.path("transport").asText())
                    && request.path("nativeGatewayTransportRoute").equals(role.path("networkRoute"))
                    && providerOriginAllowed(role.path("providerOrigin").asText())
                    && ("/v1beta/models/" + model + ":generateContent").equals(role.path("endpoint").asText()),
                    "Gemini部署预检恢复改变了模型、强度或网络来源");
        }
        JsonNode media = manifest.path("media");
        check("complete-original-mp4-with-audio".equals(media.path("input").asText())
                && media.path("localFramesExtracted").isNull()
                && "complete-original-mp4-with-audio-and-original-identity-png".equals(media.path("writerInput").asText())
                && booleanIs(media, "supplementalOriginalImages", true)
                && request.path("nativeVideoMediaProfile").equals(media.path("mediaProfile"))
                && booleanIs(media, "originalMP4Preserved", true) && booleanIs(media, "originalMP4Submitted", true)
                && integerIs(media, "requestedFps", 2)
                && "MEDIA_RESOLUTION_HIGH".equals(media.path("requestedResolution").asText())
                && booleanIs(media, "providerSamplingVerified", false)
                && booleanIs(media, "providerCompleteVideoReadVerified", false)
                && integerIs(manifest, "tolerancePercent", request.path("tolerancePercent").asInt(-1))
                && manifest.path("templateNetCharacters").equals(((ObjectNode) state).arrayNode().add(50).add(200).add(500))
                && booleanIs(manifest, "modelReviewPerformed", false)
                && booleanIs(manifest, "programValidationOnly", true)
                && booleanIs(manifest, "contentRevisionEnabled", true)
                && integerIs(manifest, "authorConcurrency", 6) && integerIs(manifest, "readerConcurrency", 4),
                "Gemini部署预检恢复改变了媒体或质量要求");
        exactElapsed(state);
    }

    private static boolean emptyGeminiPreview(JsonNode request, JsonNode preview) {
        if (!preview.isObject() || preview.size() != 6
                || !request.path("kind").equals(preview.path("kind"))
                || !request.path("title").equals(preview.path("title"))) return false;
        for (String field : List.of("episodes", "characters", "events", "notes"))
            if (!preview.path(field).isArray() || !preview.path(field).isEmpty()) return false;
        return true;
    }

    static ObjectNode deploymentRecovery(OutlineJob job, JsonNode rejected, JsonNode source, String target) {
        JsonNode request = request(job);
        String profile = request.path("nativeWorkflowProfile").asText();
        configuredDeploymentRecovery(job, true, profile, migrationModel(profile), migrationEffort(profile),
                "codex-outline-v1", target);
        check(rejected.isArray() && !rejected.isEmpty() && rejected.size() < 6, "零调用预检链缺失或超限");
        ObjectNode cursor = request.deepCopy(); double elapsed = 0;
        for (JsonNode saved : rejected) {
            zeroCallDeploymentProof(cursor, saved, target); elapsed += exactElapsed(saved);
            check(cursor.path("revision").asInt() > 0, "零调用预检链没有认证原运行");
            cursor = deploymentPredecessor(cursor);
        }
        check(source.isObject() && OutlineCodexHashes.runId(cursor).equals(source.path("runId").asText())
                && cursor.path("jobId").equals(source.path("jobId"))
                && cursor.path("revision").equals(source.path("revision"))
                && cursor.path("inputFingerprint").equals(source.path("inputFingerprint")), "零调用预检链原运行身份不同");
        OutlineCodexNativeVideoProfile.verifyRuntime(cursor, source);
        check(List.of("failed", "needs_review", "stopped").contains(source.path("status").asText())
                && booleanIs(source, "quiescent", true) && integerIs(source, "ownedProcessCount", 0),
                "零调用预检链原运行尚未完全静止");
        // A proof may not charge a previously accounted run a second time.
        var accounted = new HashSet<String>();
        accounted.add(source.path("runId").asText());
        for (JsonNode saved : rejected) accounted.add(saved.path("runId").asText());
        for (JsonNode history : job.payload().path(HISTORY)) {
            check(!accounted.contains(history.path("priorRunId").asText())
                    && !accounted.contains(history.path("deploymentRecoveryProof").path("sourceRunId").asText()),
                    "原运行已经计入历史耗时，不能重复恢复记账");
            for (JsonNode saved : history.path("deploymentRecoveryProof").path("rejectedRuns"))
                check(!accounted.contains(saved.path("runId").asText()), "预检运行已经计入历史耗时，不能重复恢复记账");
        }
        elapsed += exactElapsed(source);
        ObjectNode result = ((ObjectNode) job.payload()).objectNode().put("profile", DEPLOYMENT_RECOVERY)
                .put("targetRuntimeFingerprint", target).put("elapsedIncrementSeconds", elapsed)
                .put("sourceRunId", source.path("runId").asText()).put("sourceRevision", source.path("revision").asInt())
                .put("sourceInputFingerprint", source.path("inputFingerprint").asText())
                .put("oldApprovalsReused", false).put("sourceFactsManuallyChanged", false);
        result.set("rejectedRuns", rejected.deepCopy()); result.set("sourceState", source.deepCopy());
        result.set("pipelineProgress", rejected.get(0).path("pipelineProgress").deepCopy());
        return result;
    }

    private static double exactElapsed(JsonNode state) {
        JsonNode progress = state.path("pipelineProgress");
        check(progress.path("elapsedSeconds").isNumber() && Double.isFinite(progress.path("elapsedSeconds").asDouble())
                && progress.path("elapsedSeconds").asDouble() >= 0, "真实运行累计耗时无效");
        try {
            Instant started = Instant.parse(progress.path("startedAt").asText());
            Instant created = Instant.parse(state.path("createdAt").asText());
            Instant updated = Instant.parse(state.path("updatedAt").asText());
            check(!created.isAfter(started) && !updated.isBefore(started), "真实运行时间顺序无效");
            Duration duration = Duration.between(started, updated);
            return Math.max(progress.path("elapsedSeconds").asDouble(), duration.getSeconds() + duration.getNano() / 1_000_000_000.0);
        } catch (BusinessException failure) { throw failure; }
        catch (RuntimeException invalid) { throw new BusinessException(409, "真实运行时间记录缺失或无效"); }
    }

    private static boolean booleanIs(JsonNode node, String field, boolean expected) {
        return node.path(field).isBoolean() && node.path(field).asBoolean() == expected;
    }

    private static boolean integerIs(JsonNode node, String field, int expected) {
        return node.path(field).isIntegralNumber() && node.path(field).canConvertToInt() && node.path(field).asInt() == expected;
    }


    static void markDesktopSourceTransition(OutlineJob job, JsonNode proof, String configuredProfile) {
        JsonNode request = request(job);
        if ((!desktopMaxProfile(configuredProfile) && !OutlineCodexNativeVideoProfile.GEMINI_4_WRITER_PROFILE.equals(configuredProfile))
                || configuredProfile.equals(request.path("nativeWorkflowProfile").asText())) return;
        check(desktopSourceTransition(job, request, configuredProfile) || desktopGemini4Transition(job, request, configuredProfile), "只能转换已停止的桌面原视频读取角色");
        check(proof.isObject(), "来源角色转换需要正常运行证明");
        proof(job, proof);
        ((ObjectNode) proof).put(DESKTOP_SOURCE_TARGET, configuredProfile);
    }

    private static boolean desktopSourceTransition(OutlineJob job, JsonNode request, String targetProfile) {
        boolean permitted = OutlineCodexNativeVideoProfile.GPT_DESKTOP_SOURCE_PROFILE.equals(targetProfile)
                && desktopEffortMapping(job.payload(), request)
                || OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(targetProfile)
                    && (desktopGptRequest(job.payload(), request) || desktopEffortMapping(job.payload(), request));
        return permitted && List.of("failed", "stopped").contains(job.status()) && job.workerToken() == null
                && "original".equals(job.kind()) && job.sourceJobId() == null
                && "max".equals(request.path("effort").asText());
    }

    private static boolean desktopMaxProfile(String profile) {
        return OutlineCodexNativeVideoProfile.GPT_DESKTOP_SOURCE_PROFILE.equals(profile)
                || OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(profile);
    }

    private static String migrationModel(String profile) {
        return OutlineCodexNativeVideoProfile.isGeminiWriterProfile(profile)
                ? OutlineCodexNativeVideoProfile.geminiWriterModel(profile) : "gpt-6.1-sol";
    }

    private static String migrationEffort(String profile) {
        return OutlineCodexNativeVideoProfile.isGeminiWriterProfile(profile)
                ? "provider_default" : desktopMaxProfile(profile) ? "max" : "ultra";
    }

    private static boolean desktopGemini4Transition(OutlineJob job, JsonNode request, String targetProfile) {
        return OutlineCodexNativeVideoProfile.GEMINI_4_WRITER_PROFILE.equals(targetProfile)
                && OutlineCodexNativeVideoProfile.GEMINI_FLASH_WRITER_PROFILE.equals(request.path("nativeWorkflowProfile").asText())
                && desktopGeminiWriterRequest(job.payload(), request)
                && List.of("failed", "stopped").contains(job.status()) && job.workerToken() == null
                && "original".equals(job.kind()) && job.sourceJobId() == null;
    }

    private static boolean desktopGeminiWriterRequest(JsonNode payload, JsonNode request) {
        String profile = request.path("nativeWorkflowProfile").asText();
        if (!OutlineCodexNativeVideoProfile.isGeminiWriterProfile(profile)) return false;
        String model = OutlineCodexNativeVideoProfile.geminiWriterModel(profile);
        return "codex-v1".equals(payload.path("executionEngine").asText())
                && profile.equals(payload.path("codexNativeVideoProfile").path("id").asText())
                && "desktop-agent-v1".equals(request.path("desktopAgentWorkflow").asText())
                && "gemini-native".equals(request.path("actualEngine").asText())
                && "original".equals(request.path("kind").asText())
                && model.equals(payload.path("codexModel").asText())
                && model.equals(request.path("model").asText())
                && "provider_default".equals(payload.path("codexEffort").asText())
                && "provider_default".equals(request.path("effort").asText())
                && model.equals(request.path("nativeSourceModel").asText())
                && "provider_default".equals(request.path("nativeSourceEffort").asText())
                && "native-video-fps2-high-v1".equals(request.path("nativeVideoMediaProfile").asText());
    }

    private static boolean desktopFlashRequest(JsonNode payload, JsonNode request) {
        return "codex-v1".equals(payload.path("executionEngine").asText())
                && OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(
                    payload.path("codexNativeVideoProfile").path("id").asText())
                && OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(
                    request.path("nativeWorkflowProfile").asText())
                && "desktop-agent-v1".equals(request.path("desktopAgentWorkflow").asText())
                && "original".equals(request.path("kind").asText())
                && "gpt-6.1-sol".equals(payload.path("codexModel").asText())
                && "gpt-6.1-sol".equals(request.path("model").asText())
                && "max".equals(payload.path("codexEffort").asText())
                && "max".equals(request.path("effort").asText())
                && OutlineCodexNativeVideoProfile.GEMINI_FLASH_SOURCE_MODEL.equals(request.path("nativeSourceModel").asText())
                && "provider_default".equals(request.path("nativeSourceEffort").asText())
                && "native-video-fps2-high-v1".equals(request.path("nativeVideoMediaProfile").asText());
    }

    private static boolean desktopGptRequest(JsonNode payload, JsonNode request) {
        return "codex-v1".equals(payload.path("executionEngine").asText())
                && OutlineCodexNativeVideoProfile.GPT_DESKTOP_SOURCE_PROFILE.equals(
                    payload.path("codexNativeVideoProfile").path("id").asText())
                && OutlineCodexNativeVideoProfile.GPT_DESKTOP_SOURCE_PROFILE.equals(
                    request.path("nativeWorkflowProfile").asText())
                && "desktop-agent-v1".equals(request.path("desktopAgentWorkflow").asText())
                && "original".equals(request.path("kind").asText())
                && "gpt-6.1-sol".equals(payload.path("codexModel").asText())
                && "gpt-6.1-sol".equals(request.path("model").asText())
                && "max".equals(payload.path("codexEffort").asText())
                && "max".equals(request.path("effort").asText())
                && "gpt-6.1-sol".equals(request.path("nativeSourceModel").asText())
                && "max".equals(request.path("nativeSourceEffort").asText())
                && "gpt-local-frames-asr-v1".equals(request.path("nativeVideoMediaProfile").asText());
    }

    private static ObjectNode publicProof(JsonNode state, ObjectNode context) {
        ObjectNode safe = context.objectNode();
        for (String field : List.of("runId", "jobId", "revision", "inputFingerprint", "kind", "status", "progress",
                "result", "receipt", "mapping", "issues", "preview", "quiescent", "ownedProcessCount",
                "budgetSeconds", "maxModelCalls", "threadId", "turnId", "modelCalls", "createdAt", "updatedAt",
                "runtimeVersion", "runtimeFingerprint", "sourceManifestSHA256", "executionManifest", "pipelineProgress",
                "desktopAgentWorkflow", "actualEngine", "desktopMediaReads", "desktopAgentSessions", "desktopRepairs"))
            if (state.has(field)) safe.set(field, state.get(field).deepCopy());
        return safe;
    }

    private static void check(boolean valid, String message) {
        if (!valid) throw new BusinessException(409, message);
    }
}
