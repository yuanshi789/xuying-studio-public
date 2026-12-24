package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.stonewu.fusion.common.BusinessException;

import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.format.DateTimeParseException;
import java.util.HashSet;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;

/** Desktop agent delivery checks: input, output, real sessions and program lengths.
 * This gate deliberately makes no independent factual-review claim. */
public final class OutlineCodexDesktopDeliveryGate {
    private static final Map<String, Integer> TARGETS = Map.of("summary", 50, "synopsis", 200, "content", 500);
    private static final String CURRENT_PROVIDER_ORIGIN = "https://sub2.xlbby.com";
    private static final String LEGACY_PROVIDER_ORIGIN = "https://sub2.jubaohuyuxlb.com";

    /** Validate persisted current or historical provider provenance without rewriting it. */
    private static boolean providerOriginAllowed(String value) {
        return CURRENT_PROVIDER_ORIGIN.equals(value) || LEGACY_PROVIDER_ORIGIN.equals(value);
    }

    private OutlineCodexDesktopDeliveryGate() { }

    public static JsonNode validate(OutlineWorkflowDocuments documents, OutlineJob job,
            JsonNode request, JsonNode state, List<Integer> expected) {
        check(OutlineCodexNativeVideoProfile.isDesktopAgent(request), "请求不是桌面代理流程");
        OutlineCodexNativeVideoProfile.verifyPersistedRequest(job.payload(), job.kind(), request);
        OutlineCodexNativeVideoProfile.verifyRuntime(request, state);
        check("completed".equals(state.path("status").asText()) && bool(state, "quiescent", true),
                "代理未完成或工具尚未退出");
        JsonNode receipt = state.path("receipt"), result = state.path("result"), input = request.path("input");
        check(receipt.isObject() && job.id().equals(request.path("jobId").asText())
                && job.kind().equals(request.path("kind").asText()), "交付任务身份不同");
        for (String key : List.of("jobId", "revision", "inputFingerprint", "model", "effort", "kind"))
            check(receipt.path(key).equals(request.path(key)), "交付身份不同：" + key);
        check(OutlineCodexHashes.json(input).equals(request.path("inputFingerprint").asText())
                && result.path("title").equals(request.path("title"))
                && sha(input.path("template").path("sha256"))
                && receipt.path("templateSha256").equals(input.path("template").path("sha256")),
                "输入、模板或剧名指纹不同");
        check(bool(receipt, "programValidationPassed", true)
                && bool(receipt, "modelReviewPerformed", false)
                && bool(receipt, "factualAccuracyVerified", false), "程序交付不能冒称独立事实复核");
        check(request.path("tolerancePercent").isIntegralNumber()
                && request.path("tolerancePercent").asInt(-1) == 10, "净字浮动必须为上下10%");
        check(episodes(receipt.path("expectedEpisodes")).equals(expected)
                && episodes(receipt.path("targetEpisodes")).equals(expected), "交付目标集数不同");

        if ("original".equals(job.kind())) {
            check(episodes(input.path("expectedEpisodes")).equals(expected), "原文未交付全部选定剧集");
            originalSources(request, input.path("videos"), receipt.path("sources"), state.path("desktopMediaReads"), expected);
        } else {
            replacementSources(documents, request, input, receipt, state, expected);
        }

        JsonNode normalized = documents.validateResult(result, expected, job.kind());
        check(normalized.equals(result) && !result.path("events").isEmpty() && !result.path("characters").isEmpty(),
                "结果模板字段或核心表不完整");
        check(OutlineCodexHashes.json(result).equals(receipt.path("resultSha256").asText()), "成稿指纹不同");
        JsonNode bodies = result.path("episodes"), checks = receipt.path("bodyResults");
        check(checks.isArray() && checks.size() == expected.size(), "分集交付凭证不完整");
        Set<Integer> seen = new HashSet<>();
        Instant lastBodyCompleted = Instant.EPOCH;
        for (JsonNode validation : checks) {
            int episode = number(validation.path("episode"));
            check(expected.contains(episode) && seen.add(episode), "正文凭证集号重复或越界");
            JsonNode body = null;
            for (JsonNode row : bodies) if (row.path("episode").asInt(-1) == episode) body = row;
            check(body != null && OutlineCodexHashes.json(body).equals(validation.path("bodySha256").asText()),
                    "第" + episode + "集正文指纹不同");
            JsonNode session = session(request, state, validation.path("session"), true);
            check(validation.path("reusedFromRunId").equals(session.path("reusedFromRunId")), "正文与会话复用来源不同");
            Instant completed = time(validation.path("completedAt"));
            check(!completed.isBefore(time(session.path("completedAt"))), "正文记录早于实际代理完成");
            if (completed.isAfter(lastBodyCompleted)) lastBodyCompleted = completed;
            for (var target : TARGETS.entrySet()) {
                long count = OutlineWorkflowLengthRepair.count(body.path(target.getKey()).asText());
                check(count >= OutlineWorkflowLengthRepair.minimum(target.getValue(), 10)
                        && count <= OutlineWorkflowLengthRepair.maximum(target.getValue(), 10),
                        "第" + episode + "集" + target.getKey() + "净字数不合格：" + count);
                JsonNode recorded = validation.path("counts").path(target.getKey());
                check(recorded.isIntegralNumber() && recorded.asLong(-1) == count, "正文净字统计凭证不同");
            }
        }
        String bodyHash = OutlineCodexHashes.json(bodies);
        JsonNode core = receipt.path("core"), coreSession = session(request, state, core.path("session"));
        check(bodyHash.equals(receipt.path("bodySetSha256").asText())
                && bodyHash.equals(core.path("bodySetSha256").asText()), "核心表依赖正文版本不同");
        check(!time(core.path("startedAt")).isBefore(lastBodyCompleted)
                && !time(coreSession.path("startedAt")).isBefore(lastBodyCompleted)
                && !time(core.path("completedAt")).isBefore(time(core.path("startedAt")))
                && !time(core.path("completedAt")).isBefore(time(coreSession.path("completedAt"))),
                "核心表必须在全部最终正文完成后生成");
        check(receipt.path("repairs").isArray(), "缺少局部修订记录");
        return normalized;
    }

    private static void originalSources(JsonNode request, JsonNode videos, JsonNode sources, JsonNode reads, List<Integer> expected) {
        check(videos.isArray() && videos.size() == expected.size()
                && sources.isArray() && sources.size() == expected.size() && reads.isObject(), "原片读取凭证不完整");
        Set<Integer> seen = new HashSet<>();
        for (JsonNode source : sources) {
            int episode = number(source.path("episode"));
            check(expected.contains(episode) && seen.add(episode), "原片读取集号重复或越界");
            JsonNode video = null;
            for (JsonNode item : videos) if (item.path("episode").asInt(-1) == episode) video = item;
            String label = text(source.path("session"));
            JsonNode read = reads.path(label);
            check(video != null && sha(video.path("sha256")) && video.path("sha256").equals(source.path("videoSha256"))
                    && read.isObject() && "completed".equals(read.path("status").asText())
                    && read.path("videoSha256").equals(source.path("videoSha256"))
                    && sha(source.path("observationSha256"))
                    && read.path("observationSha256").equals(source.path("observationSha256")),
                    "第" + episode + "集实际原片与读取结果绑定不同");
            if (OutlineCodexNativeVideoProfile.GPT_DESKTOP_SOURCE_PROFILE.equals(
                    request.path("nativeWorkflowProfile").asText())) gptMediaSource(request, source, read, episode);
            if (OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(
                    request.path("nativeWorkflowProfile").asText()) || OutlineCodexNativeVideoProfile.isGeminiWriter(request)) geminiFlashSource(request, source, read, video, episode);
        }
    }

    private static void geminiFlashSource(JsonNode request, JsonNode source, JsonNode read, JsonNode video, int episode) {
        JsonNode media = read.path("nativeMediaReceipt");
        check(media.isObject() && sha(source.path("nativeMediaReceiptSHA256"))
                && OutlineCodexHashes.json(media).equals(source.path("nativeMediaReceiptSHA256").asText())
                && (media.path("model").equals(request.path("nativeSourceModel"))
                    || OutlineCodexNativeVideoProfile.retainedGemini38Model(request, media.path("model"), read.path("reusedFromRunId")))
                && media.path("effort").equals(request.path("nativeSourceEffort"))
                && providerOriginAllowed(media.path("provider").asText())
                && media.path("videoSHA256").equals(video.path("sha256"))
                && media.path("videoSHA256").equals(source.path("videoSha256"))
                && media.path("resultSHA256").equals(source.path("observationSha256"))
                && number(media.path("episode")) == episode
                && bool(media, "videoIncluded", true)
                && "completed".equals(media.path("status").asText())
                && "STOP".equals(media.path("finishReason").asText())
                && number(media.path("candidateCount")) == 1
                && !text(media.path("callId")).isBlank()
                && sha(media.path("requestSHA256")) && sha(media.path("responseSHA256"))
                && media.path("videoBytes").isIntegralNumber() && media.path("videoBytes").asLong() > 0
                && finiteNumber(media.path("durationSeconds")) > 0
                && "native-video-fps2-high-v1".equals(media.path("nativeVideoMediaProfile").asText())
                && media.path("nativeVideoMediaRequestedParameters").path("videoMetadata").path("fps").isNumber()
                && media.path("nativeVideoMediaRequestedParameters").path("videoMetadata").path("fps").asDouble() == 2
                && "MEDIA_RESOLUTION_HIGH".equals(media.path("nativeVideoMediaRequestedParameters")
                    .path("mediaResolution").path("level").asText()),
                "第" + episode + "集Gemini Flash完整原视频读取缺少实际完成回执");
    }

    private static void gptMediaSource(JsonNode request, JsonNode source, JsonNode read, int episode) {
        JsonNode media = read.path("nativeMediaReceipt");
        check(media.isObject() && sha(source.path("nativeMediaReceiptSHA256"))
                && OutlineCodexHashes.json(media).equals(source.path("nativeMediaReceiptSHA256").asText())
                && media.path("videoSHA256").equals(source.path("videoSha256"))
                && media.path("resultSHA256").equals(source.path("observationSha256"))
                && media.path("session").equals(source.path("session"))
                && media.path("executionId").equals(read.path("executionId"))
                && number(media.path("episode")) == episode
                && media.path("model").equals(request.path("nativeSourceModel"))
                && media.path("effort").equals(request.path("nativeSourceEffort"))
                && "completed".equals(media.path("status").asText())
                && "gpt-local-media-responses".equals(media.path("transport").asText())
                && "local-asr-and-png".equals(media.path("sourceReadMode").asText())
                && OutlineCodexNativeVideoProfile.GPT_MEDIA_PROFILE.equals(media.path("mediaProfile").asText())
                && bool(media, "videoIncluded", false) && bool(media, "derivedMediaIncluded", true)
                && bool(media, "sampledVisualSource", true) && bool(media, "completeVideoRead", false)
                && bool(media, "completedResponseParsed", true) && bool(media, "quiescent", true)
                && bool(media, "originalPNGBytesPreserved", true)
                && number(media.path("httpRequests")) == 1 && number(media.path("candidateCount")) == 1
                && "completed".equals(media.path("finishReason").asText())
                && !text(media.path("callId")).isBlank()
                && sha(media.path("requestSHA256")) && sha(media.path("responseSHA256"))
                && "http-request-body".equals(media.path("requestSHA256Scope").asText())
                && List.of("json-body", "sse-through-completed-event").contains(media.path("responseSHA256Scope").asText())
                && media.path("videoBytes").isIntegralNumber() && media.path("videoBytes").asLong() > 0,
                "第" + episode + "集GPT媒体读取缺少真实完成回执");
        double duration = finiteNumber(media.path("durationSeconds"));
        check(duration > 0, "GPT媒体读取缺少实际时长");
        JsonNode frames = media.path("sourceFrames");
        check(frames.isArray() && !frames.isEmpty() && frames.size() <= 12
                && number(media.path("inputImages")) == frames.size()
                && number(media.path("localFramesExtracted")) == frames.size(), "GPT来源图片数量不同");
        Set<String> imageIds = new HashSet<>();
        for (JsonNode frame : frames) {
            double seconds = finiteNumber(frame.path("timeSeconds"));
            check(number(frame.path("episode")) == episode
                    && frame.path("videoSha256").equals(media.path("videoSHA256"))
                    && sha(frame.path("sha256")) && imageIds.add(text(frame.path("id")))
                    && !text(frame.path("path")).isBlank() && text(frame.path("path")).endsWith(".png")
                    && seconds >= 0 && seconds < duration, "GPT来源原PNG与视频绑定不同");
        }
        JsonNode segments = media.path("subtitleSegments"), subtitles = media.path("subtitleSources");
        check(segments.isArray() && subtitles.isArray() && bool(media, "subtitleTruncated", false)
                && sha(media.path("subtitleMaterialSHA256"))
                && OutlineCodexHashes.json(segments).equals(media.path("subtitleMaterialSHA256").asText())
                && media.path("subtitleCount").isIntegralNumber()
                && media.path("subtitleCount").asInt(-1) == segments.size(), "GPT语音来源或完整材料指纹不同");
        for (JsonNode segment : segments) {
            double start = finiteNumber(segment.path("start")), end = finiteNumber(segment.path("end"));
            check(!text(segment.path("id")).isBlank() && !text(segment.path("text")).isBlank()
                    && 0 <= start && start <= end && end <= duration, "GPT语音材料时间或内容无效");
        }
        JsonNode coverage = media.path("subtitleCoverage");
        check(coverage.isObject() && coverage.path("hasAudio").isBoolean(), "GPT语音读取缺少音轨诊断");
        List<double[]> windows = new ArrayList<>();
        for (JsonNode subtitle : subtitles) {
            double start = finiteNumber(subtitle.path("start")), end = finiteNumber(subtitle.path("end"));
            check(number(subtitle.path("episode")) == episode
                    && subtitle.path("videoSHA256").equals(media.path("videoSHA256"))
                    && sha(subtitle.path("sha256")) && !text(subtitle.path("path")).isBlank()
                    && subtitle.path("segmentCount").isIntegralNumber() && subtitle.path("segmentCount").asInt() >= 0
                    && List.of("text_detected", "uncertain").contains(subtitle.path("recognitionStatus").asText())
                    && 0 <= start && start < end && end <= duration, "GPT原音轨识别凭证无效");
            windows.add(new double[]{start, end});
        }
        if (coverage.path("hasAudio").asBoolean()) {
            windows.sort(Comparator.comparingDouble(row -> row[0]));
            double covered = 0;
            for (double[] window : windows) {
                check(window[0] <= covered + 0.001, "GPT原音轨存在未处理时段");
                covered = Math.max(covered, window[1]);
            }
            check(covered >= duration - 0.001, "GPT原音轨没有处理完整授权时段");
        } else check(subtitles.isEmpty() && segments.isEmpty(), "无音轨视频不能带入其它语音材料");
    }

    private static double finiteNumber(JsonNode value) {
        check(value.isNumber() && Double.isFinite(value.asDouble()), "媒体时间不是有限数值");
        return value.asDouble();
    }

    private static void replacementSources(OutlineWorkflowDocuments documents, JsonNode request, JsonNode input, JsonNode receipt,
            JsonNode state, List<Integer> expected) {
        JsonNode source = input.path("source"), document = source.path("document");
        check("generated-outline".equals(source.path("kind").asText())
                && "original".equals(document.path("kind").asText())
                && OutlineCodexHashes.json(document).equals(source.path("documentSha256").asText())
                && receipt.path("sourceSha256").equals(source.path("documentSha256"))
                && sha(input.path("replacement").path("sha256"))
                && receipt.path("rulesSha256").equals(input.path("replacement").path("sha256")),
                "替换原文或规则表来源不同");
        List<Integer> available = documents.episodeNumbers(document);
        check(episodes(input.path("expectedEpisodes")).equals(available) && available.containsAll(expected), "替换目标超出原文范围");
        JsonNode mapping = receipt.path("mapping");
        session(request, state, receipt.path("mappingSession"));
        check(mapping.isObject() && mapping.equals(state.path("mapping"))
                && "mapping".equals(mapping.path("kind").asText()) && mapping.path("rows").isArray(), "替换真实行映射凭证不同");
        TreeSet<Integer> selected = new TreeSet<>();
        for (JsonNode row : mapping.path("rows")) {
            check("clear".equals(row.path("confidence").asText()), "替换规则仍有不明确对应关系");
            if ("rule".equals(row.path("type").asText())) selected.addAll(episodes(row.path("episodes")));
            else check(row.path("episodes").isArray() && row.path("episodes").isEmpty(), "非规则行不能改变剧情");
        }
        check(List.copyOf(selected).equals(expected), "替换结果不等于明确规则目标集并集");
    }

    private static JsonNode session(JsonNode request, JsonNode state, JsonNode label) {
        return session(request, state, label, false);
    }

    private static JsonNode session(JsonNode request, JsonNode state, JsonNode label, boolean retainedBody) {
        JsonNode session = state.path("desktopAgentSessions").path(text(label));
        check(session.isObject() && "completed".equals(session.path("status").asText())
                && !text(session.path("executionId")).isBlank() && sha(session.path("resultSha256"))
                && !time(session.path("completedAt")).isBefore(time(session.path("startedAt"))), "实际模型会话未完成或绑定不全");
        if (OutlineCodexNativeVideoProfile.isGeminiWriter(request)) geminiSession(request, session, retainedBody);
        else check(!text(session.path("threadId")).isBlank() && !text(session.path("turnId")).isBlank(), "缺少实际Codex会话");
        if (session.has("reusedFromRunId")) {
            String prior = text(request.path("input").path("resumeFromRunId"));
            check(prior.matches("[a-f0-9]{32}") && prior.equals(session.path("reusedFromRunId").asText()),
                    "会话不属于明确复用的上一任务");
        } else {
            check(session.path("executionId").equals(state.path("executionId")), "会话不属于本次实际执行");
        }
        return session;
    }

    private static void geminiSession(JsonNode request, JsonNode session) {
        geminiSession(request, session, false);
    }

    private static void geminiSession(JsonNode request, JsonNode session, boolean retainedBody) {
        check(List.of("gemini-native-video", "gemini-native-text").contains(session.path("transport").asText())
                && "desktop-gemini-writer-v1".equals(session.path("profile").asText())
                && (session.path("model").equals(request.path("model"))
                    || retainedBody && OutlineCodexNativeVideoProfile.retainedGemini38Model(request, session.path("model"), session.path("reusedFromRunId")))
                && session.path("effort").equals(request.path("effort"))
                && !session.has("threadId") && !session.has("turnId")
                && sha(session.path("callResultSha256")) && sha(session.path("requestSHA256"))
                && sha(session.path("responseSHA256")) && sha(session.path("requestHash"))
                && sha(session.path("nativeReceiptSHA256")) && !text(session.path("callId")).isBlank()
                && "STOP".equals(session.path("finishReason").asText())
                && number(session.path("candidateCount")) == 1 && number(session.path("httpRequests")) == 1
                && bool(session, "quiescent", true)
                && session.path("toolCount").isIntegralNumber() && session.path("toolCount").asInt(-1) == 0,
                "Gemini写作缺少真实原生调用凭证或混入Codex会话");
    }

    private static List<Integer> episodes(JsonNode values) {
        check(values.isArray() && !values.isEmpty(), "剧集范围必须为非空数组");
        TreeSet<Integer> selected = new TreeSet<>();
        for (JsonNode value : values) check(selected.add(number(value)), "剧集范围包含重复集号");
        return List.copyOf(selected);
    }

    private static int number(JsonNode value) {
        check(value.isIntegralNumber() && value.canConvertToInt() && value.asInt() > 0, "集号必须为正整数");
        return value.asInt();
    }

    private static Instant time(JsonNode value) {
        try {
            Instant instant = OffsetDateTime.parse(text(value)).toInstant();
            check(instant.isAfter(Instant.EPOCH), "实际执行时间无效");
            return instant;
        } catch (DateTimeParseException invalid) {
            throw new BusinessException(422, "Codex桌面工作流交付核验未通过：实际执行时间无效");
        }
    }

    private static String text(JsonNode value) {
        check(value.isTextual() && !value.asText().isBlank(), "实际执行标识缺失");
        return value.asText();
    }

    private static boolean sha(JsonNode value) { return value.isTextual() && value.asText().matches("[a-f0-9]{64}"); }
    private static boolean bool(JsonNode value, String key, boolean expected) {
        return value.path(key).isBoolean() && value.path(key).asBoolean() == expected;
    }
    private static void check(boolean condition, String message) {
        if (!condition) throw new BusinessException(422, "Codex桌面工作流交付核验未通过：" + message);
    }
}
