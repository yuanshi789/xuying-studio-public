package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.springframework.web.multipart.MultipartFile;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Locale;

/** 持久原视频工作流及执行器路由；旧任务继续其原有协议。 */
public final class OutlineCodexNativeVideoProfile {
    public static final String DESKTOP_AGENT_PROFILE = "desktop-agent-v1";
    public static final String GPT_DESKTOP_SOURCE_PROFILE = "original-gpt-media-desktop-v1";
    public static final String GEMINI_FLASH_DESKTOP_SOURCE_PROFILE = "original-gemini-flash-desktop-v1";
    public static final String GEMINI_FLASH_WRITER_PROFILE = "original-gemini-flash-writer-v1";
    public static final String GEMINI_FLASH_SOURCE_MODEL = "gemini-3.8-flash-high";
    /** Gemini 4 writer identity; old Gemini 3.8 receipts remain immutable. */
    public static final String GEMINI_4_WRITER_PROFILE = "original-gemini-4-writer-v1";
    public static final String GEMINI_4_SOURCE_MODEL = "gemini-4-argon-high";
    /** Independent replacement writer identity using the current Gemini 3.8 model. */
    public static final String REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE = "replacement-gemini-3.8-writer-v1";
    public static final String REPLACEMENT_GEMINI_4_WRITER_PROFILE = "replacement-gemini-4-writer-v1";
    public static final String GPT_MEDIA_PROFILE = "gpt-local-frames-asr-v1";
    public static final String PROFILE = "original-native-mp4-gemini-gpt-v1";
    public static final String ALL_GEMINI_PROFILE = "original-native-mp4-all-gemini-v1";
    public static final String ONE_PASS_PROFILE = "original-native-mp4-gemini-gpt-one-pass-v1";
    /** Current evidence-flow profile: one native source read, bounded supplement, GPT author. */
    public static final String EVIDENCE_FLOW_PROFILE = "original-native-mp4-gemini-gpt-evidence-flow-v1";
    // Historical protocol identifiers for receipt and retry checks only; never select them for new work.
    public static final String GPT_DELIVERY_FLOW_PROFILE = "original-native-gpt-delivery-source-flow-v1";
    public static final String GEMINI_ID_FLOW_PROFILE = "original-native-mp4-gemini-gpt-id-source-flow-v1";
    /** Name used in historical local-media fixtures for the original Gemini evidence-flow identity. */
    static final String LEGACY_EVIDENCE_FLOW_PROFILE = EVIDENCE_FLOW_PROFILE;
    private static final String LOCAL_MEDIA_FLOW_PROFILE = "original-native-gpt-local-media-evidence-flow-v1";
    public static final String EVIDENCE_PLAN = "typed-cast-evidence-v3";
    private static final String PREVIOUS_EVIDENCE_PLAN = "lean-timed-evidence-v2";
    /** Replacement has its own native route and may never inherit the original-video route. */
    public static final String REPLACEMENT_CANONICAL_PROFILE = "replacement-native-canonical-hybrid-v1";
    public static final String PAYLOAD_FIELD = "codexNativeVideoProfile";
    public static final String REQUEST_FIELD = "nativeWorkflowProfile";
    public static final String LEGACY_ROUTE = "legacy";
    public static final String NATIVE_ROUTE = "native-original-v1";
    public static final String NATIVE_REPLACEMENT_ROUTE = "native-replacement-v1";
    public static final long MAX_VIDEO_BYTES = 100L * 1024 * 1024;
    private static final List<String> LEGACY_FLAGS = List.of("originalFactDecisions", "originalLeanAuthorBody",
            "originalDesktopOCR", "originalJointAuthor", "originalNativeFramePresentation",
            "originalSubtitleStripNavigation", "originalDesktopPromptCompact", "originalDesktopDenseAuto",
            "originalDraftAhead", "originalDomainReviewParallel", "originalBoundedDirectReview",
            "originalBoundedDirectAuthor", "originalBoundedParallelAuthor");

    private OutlineCodexNativeVideoProfile() { }

    private static ObjectNode options(ObjectNode context, String profile) {
        ObjectNode fields = context.objectNode();
        if (REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE.equals(profile)) return fields
                .put("originalNativeVideoEvidence", false).put("originalNativeAllGemini", false)
                .put("actualEngine", "gemini-native")
                .put("replacementNativeCanonicalHybrid", true).put("replacementWorkflowProfile", REPLACEMENT_CANONICAL_PROFILE)
                .put("replacementPlanVersion", "canonical-map-then-narrative-v1").put("replacementTargetScope", "explicit-rule-union")
                .put("nativeGatewayTransportRoute", "direct_https").put("useModelForReplacementBody", true).put("maxContentRepairRounds", 1);
        if (REPLACEMENT_GEMINI_4_WRITER_PROFILE.equals(profile)) return fields
                .put("desktopAgentWorkflow", DESKTOP_AGENT_PROFILE).put("actualEngine", "gemini-native")
                .put("replacementNativeCanonicalHybrid", true).put("replacementWorkflowProfile", REPLACEMENT_CANONICAL_PROFILE)
                .put("replacementPlanVersion", "canonical-map-then-narrative-v1").put("replacementTargetScope", "explicit-rule-union")
                .put("nativeGatewayTransportRoute", "direct_https").put("useModelForReplacementBody", true).put("maxContentRepairRounds", 1);
        if (REPLACEMENT_CANONICAL_PROFILE.equals(profile))
            return fields.put("replacementNativeCanonicalHybrid", true)
                    .put("replacementWorkflowProfile", REPLACEMENT_CANONICAL_PROFILE)
                    .put("replacementPlanVersion", "canonical-map-then-narrative-v1")
                    .put("replacementTargetScope", "explicit-rule-union")
                    .put("nativeGatewayTransportRoute", "direct_https")
                    .put("useModelForReplacementBody", true)
                    .put("maxContentRepairRounds", 1);
        LEGACY_FLAGS.forEach(name -> fields.put(name, false));
        if (GPT_DESKTOP_SOURCE_PROFILE.equals(profile)) return fields
                .put("desktopAgentWorkflow", DESKTOP_AGENT_PROFILE)
                .put("originalNativeVideoEvidence", true).put("originalNativeAllGemini", false)
                .put("originalNativeOnePass", false).put("nativeVideoMediaProfile", GPT_MEDIA_PROFILE)
                .put("nativeSourceModel", "gpt-6.1-sol").put("nativeSourceEffort", "max")
                .put("workflowPlanVersion", EVIDENCE_PLAN).put("sourceSupplementLimit", 1)
                .put("modelGlobalConcurrency", 4).put("reviewConcurrency", 4)
                .put("nativeGatewayTransportRoute", "direct_https");
        if (GEMINI_FLASH_WRITER_PROFILE.equals(profile) || GEMINI_4_WRITER_PROFILE.equals(profile)) fields.put("actualEngine", "gemini-native");
        if (GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(profile) || GEMINI_FLASH_WRITER_PROFILE.equals(profile)
                || GEMINI_4_WRITER_PROFILE.equals(profile)) {
            fields
                .put("desktopAgentWorkflow", DESKTOP_AGENT_PROFILE)
                .put("originalNativeVideoEvidence", true).put("originalNativeAllGemini", isGeminiWriterProfile(profile))
                .put("originalNativeOnePass", false).put("nativeVideoMediaProfile", "native-video-fps2-high-v1")
                .put("nativeSourceModel", GEMINI_4_WRITER_PROFILE.equals(profile) ? GEMINI_4_SOURCE_MODEL : GEMINI_FLASH_SOURCE_MODEL).put("nativeSourceEffort", "provider_default")
                .put("workflowPlanVersion", EVIDENCE_PLAN).put("sourceSupplementLimit", 1)
                .put("modelGlobalConcurrency", 4).put("reviewConcurrency", 4)
                .put("nativeGatewayTransportRoute", "direct_https");
            return fields;
        }
        if (ALL_GEMINI_PROFILE.equals(profile)) fields.put("originalNativeAllGemini", true);
        if (ONE_PASS_PROFILE.equals(profile)) fields.put("originalNativeOnePass", true)
                .put("originalNativeAllGemini", false).put("nativeVideoMediaProfile", "native-video-fps2-high-v1");
        if (EVIDENCE_FLOW_PROFILE.equals(profile)) fields.put("originalNativeOnePass", true)
                .put("originalNativeAllGemini", false).put("nativeVideoMediaProfile", "native-video-fps2-high-v1")
                .put("workflowPlanVersion", EVIDENCE_PLAN)
                .put("sourceSupplementLimit", 1).put("modelGlobalConcurrency", 4);
        return fields.put("originalNativeVideoEvidence", true).put("nativeSourceModel", "gemini-3.1-pro-low")
                .put("nativeSourceEffort", "provider_default").put("reviewConcurrency", 4);
    }

    /** Historical frozen options may be read for proof; only an explicit upgrade replaces them. */
    private static ObjectNode frozenOptions(ObjectNode context, String profile, JsonNode frozen) {
        ObjectNode fields = options(context, profile);
        if (EVIDENCE_FLOW_PROFILE.equals(profile)) {
            String plan = frozen.path("workflowPlanVersion").asText();
            check(EVIDENCE_PLAN.equals(plan) || PREVIOUS_EVIDENCE_PLAN.equals(plan), "证据流计划版本不受支持");
            fields.put("workflowPlanVersion", plan);
        }
        return fields;
    }

    static void upgradeEvidenceOptions(ObjectNode payload) {
        JsonNode saved = snapshot(payload);
        check(saved != null && (EVIDENCE_FLOW_PROFILE.equals(saved.path("id").asText())
                || GPT_DESKTOP_SOURCE_PROFILE.equals(saved.path("id").asText())
                || GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(saved.path("id").asText())), "升级需要原视频证据流快照");
        ((ObjectNode) saved).set("options", options(payload, saved.path("id").asText()));
    }


    /** Explicit desktop source-role migration after authenticated terminal proof. */
    static void upgradeDesktopGptSource(ObjectNode payload) {
        JsonNode saved = snapshot(payload);
        check(saved != null && EVIDENCE_FLOW_PROFILE.equals(saved.path("id").asText()),
                "转换需要原Gemini桌面证据流快照");
        ((ObjectNode) saved).put("id", GPT_DESKTOP_SOURCE_PROFILE)
                .set("options", options(payload, GPT_DESKTOP_SOURCE_PROFILE));
        payload.put("codexEffort", "max");
    }

    /** Explicit complete-video Flash source migration; old frozen roles stay readable. */
    static void upgradeDesktopGeminiFlashSource(ObjectNode payload) {
        JsonNode saved = snapshot(payload);
        check(saved != null && (GPT_DESKTOP_SOURCE_PROFILE.equals(saved.path("id").asText())
                || EVIDENCE_FLOW_PROFILE.equals(saved.path("id").asText())), "转换需要原桌面来源快照");
        ((ObjectNode) saved).put("id", GEMINI_FLASH_DESKTOP_SOURCE_PROFILE)
                .set("options", options(payload, GEMINI_FLASH_DESKTOP_SOURCE_PROFILE));
        payload.put("codexEffort", "max");
    }

    private static boolean supportedProfile(String profile) {
        return PROFILE.equals(profile) || ALL_GEMINI_PROFILE.equals(profile) || ONE_PASS_PROFILE.equals(profile)
                || EVIDENCE_FLOW_PROFILE.equals(profile) || GPT_DESKTOP_SOURCE_PROFILE.equals(profile)
                || GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(profile) || GEMINI_FLASH_WRITER_PROFILE.equals(profile)
                || GEMINI_4_WRITER_PROFILE.equals(profile)
                || REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE.equals(profile)
                || REPLACEMENT_GEMINI_4_WRITER_PROFILE.equals(profile)
                || REPLACEMENT_CANONICAL_PROFILE.equals(profile);
    }

    private static boolean modelMatches(String profile, String model, String effort) {
        if (isGeminiWriterProfile(profile) || isGeminiReplacementProfile(profile))
            return geminiWriterModel(profile).equals(model) && "provider_default".equals(effort);
        if (GPT_DESKTOP_SOURCE_PROFILE.equals(profile) || GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(profile))
            return "gpt-6.1-sol".equals(model) && "max".equals(effort);
        if (REPLACEMENT_CANONICAL_PROFILE.equals(profile))
            return "gpt-6.1-sol".equals(model) && "ultra".equals(effort);
        if (ALL_GEMINI_PROFILE.equals(profile))
            return "gemini-3.1-pro-low".equals(model) && "provider_default".equals(effort);
        return (PROFILE.equals(profile) || ONE_PASS_PROFILE.equals(profile) || EVIDENCE_FLOW_PROFILE.equals(profile))
                && "gpt-6.1-sol".equals(model) && "ultra".equals(effort);
    }

    public static void freeze(ObjectNode payload, String kind, String configured, String fingerprint) {
        if (!"original".equals(kind) && !"replacement".equals(kind)) return;
        if (configured == null || configured.isBlank() || LEGACY_ROUTE.equals(configured)) return;
        check(supportedProfile(configured), "原视频工作流配置不受支持");
        check(("original".equals(kind) && !isReplacementProfile(configured))
                || ("replacement".equals(kind) && isReplacementProfile(configured)),
                "工作流版本与任务类型不匹配");
        check("codex-v1".equals(payload.path("executionEngine").asText()), "原视频工作流需要Codex执行器");
        check(modelMatches(configured, payload.path("codexModel").asText(), payload.path("codexEffort").asText()),
                "原视频正文模型与持久工作流版本不匹配");
        check(fingerprint != null && fingerprint.matches("[a-f0-9]{64}"), "原视频工作流缺少代码指纹");
        String route = isReplacementProfile(configured) ? NATIVE_REPLACEMENT_ROUTE : NATIVE_ROUTE;
        ObjectNode snapshot = payload.objectNode().put("id", configured).put("runtimeFingerprint", fingerprint)
                .put("runnerRoute", route);
        snapshot.set("options", options(payload, configured));
        if (payload.has(PAYLOAD_FIELD)) {
            check(snapshot.equals(payload.get(PAYLOAD_FIELD)), "原视频任务已经冻结其他执行版本");
            return;
        }
        payload.set(PAYLOAD_FIELD, snapshot);
    }

    private static JsonNode snapshot(JsonNode payload) {
        JsonNode saved = payload.get(PAYLOAD_FIELD);
        if (saved == null) return null;
        String profile = saved.path("id").asText();
        String route = isReplacementProfile(profile) ? NATIVE_REPLACEMENT_ROUTE : NATIVE_ROUTE;
        check(saved.isObject() && saved.size() == 4 && supportedProfile(profile)
                && route.equals(saved.path("runnerRoute").asText())
                && saved.path("runtimeFingerprint").isTextual()
                && saved.path("runtimeFingerprint").asText().matches("[a-f0-9]{64}"), "原视频任务快照无效");
        check(saved.path("options").equals(frozenOptions((ObjectNode) saved, profile, saved.path("options"))), "原视频角色或工作流选项已经变化");
        check(modelMatches(profile, payload.path("codexModel").asText(), payload.path("codexEffort").asText()),
                "持久原视频正文模型已经变化");
        return saved;
    }

    public static String route(JsonNode payload) {
        JsonNode saved = snapshot(payload);
        check(saved != null, "任务没有冻结原生工作流版本，禁止回退旧执行器");
        return saved.path("runnerRoute").asText();
    }

    /** Cleanup may remove files for an old completed task, but never resumes it. */
    public static boolean hasFrozenSnapshot(JsonNode payload) {
        return payload != null && payload.path(PAYLOAD_FIELD).isObject();
    }

    /** A valid historical native snapshot may still need runner cleanup. */
    public static boolean hasValidFrozenSnapshot(JsonNode payload) {
        if (payload == null || !payload.isObject()) return false;
        try {
            String route = route(payload);
            return NATIVE_ROUTE.equals(route) || NATIVE_REPLACEMENT_ROUTE.equals(route);
        } catch (BusinessException invalid) {
            return false;
        }
    }

    /** Only the currently deployed native profiles may execute new work. */
    public static boolean isRunnableNative(JsonNode payload) {
        if (payload == null || !payload.isObject()) return false;
        try {
            JsonNode saved = snapshot(payload);
            if (saved == null) return false;
            String profile = saved.path("id").asText();
            return (EVIDENCE_FLOW_PROFILE.equals(profile)
                    && EVIDENCE_PLAN.equals(saved.path("options").path("workflowPlanVersion").asText()))
                    || GPT_DESKTOP_SOURCE_PROFILE.equals(profile)
                    || GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(profile) || GEMINI_FLASH_WRITER_PROFILE.equals(profile)
                    || GEMINI_4_WRITER_PROFILE.equals(profile) || REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE.equals(profile)
                    || REPLACEMENT_GEMINI_4_WRITER_PROFILE.equals(profile)
                    || REPLACEMENT_CANONICAL_PROFILE.equals(profile);
        } catch (BusinessException invalid) {
            return false;
        }
    }

    public static String validateRoute(String route) {
        check(LEGACY_ROUTE.equals(route) || NATIVE_ROUTE.equals(route) || NATIVE_REPLACEMENT_ROUTE.equals(route), "执行器路由不受支持");
        return route;
    }

    public static void copyToRequest(JsonNode payload, String kind, ObjectNode request) {
        JsonNode saved = snapshot(payload);
        if (saved == null) return;
        check(("original".equals(kind) && !isReplacementProfile(saved.path("id").asText()))
                || ("replacement".equals(kind) && isReplacementProfile(saved.path("id").asText())),
                "任务类型与持久工作流版本不匹配");
        request.set(REQUEST_FIELD, saved.get("id").deepCopy());
        request.set("runnerRoute", saved.get("runnerRoute").deepCopy());
        request.set("expectedRuntimeFingerprint", saved.get("runtimeFingerprint").deepCopy());
        saved.path("options").fields().forEachRemaining(entry -> request.set(entry.getKey(), entry.getValue().deepCopy()));
        if (payload.has("modelTransition")) {
            check(GEMINI_4_WRITER_PROFILE.equals(saved.path("id").asText())
                    && modelTransition((ObjectNode) payload).equals(payload.path("modelTransition")), "模型转换凭证不一致");
            request.set("modelTransition", payload.path("modelTransition").deepCopy());
        }
    }

    public static String requestRoute(JsonNode request) {
        if (!request.has(REQUEST_FIELD)) {
            throw new BusinessException(409, "原视频请求没有冻结原生工作流版本，禁止回退旧执行器");
        }
        String profile = request.path(REQUEST_FIELD).asText();
        String route = isReplacementProfile(profile) ? NATIVE_REPLACEMENT_ROUTE : NATIVE_ROUTE;
        check(supportedProfile(profile) && (("original".equals(request.path("kind").asText()) && !isReplacementProfile(profile))
                || ("replacement".equals(request.path("kind").asText()) && isReplacementProfile(profile)))
                && route.equals(request.path("runnerRoute").asText())
                && (isDesktopAgent(request)
                    ? (isGeminiWriter(request) ? modelMatches(profile, request.path("model").asText(), request.path("effort").asText())
                        : "gpt-6.1-sol".equals(request.path("model").asText()) && "max".equals(request.path("effort").asText()))
                    : modelMatches(profile, request.path("model").asText(), request.path("effort").asText()))
                && request.path("expectedRuntimeFingerprint").asText().matches("[a-f0-9]{64}"), "原视频请求版本或角色无效");
        ObjectNode expected = frozenOptions((ObjectNode) request, profile, request);
        expected.fields().forEachRemaining(entry -> check(entry.getValue().equals(request.get(entry.getKey())),
                "原视频请求选项无效：" + entry.getKey()));
        if (request.has("modelTransition")) check(GEMINI_4_WRITER_PROFILE.equals(profile)
                && modelTransition((ObjectNode) request).equals(request.path("modelTransition")), "模型转换凭证无效");
        check(ALL_GEMINI_PROFILE.equals(profile) || ONE_PASS_PROFILE.equals(profile) || EVIDENCE_FLOW_PROFILE.equals(profile)
                || GPT_DESKTOP_SOURCE_PROFILE.equals(profile) || GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(profile) || GEMINI_FLASH_WRITER_PROFILE.equals(profile)
                || GEMINI_4_WRITER_PROFILE.equals(profile) || REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE.equals(profile)
                || !request.has("originalNativeAllGemini"),
                "旧原视频请求不能切换全Gemini角色");
        check(ONE_PASS_PROFILE.equals(profile) || EVIDENCE_FLOW_PROFILE.equals(profile) || GPT_DESKTOP_SOURCE_PROFILE.equals(profile)
                || GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(profile) || GEMINI_FLASH_WRITER_PROFILE.equals(profile)
                || GEMINI_4_WRITER_PROFILE.equals(profile) || REPLACEMENT_GEMINI_4_WRITER_PROFILE.equals(profile) || !request.has("originalNativeOnePass"),
                "旧原视频请求不能切换一次生成流程");
        if (REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE.equals(profile))
            check(!request.has("nativeSourceModel") && !request.has("nativeSourceEffort")
                    && request.path("originalNativeVideoEvidence").isBoolean() && !request.path("originalNativeVideoEvidence").asBoolean()
                    && request.path("originalNativeAllGemini").isBoolean() && !request.path("originalNativeAllGemini").asBoolean()
                    && !request.has("nativeVideoMediaProfile") && !request.has("originalNativeOnePass")
                    && !request.has("desktopAgentWorkflow"),
                    "替换工作流不能继承原视频读取角色");
        else if (isReplacementProfile(profile))
            check(!request.has("nativeSourceModel") && !request.has("nativeSourceEffort")
                    && !request.has("originalNativeVideoEvidence") && !request.has("originalNativeOnePass"),
                    "替换工作流不能继承原视频读取角色");
        return route;
    }

    public static boolean isOnePass(JsonNode request) {
        requestRoute(request);
        return ONE_PASS_PROFILE.equals(request.path(REQUEST_FIELD).asText());
    }

    public static boolean isEvidenceFlow(JsonNode request) {
        requestRoute(request);
        return EVIDENCE_FLOW_PROFILE.equals(request.path(REQUEST_FIELD).asText());
    }

    public static boolean isGeminiIdFlow(JsonNode request) {
        return GEMINI_ID_FLOW_PROFILE.equals(request.path(REQUEST_FIELD).asText());
    }

    public static boolean isLocalMediaFlow(JsonNode request) {
        String profile = request.path(REQUEST_FIELD).asText();
        return GPT_DELIVERY_FLOW_PROFILE.equals(profile) || LOCAL_MEDIA_FLOW_PROFILE.equals(profile);
    }

    public static boolean isProgramDeliveryProfile(JsonNode request) {
        requestRoute(request);
        return isOnePass(request) || isEvidenceFlow(request);
    }

    public static boolean isNativeReplacement(JsonNode request) {
        requestRoute(request);
        return isReplacementProfile(request.path(REQUEST_FIELD).asText());
    }

    public static void verifyPersistedRequest(JsonNode payload, String kind, JsonNode request) {
        JsonNode saved = snapshot(payload);
        check(saved != null, "历史任务没有冻结原生工作流版本，不能继续执行");
        check(kind.equals(request.path("kind").asText()) && saved.path("runnerRoute").asText().equals(requestRoute(request))
                && saved.path("id").equals(request.path(REQUEST_FIELD))
                && payload.path("modelTransition").equals(request.path("modelTransition"))
                && saved.path("runtimeFingerprint").equals(request.path("expectedRuntimeFingerprint")), "持久原视频请求不属于任务快照");
    }

    public static void verifyRuntime(JsonNode request, JsonNode state) {
        if (isDesktopAgent(request)) {
            requestRoute(request);
            check(request.path("expectedRuntimeFingerprint").equals(state.path("runtimeFingerprint"))
                    && request.path("configVersion").equals(state.path("runtimeVersion"))
                    && DESKTOP_AGENT_PROFILE.equals(state.path("desktopAgentWorkflow").asText())
                    && (isGeminiWriter(request) ? "gemini-native" : "codex-app-server").equals(state.path("actualEngine").asText()), "桌面代理实际运行版本不匹配");
            if ("completed".equals(state.path("status").asText())) {
                JsonNode receipt = state.path("receipt");
                check(DESKTOP_AGENT_PROFILE.equals(receipt.path("profile").asText())
                        && (isGeminiWriter(request) ? "gemini-native" : "codex-app-server").equals(receipt.path("actualEngine").asText())
                        && receipt.path("runtimeFingerprint").equals(request.path("expectedRuntimeFingerprint"))
                        && receipt.path("model").equals(request.path("model"))
                        && receipt.path("effort").equals(request.path("effort")), "桌面代理交付运行凭证不匹配");
            }
            return;
        }
        OutlineCodexSourcePixelEvidence.validateRuntime(request, state);
        if (LEGACY_ROUTE.equals(requestRoute(request))) return;
        check(request.path("expectedRuntimeFingerprint").equals(state.path("runtimeFingerprint"))
                && request.path("configVersion").equals(state.path("runtimeVersion")), "原视频执行器代码或协议版本不匹配");
        if ("completed".equals(state.path("status").asText())) {
            JsonNode receipt = state.path("receipt");
            if (isNativeReplacement(request)) {
                check(isReplacementProfile(receipt.path("profile").asText())
                        && receipt.path("runtimeFingerprint").equals(request.path("expectedRuntimeFingerprint")),
                        "替换交付协议或运行代码不匹配");
                return;
            }
            if (isProgramDeliveryProfile(request)) {
                check(receipt.path("originalNativeOnePass").isBoolean() && receipt.path("originalNativeOnePass").asBoolean()
                        && receipt.path("model").equals(request.path("model"))
                        && receipt.path("effort").equals(request.path("effort"))
                        && receipt.path("programValidationPassed").isBoolean() && receipt.path("programValidationPassed").asBoolean()
                        && receipt.path("modelReviewPerformed").isBoolean() && !receipt.path("modelReviewPerformed").asBoolean()
                        && receipt.path("passed").isBoolean() && !receipt.path("passed").asBoolean()
                        && receipt.path("runtimeFingerprint").equals(request.path("expectedRuntimeFingerprint"))
                        && receipt.path("nativeSourceModel").equals(request.path("nativeSourceModel"))
                        && receipt.path("nativeSourceEffort").equals(request.path("nativeSourceEffort"))
                        && receipt.path("localFramesExtracted").isIntegralNumber()
                        && receipt.path("localFramesExtracted").asInt(-1) == 0,
                        "一次生成交付的程序/来源角色凭证不匹配");
                if (isEvidenceFlow(request))
                    check(receipt.path(REQUEST_FIELD).equals(request.path(REQUEST_FIELD))
                            && receipt.path("workflowPlanVersion").equals(request.path("workflowPlanVersion"))
                            && receipt.path("sourceSupplementLimit").equals(request.path("sourceSupplementLimit"))
                            && receipt.path("modelGlobalConcurrency").equals(request.path("modelGlobalConcurrency"))
                            && receipt.path("sourceSupplementCounts").isObject()
                            && receipt.path("phaseMetrics").isArray(), "证据流计划与执行凭证不匹配");
                return;
            }
            if (ALL_GEMINI_PROFILE.equals(request.path(REQUEST_FIELD).asText()))
                check(receipt.path("originalNativeAllGemini").isBoolean()
                        && receipt.path("originalNativeAllGemini").asBoolean()
                        && receipt.path("model").equals(request.path("model"))
                        && receipt.path("effort").equals(request.path("effort")), "全Gemini交付角色凭证不匹配");
            check(receipt.path("runtimeFingerprint").equals(request.path("expectedRuntimeFingerprint"))
                    && receipt.path("nativeSourceModel").equals(request.path("nativeSourceModel"))
                    && receipt.path("nativeSourceEffort").equals(request.path("nativeSourceEffort"))
                    && receipt.path("localFramesExtracted").isIntegralNumber()
                    && receipt.path("localFramesExtracted").asInt(-1) == 0, "原视频交付来源凭证不匹配");
            for (JsonNode pass : receipt.path("bodyPasses")) {
                JsonNode video = null;
                for (JsonNode item : request.path("input").path("videos"))
                    if (item.path("episode").equals(pass.path("episode"))) video = item;
                check(video != null && video.path("sha256").equals(pass.path("videoSha256"))
                        && !pass.path("nativeVideoCallId").asText().isBlank()
                        && pass.path("nativeAuditSha256").asText().matches("[a-f0-9]{64}"), "正文原片独审来源凭证不完整");
            }
        }
    }

    public static boolean isGeminiWriter(JsonNode request) {
        String profile = request.path(REQUEST_FIELD).asText();
        return isGeminiWriterProfile(profile) || isGeminiReplacementProfile(profile);
    }

    public static boolean isGeminiWriterProfile(String profile) {
        return GEMINI_FLASH_WRITER_PROFILE.equals(profile) || GEMINI_4_WRITER_PROFILE.equals(profile);
    }

    /** Replacement Gemini roles remain separate from original-video writer roles. */
    public static boolean isGeminiReplacementProfile(String profile) {
        return REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE.equals(profile)
                || REPLACEMENT_GEMINI_4_WRITER_PROFILE.equals(profile);
    }

    private static boolean isReplacementProfile(String profile) {
        return REPLACEMENT_CANONICAL_PROFILE.equals(profile) || isGeminiReplacementProfile(profile);
    }

    public static String geminiWriterModel(String profile) {
        if (GEMINI_FLASH_WRITER_PROFILE.equals(profile)) return GEMINI_FLASH_SOURCE_MODEL;
        if (REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE.equals(profile)) return GEMINI_FLASH_SOURCE_MODEL;
        if (GEMINI_4_WRITER_PROFILE.equals(profile) || REPLACEMENT_GEMINI_4_WRITER_PROFILE.equals(profile)) return GEMINI_4_SOURCE_MODEL;
        throw new BusinessException(422, "不是Gemini写作工作流");
    }

    private static ObjectNode modelTransition(ObjectNode context) {
        return context.objectNode().put("fromModel", GEMINI_FLASH_SOURCE_MODEL)
                .put("toModel", GEMINI_4_SOURCE_MODEL).put("reason", "user_requested_model_probe_v1");
    }

    static void upgradeDesktopGemini4Writer(ObjectNode payload) {
        JsonNode saved = snapshot(payload);
        check(saved != null && GEMINI_FLASH_WRITER_PROFILE.equals(saved.path("id").asText()), "转换需要原Gemini 3.8写作快照");
        ((ObjectNode) saved).put("id", GEMINI_4_WRITER_PROFILE).set("options", options(payload, GEMINI_4_WRITER_PROFILE));
        payload.put("codexModel", GEMINI_4_SOURCE_MODEL).put("codexEffort", "provider_default");
        payload.set("modelTransition", modelTransition(payload));
    }

    static boolean retainedGemini38Model(JsonNode request, JsonNode model, JsonNode reusedFromRunId) {
        return GEMINI_4_WRITER_PROFILE.equals(request.path(REQUEST_FIELD).asText())
                && modelTransition((ObjectNode) request).equals(request.path("modelTransition"))
                && GEMINI_FLASH_SOURCE_MODEL.equals(model.asText())
                && request.path("input").path("resumeFromRunId").asText().matches("[a-f0-9]{32}")
                && request.path("input").path("resumeFromRunId").equals(reusedFromRunId);
    }

    public static boolean isDesktopAgent(JsonNode request) {
        return DESKTOP_AGENT_PROFILE.equals(request.path("desktopAgentWorkflow").asText());
    }

    public static void validateVideo(JsonNode payload, MultipartFile file) {
        String route = route(payload);
        if (LEGACY_ROUTE.equals(route)) return;
        check(NATIVE_ROUTE.equals(route), "替换任务不能上传原视频");
        String name = file.getOriginalFilename();
        check(name != null && name.toLowerCase(Locale.ROOT).endsWith(".mp4")
                && !file.isEmpty() && file.getSize() <= MAX_VIDEO_BYTES, "原视频提取请上传不超过100MB的完整MP4");
        try (var input = file.getInputStream()) {
            byte[] header = input.readNBytes(8);
            check(header.length == 8 && "ftyp".equals(new String(header, 4, 4, StandardCharsets.US_ASCII)), "视频不是完整MP4容器，不能抽帧替代");
        } catch (IOException unavailable) {
            throw new BusinessException(400, "原MP4无法读取，请重新上传完整文件");
        }
    }

    private static void check(boolean valid, String message) {
        if (!valid) throw new BusinessException(422, message);
    }
}
