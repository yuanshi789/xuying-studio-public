package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import java.util.HashSet;
import java.util.Set;
import java.util.List;
import java.util.Map;
import java.util.HashMap;

/** Original-pixel provenance only. This never infers facts or claims factual accuracy. */
public final class OutlineCodexSourcePixelEvidence {
    private static final String PROFILE = "owned-source-pixel-evidence-v1";
    private static final String POLICY = "owned-source-pixel-evidence-policy-v1";
    private static final String NATIVE_PROFILE = "native-gemini-original-video-pixel-evidence-v1";
    private static final int MAX_IMAGES = 8;
    private static final int MAX_IMAGE_BYTES = 4 * 1024 * 1024;
    private static final int MAX_TOTAL_BYTES = 24 * 1024 * 1024;
    private static final int MAX_AGGREGATE = 8000;
    private static final Set<String> BINDING_KEYS = Set.of("profile", "policy", "logicalPlanSHA256",
        "imageBundleSHA256", "imageSetSHA256", "sourceVideoSHA256", "sourceRawSHA256",
        "ownedContractSHA256", "inputImages", "localFramesExtracted", "helperSources");
    private static final Set<String> SLOT_KEYS = Set.of("imageId", "issueIds", "sourceEvidenceIds",
        "authorizedStart", "authorizedEnd", "requestedTimeSeconds");
    private static final Set<String> IMAGE_KEYS = Set.of("imageId", "issueIds", "sourceEvidenceIds",
        "authorizedStart", "authorizedEnd", "requestedTimeSeconds", "decodedPTSSeconds",
        "originalFrameSHA256", "originalFrameWidth", "originalFrameHeight", "cropRectPixels",
        "imageSHA256", "imageBytes", "mimeType");
    private OutlineCodexSourcePixelEvidence() { }

    /** Used only after validateRuntime has independently verified the actual aggregate. */
    public static int authorizedAggregateZero(JsonNode node, int fallback) {
        return integer(node, 0, MAX_AGGREGATE) ? 0 : fallback;
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new BusinessException("原像素来源凭证无效：" + message);
    }

    private static boolean integer(JsonNode value, int min, int max) {
        return value.isIntegralNumber() && value.canConvertToInt()
            && value.intValue() >= min && value.intValue() <= max;
    }

    private static boolean number(JsonNode value) {
        return value.isNumber() && Double.isFinite(value.doubleValue()) && value.doubleValue() >= 0;
    }

    private static boolean sha(JsonNode value) {
        return value.isTextual() && value.textValue().matches("[0-9a-f]{64}");
    }

    private static boolean flag(JsonNode object, String key, boolean expected) {
        JsonNode value = object.path(key);
        return value.isBoolean() && value.booleanValue() == expected;
    }

    private static boolean fields(JsonNode object, Set<String> names) {
        if (!object.isObject() || object.size() != names.size()) return false;
        Set<String> actual = new HashSet<>(); object.fieldNames().forEachRemaining(actual::add);
        return actual.equals(names);
    }

    private static boolean hash(JsonNode value, JsonNode expected) {
        return sha(expected) && OutlineCodexHashes.json(value).equals(expected.textValue());
    }

    private static void ids(JsonNode values) {
        check(values.isArray() && !values.isEmpty() && values.size() <= 256, "像素引用ID数组无效");
        Set<String> seen = new HashSet<>();
        for (JsonNode value : values) check(value.isTextual() && !value.textValue().isBlank()
            && seen.add(value.textValue()), "像素引用ID为空或重复");
    }

    private static boolean marked(JsonNode call) {
        return call.has("sourcePixelEvidenceBinding") || call.has("sourcePixelEvidence");
    }

    private static JsonNode binding(JsonNode receipt) {
        check(fields(receipt, Set.of("profile", "binding", "logicalPlan", "images", "extractionSeconds",
                "programInferredFacts", "factualAccuracyVerified"))
            && PROFILE.equals(receipt.path("profile").asText())
            && number(receipt.path("extractionSeconds")) && flag(receipt, "programInferredFacts", false)
            && flag(receipt, "factualAccuracyVerified", false), "像素收据字段或声明不同");
        JsonNode binding = receipt.path("binding"), plan = receipt.path("logicalPlan"), images = receipt.path("images");
        check(fields(binding, BINDING_KEYS) && "source-pixel-evidence-binding-v1".equals(binding.path("profile").asText())
            && POLICY.equals(binding.path("policy").asText())
            && integer(binding.path("inputImages"), 1, MAX_IMAGES)
            && binding.path("localFramesExtracted").equals(binding.path("inputImages")), "像素binding字段或图数不同");
        for (String key : BINDING_KEYS) if (key.endsWith("SHA256")) check(sha(binding.path(key)), "像素binding哈希无效");
        JsonNode sources = binding.path("helperSources");
        check(fields(sources, Set.of("source_pixel_evidence.py")) && sha(sources.path("source_pixel_evidence.py")), "像素helper清单无效");
        check(fields(plan, Set.of("profile", "policy", "video", "sourceRawSHA256", "ownedContractSHA256",
                "frames", "limits", "selectionUsesOnlyOwnedEvidence", "fullOriginalMP4Required", "pixelTransform"))
            && PROFILE.equals(plan.path("profile").asText()) && POLICY.equals(plan.path("policy").asText())
            && flag(plan, "selectionUsesOnlyOwnedEvidence", true) && flag(plan, "fullOriginalMP4Required", true)
            && "decoded-rgb-full-frame-no-resampling".equals(plan.path("pixelTransform").asText())
            && hash(plan, binding.path("logicalPlanSHA256"))
            && images.isArray() && images.size() == binding.path("inputImages").intValue()
            && hash(images, binding.path("imageSetSHA256")), "像素机械plan、原分辨率或图集绑定不同");
        JsonNode limits = plan.path("limits"), video = plan.path("video"), frames = plan.path("frames");
        check(fields(limits, Set.of("maxImages", "maxImageBytes", "maxTotalBytes"))
            && integer(limits.path("maxImages"), MAX_IMAGES, MAX_IMAGES)
            && integer(limits.path("maxImageBytes"), MAX_IMAGE_BYTES, MAX_IMAGE_BYTES)
            && integer(limits.path("maxTotalBytes"), MAX_TOTAL_BYTES, MAX_TOTAL_BYTES)
            && fields(video, Set.of("episode", "sha256", "durationSeconds"))
            && integer(video.path("episode"), 1, 500) && number(video.path("durationSeconds"))
            && video.path("durationSeconds").doubleValue() > 0
            && video.path("sha256").equals(binding.path("sourceVideoSHA256"))
            && plan.path("sourceRawSHA256").equals(binding.path("sourceRawSHA256"))
            && plan.path("ownedContractSHA256").equals(binding.path("ownedContractSHA256"))
            && frames.isArray() && frames.size() == images.size(), "像素scope、原片或限额不同");
        ObjectNode bundle = ((ObjectNode) receipt).objectNode();
        bundle.put("profile", PROFILE); bundle.set("logicalPlan", plan); bundle.set("images", images); bundle.set("helperSources", sources);
        check(hash(bundle, binding.path("imageBundleSHA256")), "像素bundle哈希不同");
        long total = 0; Set<String> imageIds = new HashSet<>(); double previous = -1;
        for (int index = 0; index < images.size(); index++) {
            JsonNode image = images.get(index), slot = frames.get(index);
            check(fields(slot, SLOT_KEYS) && fields(image, IMAGE_KEYS)
                && ("pixel-" + (index + 1)).equals(slot.path("imageId").asText())
                && imageIds.add(slot.path("imageId").asText()), "像素slot字段或顺序不同");
            for (String key : SLOT_KEYS) check(image.path(key).equals(slot.path(key)), "像素帧与授权slot不同");
            ids(slot.path("issueIds")); ids(slot.path("sourceEvidenceIds"));
            for (String key : List.of("authorizedStart", "authorizedEnd", "requestedTimeSeconds"))
                check(number(slot.path(key)), "像素定位时间无效");
            double start = slot.path("authorizedStart").doubleValue(), end = slot.path("authorizedEnd").doubleValue();
            double requested = slot.path("requestedTimeSeconds").doubleValue(), pts = image.path("decodedPTSSeconds").asDouble(-1);
            check(start <= requested && requested <= end && end <= video.path("durationSeconds").doubleValue()
                && requested > previous && number(image.path("decodedPTSSeconds")) && pts >= start && pts <= end
                && pts >= requested - .000001, "像素PTS超授权范围或帧排序不同");
            previous = requested;
            check(integer(image.path("imageBytes"), 1, MAX_IMAGE_BYTES) && "image/png".equals(image.path("mimeType").asText())
                && sha(image.path("imageSHA256")) && image.path("originalFrameSHA256").equals(image.path("imageSHA256"))
                && integer(image.path("originalFrameWidth"), 1, 16 * 1024 * 1024)
                && integer(image.path("originalFrameHeight"), 1, 16 * 1024 * 1024), "像素字节、SHA或尺寸不同");
            int width = image.path("originalFrameWidth").intValue(), height = image.path("originalFrameHeight").intValue();
            JsonNode rect = image.path("cropRectPixels");
            check((long) width * height <= 16L * 1024 * 1024 && rect.isArray() && rect.size() == 4
                && integer(rect.get(0), 0, 0) && integer(rect.get(1), 0, 0)
                && integer(rect.get(2), width, width) && integer(rect.get(3), height, height), "像素裁剪或缩放未经授权");
            total += image.path("imageBytes").intValue();
        }
        check(total <= MAX_TOTAL_BYTES, "像素总字节超预算");
        return binding;
    }

    public static void validateCall(JsonNode call, JsonNode video) {
        if (!marked(call)) {
            check(!call.has("sourcePixelPreparationSeconds")
                && (!call.has("inputImages") || integer(call.path("inputImages"), 0, 0))
                && (!call.has("localFramesExtracted") || integer(call.path("localFramesExtracted"), 0, 0)), "无图调用不能宣称辅助像素");
            return;
        }
        JsonNode receipt = call.path("sourcePixelEvidence"), expected = binding(receipt);
        check(call.path("sourcePixelEvidenceBinding").equals(expected)
            && integer(call.path("inputImages"), 1, MAX_IMAGES)
            && call.path("inputImages").equals(expected.path("inputImages"))
            && call.path("localFramesExtracted").equals(expected.path("localFramesExtracted"))
            && call.path("sourcePixelPreparationSeconds").equals(receipt.path("extractionSeconds"))
            && call.path("videoSHA256").equals(expected.path("sourceVideoSHA256"))
            && call.path("videoSHA256").equals(video.path("sha256"))
            && receipt.path("logicalPlan").path("video").path("episode").equals(video.path("episode"))
            && receipt.path("logicalPlan").path("video").path("durationSeconds").equals(video.path("durationSeconds")), "像素调用与原MP4、prep或图数不同");
    }

    public static void validateAttempt(JsonNode attempt, JsonNode call) {
        if (!marked(call)) return;
        JsonNode plan = call.path("sourcePixelEvidence").path("logicalPlan");
        check(plan.path("sourceRawSHA256").equals(attempt.path("sourceRawSha256"))
            && call.path("sourcePixelEvidenceBinding").path("sourceVideoSHA256").equals(attempt.path("videoSha256")),
            "辅助像素不属于本次授权原观察");
        JsonNode answers = attempt.path("sourceOutputContract").path("outputSchema").path("properties").path("answers").path("properties");
        if (answers.isObject()) for (JsonNode slot : plan.path("frames")) for (JsonNode issue : slot.path("issueIds"))
            check(answers.has(issue.asText()), "像素问题超本次输出合同scope");
    }

    private static void session(JsonNode call, JsonNode session) {
        JsonNode expected = call.path("sourcePixelEvidenceBinding");
        check(session.isObject() && NATIVE_PROFILE.equals(session.path("profile").asText())
            && "gemini-native-video".equals(session.path("transport").asText())
            && session.path("sourcePixelEvidenceBinding").equals(expected)
            && session.path("sourcePixelEvidence").equals(call.path("sourcePixelEvidence"))
            && session.path("inputImages").equals(call.path("inputImages"))
            && session.path("localFramesExtracted").equals(call.path("localFramesExtracted"))
            && session.path("attemptId").equals(call.path("callId"))
            && "completed".equals(session.path("status").asText()) && flag(session, "quiescent", true)
            && integer(session.path("httpRequests"), 1, 1), "辅助像素原自然HTTP会话不同");
        ObjectNode original = ((ObjectNode) call).deepCopy(); original.remove("stageModelCalls");
        check(session.has("sourcePixelNativeVideoReceiptSHA256")
            ? hash(original, session.path("sourcePixelNativeVideoReceiptSHA256"))
            : session.path("nativeVideoReceipt").equals(original), "辅助像素原自然调用收据不同");
        JsonNode metrics = session.path("turnMetrics");
        check(metrics.isArray() && metrics.size() == 1, "辅助像素HTTP计时缺失或重复");
        JsonNode metric = metrics.get(0);
        check(integer(metric.path("httpRequests"), 1, 1)
            && metric.path("sourcePixelEvidenceBinding").equals(expected)
            && metric.path("inputImages").equals(expected.path("inputImages"))
            && metric.path("localFramesExtracted").equals(expected.path("localFramesExtracted"))
            && (metric.has("sourcePixelNativeVideoReceiptSHA256")
                ? hash(original, metric.path("sourcePixelNativeVideoReceiptSHA256"))
                : metric.path("nativeVideoReceipt").equals(original)), "辅助像素原HTTP提交binding不同");
    }

    public static void validateReuse(JsonNode call, JsonNode contract, JsonNode originalSession) {
        if (!marked(call)) {
            check(!contract.has("sourcePixelEvidenceBinding") && !marked(originalSession), "无图复用不能混入辅助像素");
            return;
        }
        check(contract.path("sourcePixelEvidenceBinding").equals(call.path("sourcePixelEvidenceBinding")), "辅助像素复用合同不同");
        session(call, originalSession);
    }

    public static void validateRuntime(JsonNode request, JsonNode state) {
        if (!"completed".equals(state.path("status").asText())
            || !OutlineCodexNativeVideoProfile.isProgramDeliveryProfile(request)) return;
        JsonNode receipt = state.path("receipt"), media = state.path("executionManifest").path("media");
        boolean enabled = POLICY.equals(media.path("sourcePixelEvidencePolicy").asText());
        boolean observed = false;
        Map<String, JsonNode> stageBindings = new HashMap<>();
        for (JsonNode validation : receipt.path("programValidations")) {
            check(!marked(validation.path("sourceVideoReadCall")), "主读原片不能提交辅助像素");
            check(!marked(validation.path("sourceCoverageReceipt").path("initialSourceCall")), "覆盖主读不能提交辅助像素");
            for (JsonNode attempt : validation.path("sourceSupplementAttempts")) {
                JsonNode call = attempt.path("sourceCall");
                if (!marked(call)) continue;
                observed = true;
                JsonNode video = null;
                for (JsonNode candidate : request.path("input").path("videos"))
                    if (candidate.path("episode").equals(validation.path("episode"))) video = candidate;
                check(video != null, "辅助像素原片集号不在授权请求");
                validateCall(call, video); validateAttempt(attempt, call);
                String stage = attempt.path("session").asText();
                check(stage.matches("evidence-flow-source-supplement-[1-9][0-9]*(?:-protocol-correction)?")
                    && stageBindings.putIfAbsent(stage, call.path("sourcePixelEvidenceBinding")) == null,
                    "辅助像素semantic stage重复或越界");
                JsonNode reuse = attempt.path("sourceReuse");
                if (reuse.isObject()) validateReuse(call, reuse.path("contract"), reuse.path("originalSession"));
                else {
                    JsonNode selected = null;
                    for (JsonNode candidate : state.path("sessions")) if (candidate.path("attemptId").equals(call.path("callId"))) {
                        check(selected == null, "辅助像素自然session重复"); selected = candidate;
                    }
                    check(selected != null && selected.path("executionId").equals(state.path("executionId")), "辅助像素缺当前自然session");
                    session(call, selected);
                }
                check(enabled && call.path("sourcePixelEvidenceBinding").path("helperSources").path("source_pixel_evidence.py")
                    .equals(media.path("sourcePixelEvidenceHelperSHA256")), "辅助像素helper与实际运行清单不同");
            }
        }
        check(!marked(receipt.path("castIndex").path("sourceCall")), "人物首读不能提交辅助像素");
        if (!enabled) {
            for (JsonNode saved : state.path("sessions"))
                if (saved.path("executionId").equals(state.path("executionId"))) check(!marked(saved), "旧无图运行含像素HTTP记录");
            check(!observed && integer(receipt.path("localFramesExtracted"), 0, 0), "旧无图运行不能声明辅助像素帧");
            return;
        }
        check(PROFILE.equals(media.path("sourcePixelEvidenceProfile").asText())
            && sha(media.path("sourcePixelEvidenceHelperSHA256")) && integer(media.path("primaryLocalFramesExtracted"), 0, 0)
            && media.has("localFramesExtracted") && media.path("localFramesExtracted").isNull()
            && flag(media, "supplementImagesOnly", true) && flag(media, "completeOriginalMP4Preserved", true)
            && integer(media.path("maxSupplementImages"), MAX_IMAGES, MAX_IMAGES)
            && integer(media.path("maxSupplementImageBytes"), MAX_IMAGE_BYTES, MAX_IMAGE_BYTES)
            && integer(media.path("maxSupplementTotalImageBytes"), MAX_TOTAL_BYTES, MAX_TOTAL_BYTES), "辅助像素实际媒体配置或整流程零帧声明错误");
        int preparedFrames = 0, submittedImages = 0;
        JsonNode preparations = state.path("sourcePixelPreparations"), sessions = state.path("sessions");
        if (preparations.isMissingNode() && !observed) preparations = ((ObjectNode) state).objectNode();
        check(preparations.isObject() && preparations.size() <= 1000 && sessions.isObject(), "缺独立像素准备或HTTP记录");
        Set<String> preparedStages = new HashSet<>();
        var preparationEntries = preparations.fields();
        while (preparationEntries.hasNext()) {
            var entry = preparationEntries.next(); JsonNode preparation = entry.getValue();
            check(fields(preparation, Set.of("profile", "executionId", "binding", "extractionSeconds"))
                && "source-pixel-preparation-record-v1".equals(preparation.path("profile").asText())
                && preparation.path("executionId").isTextual() && !preparation.path("executionId").asText().isBlank()
                && number(preparation.path("extractionSeconds")), "独立像素准备记录字段不同");
            if (!preparation.path("executionId").equals(state.path("executionId"))) continue;
            JsonNode expected = stageBindings.get(entry.getKey());
            check(expected != null && expected.equals(preparation.path("binding")) && preparedStages.add(entry.getKey()),
                "当前像素准备不属于唯一授权semantic stage");
            preparedFrames += expected.path("localFramesExtracted").intValue();
        }
        check(preparedStages.equals(stageBindings.keySet()), "辅助像素调用缺本次独立prepare记录");
        var sessionEntries = sessions.fields();
        Set<String> submittedSessionNames = new HashSet<>();
        while (sessionEntries.hasNext()) {
            var entry = sessionEntries.next(); JsonNode saved = entry.getValue();
            if (!saved.path("executionId").equals(state.path("executionId"))) continue;
            if (NATIVE_PROFILE.equals(saved.path("profile").asText())) check(marked(saved), "辅助像素profile缺持久binding");
            if (!marked(saved)) continue;
            check(NATIVE_PROFILE.equals(saved.path("profile").asText()), "辅助像素HTTP profile不同");
            submittedSessionNames.add(entry.getKey());
            String stage = entry.getKey().replaceFirst("-http-[0-2]$", "");
            JsonNode expected = stageBindings.get(stage);
            check(expected != null && saved.path("sourcePixelEvidenceBinding").equals(expected)
                && saved.path("sourcePixelEvidence").path("binding").equals(expected)
                && binding(saved.path("sourcePixelEvidence")).equals(expected)
                && saved.path("inputImages").equals(expected.path("inputImages"))
                && saved.path("localFramesExtracted").equals(expected.path("localFramesExtracted"))
                && integer(saved.path("httpRequests"), 0, 1), "当前像素HTTP记录不属于同一准备bundle");
            if (saved.path("httpRequests").intValue() == 0) {
                check(!saved.has("turnMetrics") || (saved.path("turnMetrics").isArray() && saved.path("turnMetrics").isEmpty()),
                    "未提交HTTP不能宣称模型图像输入");
                continue;
            }
            JsonNode metrics = saved.path("turnMetrics");
            check(metrics.isArray() && metrics.size() == 1, "像素HTTP实际提交计时缺失或重复");
            JsonNode metric = metrics.get(0);
            check(integer(metric.path("httpRequests"), 1, 1) && metric.path("inputImages").equals(expected.path("inputImages"))
                && metric.path("localFramesExtracted").equals(expected.path("localFramesExtracted"))
                && metric.path("sourcePixelEvidenceBinding").equals(expected), "像素HTTP实际提交图数不同");
            submittedImages += metric.path("inputImages").intValue();
        }
        check(preparedFrames <= MAX_AGGREGATE && submittedImages <= MAX_AGGREGATE * 3
            && integer(receipt.path("localFramesExtracted"), preparedFrames, preparedFrames)
            && integer(receipt.path("uniquePreparationFrames"), preparedFrames, preparedFrames)
            && integer(receipt.path("inputImages"), submittedImages, submittedImages)
            && integer(receipt.path("submittedInputImages"), submittedImages, submittedImages)
            && integer(media.path("actualLocalFramesExtracted"), preparedFrames, preparedFrames)
            && integer(media.path("actualPreparedImages"), preparedFrames, preparedFrames)
            && integer(media.path("submittedInputImages"), submittedImages, submittedImages),
            "像素实际解码帧与HTTP提交图数、manifest或最终aggregate不同");
        JsonNode preparedRows = media.path("actualPreparationRecords"), submittedRows = media.path("actualCountsFromSessions");
        check(preparedRows.isArray() && submittedRows.isArray(), "manifest缺实际像素计数明细");
        Set<String> manifestStages = new HashSet<>(), manifestSessions = new HashSet<>();
        for (JsonNode row : preparedRows) {
            String stage = row.path("stage").asText(); JsonNode expected = stageBindings.get(stage);
            check(fields(row, Set.of("stage", "executionId", "localFramesExtracted", "imageBundleSHA256"))
                && expected != null && manifestStages.add(stage) && preparedStages.contains(stage)
                && row.path("executionId").equals(state.path("executionId"))
                && row.path("localFramesExtracted").equals(expected.path("localFramesExtracted"))
                && row.path("imageBundleSHA256").equals(expected.path("imageBundleSHA256")), "manifest实际prepare明细不同");
        }
        for (JsonNode row : submittedRows) {
            String label = row.path("session").asText(); JsonNode saved = sessions.path(label);
            JsonNode expected = saved.path("sourcePixelEvidenceBinding");
            check(fields(row, Set.of("session", "inputImages", "httpRequests", "submittedInputImages", "imageBundleSHA256"))
                && submittedSessionNames.contains(label) && manifestSessions.add(label)
                && row.path("inputImages").equals(expected.path("inputImages"))
                && row.path("httpRequests").equals(saved.path("httpRequests"))
                && integer(row.path("submittedInputImages"), expected.path("inputImages").intValue() * saved.path("httpRequests").intValue(),
                    expected.path("inputImages").intValue() * saved.path("httpRequests").intValue())
                && row.path("imageBundleSHA256").equals(expected.path("imageBundleSHA256")), "manifest实际HTTP图片提交明细不同");
        }
        check(manifestStages.equals(preparedStages) && manifestSessions.equals(submittedSessionNames), "manifest实际像素明细遗漏或重复");
    }
}
