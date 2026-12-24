package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiMultimodalInputVO;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.w3c.dom.Node;

import javax.imageio.IIOImage;
import javax.imageio.ImageIO;
import javax.imageio.ImageTypeSpecifier;
import javax.imageio.ImageWriteParam;
import javax.imageio.ImageWriter;
import javax.imageio.metadata.IIOMetadata;
import javax.imageio.stream.MemoryCacheImageOutputStream;
import java.awt.Color;
import java.awt.Font;
import java.awt.Graphics2D;
import java.awt.RenderingHints;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HexFormat;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.CancellationException;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;

/** 原片一次解码得到整集联系图；独立于旧ASR/OCR缓存，不调用模型或写作。 */
@Component
public final class OutlineWholeEpisodeMedia {
    public static final String RULES_VERSION = "whole-episode-native-v2";
    public static final String CONTACT_SHEET_RULES_VERSION = "whole-frame-tail-v1";
    public static final int MAX_DURATION_SECONDS = 240;
    private static final String FORMATS = "mov,matroska,webm,avi,mpeg,mpegvideo";
    private static final long MAX_INPUT_BYTES = 10L * 1024 * 1024;
    private static final long MAX_TOTAL_BYTES = 20L * 1024 * 1024;
    private static final long MAX_RAW_BYTES = 300L * 1024 * 1024;
    private static final int MAX_INPUTS = 32;
    private static final Pattern FRAME = Pattern.compile("\\bn:\\s*(\\d+)\\s+pts:\\s*(-?\\d+)\\s+pts_time:([0-9.eE+-]+).*?\\bchecksum:([A-Fa-f0-9]+)\\b");
    private final OutlineWorkflowFiles files;
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowCancellation cancellation;
    private final OutlineMediaExtractor extractor;
    private final ObjectMapper mapper;
    private final String ffmpeg;

    public OutlineWholeEpisodeMedia(OutlineWorkflowFiles files, OutlineWorkflowStore store,
            OutlineWorkflowCancellation cancellation, OutlineMediaExtractor extractor, ObjectMapper mapper,
            @Value("${video.compose.ffmpeg-path:ffmpeg}") String ffmpeg) {
        this.files = files; this.store = store; this.cancellation = cancellation;
        this.extractor = extractor; this.mapper = mapper; this.ffmpeg = ffmpeg;
    }

    public Prepared prepare(OutlineJob job, int episode) {
        try (var ignored = cancellation.enter(job)) {
            active(job);
            if (episode < 1) throw invalid("剧集编号必须为正数");
            String videoRef = job.payload().path("videos").path(Integer.toString(episode)).path("path").asText();
            Path source = source(job, videoRef);
            String sourceHash = digest(source);
            String baseRef = job.id() + "/whole-episode-media/" + RULES_VERSION + "/episode-" + episode + "-" + sourceHash;
            String manifestRef = contactManifestRef(baseRef);
            JsonNode cached = files.json(manifestRef);
            if (cached != null) return load(job, episode, sourceHash, baseRef, cached, true);
            JsonNode previous = files.json(baseRef + "/manifest.json");
            String attemptRef = baseRef + "/contact-sheets/" + CONTACT_SHEET_RULES_VERSION
                    + "/attempt-" + UUID.randomUUID().toString().replace("-", "");
            Path attempt = files.path(attemptRef);
            Files.createDirectories(attempt.resolve("native"));
            List<Sample> samples;
            ObjectNode context;
            double decodeSeconds;
            if (previous != null) {
                // Explicit contact-sheet migration: validate all old material, retain it,
                // then compose a new version. The legacy Prepared never escapes this method.
                load(job, episode, sourceHash, baseRef, previous, true, true);
                samples = readSamples(previous.path("samples"), baseRef);
                context = previous.path("context").deepCopy();
                decodeSeconds = 0;
            } else {
                active(job);
                OutlineMediaExtractor.Probe probe = extractor.probe(source, attempt);
                active(job);
                if (probe.duration() > MAX_DURATION_SECONDS || probe.videoEndSeconds() > MAX_DURATION_SECONDS)
                    throw invalid("整集快速提取目前支持每集不超过240秒，原视频已保留；不能自动改用其他提取方式");
                long decodeStarted = System.nanoTime();
                samples = decode(job, source, attemptRef, 0, probe.videoEndSeconds(), 1, false);
                decodeSeconds = elapsed(decodeStarted);
                validateTimeline(samples, 0, probe.videoEndSeconds(), 1);
                context = mapper.createObjectNode().put("episode", episode).put("mediaRules", RULES_VERSION)
                        .put("materialStrategy", "raw-images-native-v1")
                        .put("durationSeconds", probe.duration()).put("videoEndSeconds", probe.videoEndSeconds())
                        .put("sourceSha256", sourceHash).put("sampleIntervalSeconds", 1)
                        .put("captionBandStartRatio", 0.60).put("captionBandEndRatio", 0.95)
                        .put("captionBandResized", false).put("wholeFrameIntervalSeconds", 2)
                        .put("hasAudio", probe.hasAudio()).put("sampleCount", samples.size());
            }
            context.put("contactSheetRules", CONTACT_SHEET_RULES_VERSION);
            context.putArray("coverageNotes").add("画面约每1秒采样，字幕采用原宽下部60%–95%区域；每2秒全画面补充人物与场景，并保留最后一张已有原帧的全画面。短于采样间隔的动作、字幕和区域外文字仍须按具体疑点补看，不能声称完整逐帧观看。");
            List<Attachment> attachments = new ArrayList<>();
            ArrayNode timeline = context.putArray("images");
            long started = System.nanoTime();
            compose(job, episode, samples, "subtitle-band", 3, 4, attemptRef, timeline, attachments);
            List<Sample> whole = wholeFrameSamples(samples);
            compose(job, episode, whole, "whole-frame", 4, 3, attemptRef, timeline, attachments);
            checkBudget(attachments);
            active(job);
            if (!digest(source).equals(sourceHash)) throw invalid("源视频在处理期间发生变化，不能发布该媒体检查点");
            ObjectNode manifest = mapper.createObjectNode().put("rules", RULES_VERSION).put("episode", episode)
                    .put("sourceSha256", sourceHash).put("sourceRef", videoRef).put("attemptRef", attemptRef)
                    .put("decodeSeconds", decodeSeconds).put("contactSheetSeconds", elapsed(started))
                    .put("contactSheetRules", CONTACT_SHEET_RULES_VERSION).put("nativeSamplesReused", previous != null);
            if (previous != null) manifest.put("derivedFromManifestSha256", digest(mapper.writeValueAsBytes(previous)));
            manifest.set("context", context);
            manifest.set("samples", mapper.valueToTree(samples));
            manifest.set("attachments", mapper.valueToTree(attachments));
            active(job);
            store.saveMediaCheckpoint(job, () -> files.writeJson(manifestRef, manifest));
            return load(job, episode, sourceHash, baseRef, manifest, false);
        } catch (IOException failure) {
            throw new BusinessException(500, "整集原画面准备失败，原片和已完成采样均已保留");
        }
    }

    /** 仅对独立审校提出的具体疑点补看；每窗单独快速定位，不重扫整集。 */
    public Prepared supplement(OutlineJob job, int episode, Prepared prepared, List<Window> windows) {
        try (var ignored = cancellation.enter(job)) {
            active(job);
            validateWindows(prepared, episode, windows);
            String sourceRef = job.payload().path("videos").path(Integer.toString(episode)).path("path").asText();
            Path source = source(job, sourceRef);
            if (!digest(source).equals(prepared.sourceSha256())) throw invalid("补看时源视频发生变化");
            ObjectNode supplementIdentity = mapper.createObjectNode().put("preparedKey", prepared.key());
            supplementIdentity.set("windows", mapper.valueToTree(windows));
            String suffix = digest(mapper.writeValueAsBytes(supplementIdentity));
            String baseRef = job.id() + "/whole-episode-media/" + RULES_VERSION + "/episode-" + episode
                    + "-" + prepared.sourceSha256();
            JsonNode baseManifest = files.json(contactManifestRef(baseRef));
            if (baseManifest == null || !prepared.context().path("baseMediaManifestKey").asText()
                    .equals("whole-episode-" + episode + "-" + digest(mapper.writeValueAsBytes(baseManifest)))
                    || !sameJson(prepared.context().path("images"), baseManifest.path("context").path("images"))
                    || !sameJson(prepared.context().path("attachmentFiles"), baseManifest.path("attachments")))
                throw invalid("补看必须绑定本次完整媒体检查点，不能沿用旧联系图");
            String supplementRef = baseRef + "/supplement-" + suffix;
            JsonNode cached = files.json(supplementRef + "/manifest.json");
            if (cached != null) {
                if (!prepared.key().equals(cached.path("supplementOf").asText())
                        || !baseManifest.path("samples").equals(cached.path("baseSamples")))
                    throw invalid("补看检查点与本次原材料不一致");
                return load(job, episode, prepared.sourceSha256(), baseRef, cached, true);
            }
            String attemptRef = supplementRef + "/attempt-" + UUID.randomUUID().toString().replace("-", "");
            Files.createDirectories(files.path(attemptRef));
            ObjectNode context = prepared.context().deepCopy();
            ArrayNode timeline = (ArrayNode) context.path("images");
            ArrayNode requests = context.putArray("targetedReviewWindows");
            List<Attachment> attachments = originalAttachments(prepared, baseRef);
            List<Sample> supplementalSamples = new ArrayList<>();
            for (int index = 0; index < windows.size(); index++) {
                Window window = windows.get(index);
                String windowRef = attemptRef + "/window-" + index;
                Files.createDirectories(files.path(windowRef).resolve("native"));
                List<Sample> frames = decode(job, source, windowRef, window.startSeconds(), window.endSeconds(), 0.5, true);
                validateTimeline(frames, window.startSeconds(), window.endSeconds(), 0.5);
                supplementalSamples.addAll(frames);
                requests.addObject().put("windowIndex", index).put("startSeconds", window.startSeconds())
                        .put("endSeconds", window.endSeconds()).put("question", window.question())
                        .put("actualFrameCount", frames.size());
                if (frames.size() > 12) throw invalid("补看窗口超过12幅原帧，不能静默截断");
                compose(job, episode, frames, "review-window-" + index, 4, 3, windowRef, timeline, attachments);
            }
            checkBudget(attachments);
            context.putArray("supplementCoverageNotes").add("补看仅覆盖本次请求的时间窗，约0.5秒采样，仍非原生逐帧观看；未请求的疑点不能视作已核实。");
            ObjectNode manifest = mapper.createObjectNode().put("rules", RULES_VERSION).put("episode", episode)
                    .put("sourceSha256", prepared.sourceSha256()).put("sourceRef", sourceRef)
                    .put("attemptRef", attemptRef).put("supplementOf", prepared.key())
                    .put("contactSheetRules", CONTACT_SHEET_RULES_VERSION);
            manifest.set("baseSamples", baseManifest.path("samples"));
            manifest.set("context", context); manifest.set("samples", mapper.valueToTree(supplementalSamples));
            manifest.set("attachments", mapper.valueToTree(attachments));
            active(job);
            if (!digest(source).equals(prepared.sourceSha256()))
                throw invalid("源视频在补看期间发生变化，不能发布该媒体检查点");
            store.saveMediaCheckpoint(job, () -> files.writeJson(supplementRef + "/manifest.json", manifest));
            return load(job, episode, prepared.sourceSha256(), baseRef, manifest, false);
        } catch (IOException failure) {
            throw new BusinessException(500, "疑点原画面补看失败，原片和已有检查点均已保留");
        }
    }

    private Prepared load(OutlineJob job, int episode, String sourceHash, String baseRef, JsonNode manifest, boolean cacheHit)
            throws IOException {
        return load(job, episode, sourceHash, baseRef, manifest, cacheHit, false);
    }

    private Prepared load(OutlineJob job, int episode, String sourceHash, String baseRef, JsonNode manifest,
            boolean cacheHit, boolean legacyMigration) throws IOException {
        active(job);
        if (legacyMigration ? manifest.has("contactSheetRules") || manifest.has("supplementOf")
                : !CONTACT_SHEET_RULES_VERSION.equals(manifest.path("contactSheetRules").asText()))
            throw invalid("联系图版本与本次处理不一致，不能返回旧联系图");
        if (!RULES_VERSION.equals(manifest.path("rules").asText()) || manifest.path("episode").asInt() != episode
                || !sourceHash.equals(manifest.path("sourceSha256").asText()) || !manifest.path("context").isObject()
                || !manifest.path("samples").isArray() || manifest.path("samples").isEmpty()
                || !manifest.path("attachments").isArray() || manifest.path("attachments").isEmpty())
            throw invalid("整集媒体检查点不完整或策略不匹配，原文件已保留");
        JsonNode savedContext = manifest.path("context");
        if (legacyMigration ? savedContext.has("contactSheetRules")
                : !CONTACT_SHEET_RULES_VERSION.equals(savedContext.path("contactSheetRules").asText()))
            throw invalid("联系图上下文版本不一致");
        double duration = savedContext.path("durationSeconds").asDouble(Double.NaN);
        double videoEnd = savedContext.path("videoEndSeconds").asDouble(Double.NaN);
        String expectedRef = job.payload().path("videos").path(Integer.toString(episode)).path("path").asText();
        if (!expectedRef.equals(manifest.path("sourceRef").asText()) || savedContext.path("episode").asInt() != episode
                || !sourceHash.equals(savedContext.path("sourceSha256").asText())
                || !RULES_VERSION.equals(savedContext.path("mediaRules").asText())
                || !"raw-images-native-v1".equals(savedContext.path("materialStrategy").asText())
                || !savedContext.path("hasAudio").isBoolean() || !Double.isFinite(duration) || duration <= 0 || duration > 240
                || !Double.isFinite(videoEnd) || videoEnd <= 0 || videoEnd > duration + 0.1
                || !savedContext.path("images").isArray()
                || savedContext.path("images").size() != manifest.path("attachments").size())
            throw invalid("整集媒体缓存的原片、上下文或联系图绑定不一致");
        List<Sample> samples = readSamples(manifest.path("samples"), baseRef);
        List<Sample> nativeSamples = manifest.has("supplementOf")
                ? readSamples(manifest.path("baseSamples"), baseRef) : samples;
        validateTimeline(nativeSamples, 0, videoEnd, 1);
        if (savedContext.path("sampleCount").asInt() != nativeSamples.size())
            throw invalid("整集原帧数量与缓存不一致");
        for (int index = 0; index < nativeSamples.size(); index++)
            if (nativeSamples.get(index).index() != index) throw invalid("整集原帧序号不连续");
        validateFrameSelection(savedContext, nativeSamples, legacyMigration);
        List<Attachment> attachments = new ArrayList<>();
        HashSet<String> ids = new HashSet<>();
        for (JsonNode image : manifest.path("attachments")) {
            Attachment attachment = mapper.treeToValue(image, Attachment.class);
            checkBudget(List.of(attachment));
            Path path = checkedFile(attachment.ref(), baseRef);
            if (Files.size(path) != attachment.bytes() || !digest(path).equals(attachment.sha256()))
                throw invalid("保存的联系图校验失败");
            BufferedImage decoded = decodeImage(path);
            if (!ids.add(attachment.id()) || decoded.getWidth() != attachment.width() || decoded.getHeight() != attachment.height())
                throw invalid("保存的联系图标识或尺寸不一致");
            attachments.add(attachment);
        }
        for (int index = 0; index < attachments.size(); index++) {
            Attachment image = attachments.get(index);
            JsonNode binding = savedContext.path("images").get(index);
            if (!image.id().equals(binding.path("inputId").asText()) || !image.kind().equals(binding.path("kind").asText())
                    || binding.path("width").asInt() != image.width()
                    || binding.path("height").asInt() != image.height() || !binding.path("frames").isArray()
                    || binding.path("frames").isEmpty() || binding.path("frames").size() > 12)
                throw invalid("联系图与原帧映射不完整");
            HashSet<String> cells = new HashSet<>();
            for (JsonNode frame : binding.path("frames")) {
                int row = frame.path("row").asInt(-1), column = frame.path("column").asInt(-1);
                double timestamp = frame.path("timestampSeconds").asDouble(Double.NaN);
                List<Sample> frameSamples = image.kind().startsWith("review-window-") ? samples : nativeSamples;
                if (frameSamples.stream().noneMatch(sample -> matchesSample(frame, sample)))
                    throw invalid("联系图原帧引用与采样记录不一致");
                if (row < 0 || row >= binding.path("rows").asInt() || column < 0 || column >= binding.path("columns").asInt()
                        || !cells.add(row + ":" + column) || !Double.isFinite(timestamp) || timestamp < 0 || timestamp >= videoEnd + 0.05
                        || !digest(checkedFile(frame.path("sourceRef").asText(), baseRef)).equals(frame.path("sourceSha256").asText()))
                    throw invalid("联系图原帧时间、位置或校验不一致");
            }
        }
        checkBudget(attachments);
        List<AiMultimodalInputVO> inputs = new ArrayList<>();
        for (Attachment attachment : attachments) {
            AiMultimodalInputVO image = new AiMultimodalInputVO();
            image.setId(attachment.id()); image.setName(attachment.id() + ".jpg");
            image.setInputType("image"); image.setMimeType("image/jpeg"); image.setTransport("base64");
            image.setSize(attachment.bytes()); image.setData(Base64.getEncoder().encodeToString(files.read(attachment.ref())));
            inputs.add(image);
        }
        ObjectNode context = ((ObjectNode) manifest.path("context")).deepCopy();
        context.set("attachmentFiles", mapper.valueToTree(attachments));
        active(job);
        String key = "whole-episode-" + episode + "-" + digest(mapper.writeValueAsBytes(manifest));
        if (!manifest.has("supplementOf")) context.put("baseMediaManifestKey", key);
        return new Prepared(key, context, List.copyOf(inputs), sourceHash, cacheHit);
    }

    private boolean sameJson(JsonNode left, JsonNode right) throws IOException {
        // A persisted small long is read back as an int node; compare the JSON
        // values after the same round trip, rather than Java numeric node types.
        return mapper.readTree(mapper.writeValueAsBytes(left)).equals(mapper.readTree(mapper.writeValueAsBytes(right)));
    }

    private static String contactManifestRef(String baseRef) {
        return baseRef + "/contact-sheets/" + CONTACT_SHEET_RULES_VERSION + "/manifest.json";
    }

    static List<Sample> wholeFrameSamples(List<Sample> samples) {
        if (samples.isEmpty()) throw invalid("全画面联系图缺少原帧");
        List<Sample> selected = new ArrayList<>();
        for (int index = 0; index < samples.size(); index += 2) selected.add(samples.get(index));
        if (!selected.getLast().equals(samples.getLast())) selected.add(samples.getLast());
        return List.copyOf(selected);
    }

    private List<Sample> readSamples(JsonNode records, String baseRef) throws IOException {
        if (!records.isArray() || records.isEmpty()) throw invalid("媒体检查点缺少原帧记录");
        List<Sample> result = new ArrayList<>();
        HashSet<String> refs = new HashSet<>();
        for (JsonNode record : records) {
            Sample sample = mapper.treeToValue(record, Sample.class);
            Path path = checkedFile(sample.ref(), baseRef);
            if (!refs.add(sample.ref()) || !digest(path).equals(sample.sha256()))
                throw invalid("保存的原画面校验失败");
            BufferedImage image = decodeImage(path);
            if (image.getWidth() != sample.width() || image.getHeight() != sample.height())
                throw invalid("原画面尺寸与采样记录不一致");
            result.add(sample);
        }
        return List.copyOf(result);
    }

    private static boolean matchesSample(JsonNode frame, Sample sample) {
        return sample.ref().equals(frame.path("sourceRef").asText())
                && sample.sha256().equals(frame.path("sourceSha256").asText())
                && frame.path("pts").isIntegralNumber() && sample.pts() == frame.path("pts").asLong()
                && Double.compare(sample.timestampSeconds(), frame.path("timestampSeconds").asDouble(Double.NaN)) == 0;
    }

    private static void validateFrameSelection(JsonNode context, List<Sample> nativeSamples, boolean legacyMigration) {
        List<Sample> whole = new ArrayList<>();
        if (legacyMigration) {
            for (int index = 0; index < nativeSamples.size(); index += 2) whole.add(nativeSamples.get(index));
        } else whole.addAll(wholeFrameSamples(nativeSamples));
        for (String kind : List.of("subtitle-band", "whole-frame")) {
            List<Sample> expected = kind.equals("subtitle-band") ? nativeSamples : whole;
            int position = 0;
            for (JsonNode image : context.path("images")) {
                if (!kind.equals(image.path("kind").asText())) continue;
                for (JsonNode frame : image.path("frames")) {
                    if (position >= expected.size() || !matchesSample(frame, expected.get(position++)))
                        throw invalid("联系图选帧与完整采样不一致，不能遗漏结尾或错标时间");
                }
            }
            if (position != expected.size()) throw invalid("联系图缺少完整原帧覆盖，不能遗漏结尾");
        }
    }

    private List<Attachment> originalAttachments(Prepared prepared, String baseRef) throws IOException {
        List<Attachment> result = new ArrayList<>();
        for (JsonNode item : prepared.context().path("attachmentFiles")) {
            Attachment attachment = mapper.treeToValue(item, Attachment.class);
            if (!digest(checkedFile(attachment.ref(), baseRef)).equals(attachment.sha256()))
                throw invalid("补看前原联系图校验失败");
            result.add(attachment);
        }
        if (result.size() != prepared.inputs().size()) throw invalid("补看缺少完整的原联系图映射");
        return result;
    }

    private List<Sample> decode(OutlineJob job, Path source, String attemptRef, double start, double end,
            double interval, boolean seek) throws IOException {
        Path directory = files.path(attemptRef);
        Path log = directory.resolve("ffmpeg-showinfo.log");
        // The server processes portrait HEVC clips at 1080x1920.  Encoding every
        // one-second evidence frame with a single JPEG thread made a 2–3 minute
        // episode approach the 180s watchdog even though the source was valid.
        // Keep the lossless-for-evidence pixel format and q=2, but let ffmpeg
        // use a small bounded worker set for decode, filtering, and JPEG output.
        // This preserves the frame timeline and image quality while shortening
        // the pre-model stage substantially on the server CPU.
        List<String> command = new ArrayList<>(List.of(ffmpeg, "-nostdin", "-hide_banner", "-xerror",
                "-threads", "4", "-filter_threads", "2", "-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS));
        if (seek) command.addAll(List.of("-ss", decimal(start), "-t", decimal(end - start)));
        command.addAll(List.of("-i", source.toString(), "-map", "0:v:0", "-an", "-sn", "-dn", "-vf",
                "select=isnan(prev_selected_t)+gte(t-prev_selected_t\\," + decimal(interval) + "),showinfo",
                "-fps_mode", "vfr", "-threads", "4", "-c:v", "mjpeg", "-q:v", "2", "-pix_fmt", "yuvj444p",
                directory.resolve("native/frame-%04d.jpg").toString()));
        active(job);
        Process process = new ProcessBuilder(command).redirectOutput(ProcessBuilder.Redirect.DISCARD)
                .redirectError(log.toFile()).directory(directory.toFile()).start();
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(seek ? 45 : 180);
        try {
            while (!process.waitFor(200, TimeUnit.MILLISECONDS)) {
                active(job);
                verifyOutput(directory, log, seek ? 13 : 241);
                if (System.nanoTime() >= deadline) throw new BusinessException(504, "原画面采样超时，已保留原视频和完成的采样");
            }
            active(job); verifyOutput(directory, log, seek ? 13 : 241);
            if (process.exitValue() != 0) throw invalid("原画面采样失败，原视频已保留");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt(); throw new CancellationException("原画面采样已停止");
        } finally {
            drain(process);
        }
        List<Sample> frames = new ArrayList<>();
        for (String line : Files.readAllLines(log)) {
            var match = FRAME.matcher(line);
            if (!match.find()) continue;
            int index = Integer.parseInt(match.group(1));
            if (index != frames.size()) throw invalid("原画面采样时序不连续");
            double relative = Double.parseDouble(match.group(3));
            double timestamp = relative + (seek ? start : 0);
            String ref = attemptRef + "/native/" + String.format(Locale.ROOT, "frame-%04d.jpg", index + 1);
            Path frame = checkedFile(ref, attemptRef);
            BufferedImage decoded = decodeImage(frame);
            frames.add(new Sample(index, Long.parseLong(match.group(2)), timestamp, ref, digest(frame),
                    decoded.getWidth(), decoded.getHeight(), match.group(4)));
        }
        active(job);
        return List.copyOf(frames);
    }

    private void compose(OutlineJob job, int episode, List<Sample> samples, String kind, int columns, int rows,
            String attemptRef, ArrayNode timeline, List<Attachment> attachments) throws IOException {
        boolean band = kind.equals("subtitle-band");
        for (int offset = 0; offset < samples.size(); offset += 12) {
            active(job);
            List<Sample> group = samples.subList(offset, Math.min(samples.size(), offset + 12));
            Sample first = group.getFirst();
            int top = (int) Math.floor(first.height() * 0.60), bottom = (int) Math.floor(first.height() * 0.95);
            double scale = Math.min(1, 640.0 / Math.max(first.width(), first.height()));
            int width = band ? first.width() : Math.max(1, (int) Math.round(first.width() * scale));
            int height = band ? bottom - top : Math.max(1, (int) Math.round(first.height() * scale));
            if (height < 1 || (long) columns * width * rows * (height + 32) > 32_000_000
                    || columns * width > 8192 || rows * (height + 32) > 8192)
                throw invalid("原宽字幕联系图尺寸超过处理范围，不能缩字或丢帧，原视频已保留");
            BufferedImage sheet = new BufferedImage(columns * width, rows * (height + 32), BufferedImage.TYPE_INT_RGB);
            Graphics2D graphics = sheet.createGraphics();
            String id = "ep" + episode + "-" + kind + "-" + (offset / 12 + 1);
            ObjectNode image = timeline.addObject().put("inputId", id).put("kind", kind)
                    .put("columns", columns).put("rows", rows).put("width", sheet.getWidth()).put("height", sheet.getHeight());
            ArrayNode bindings = image.putArray("frames");
            try {
                graphics.setColor(Color.WHITE); graphics.fillRect(0, 0, sheet.getWidth(), sheet.getHeight());
                graphics.setFont(new Font(Font.SANS_SERIF, Font.PLAIN, 20));
                graphics.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_BICUBIC);
                for (int index = 0; index < group.size(); index++) {
                    Sample sample = group.get(index);
                    if (sample.width() != first.width() || sample.height() != first.height())
                        throw invalid("视频中途改变画面尺寸，不能生成错位联系图");
                    BufferedImage original = decodeImage(files.path(sample.ref()));
                    int column = index % columns, row = index / columns;
                    int x = column * width, y = row * (height + 32);
                    graphics.setColor(Color.BLACK);
                    graphics.drawString("EP" + episode + " " + String.format(Locale.ROOT, "%.2fs", sample.timestampSeconds()), x + 8, y + 24);
                    if (band) graphics.drawImage(original.getSubimage(0, top, first.width(), bottom - top), x, y + 32, null);
                    else graphics.drawImage(original, x, y + 32, width, height, null);
                    ObjectNode binding = bindings.addObject().put("row", row).put("column", column)
                            .put("timestampSeconds", sample.timestampSeconds()).put("pts", sample.pts())
                            .put("sourceRef", sample.ref()).put("sourceSha256", sample.sha256());
                    if (band) binding.putArray("cropBounds").add(0).add(top).add(first.width()).add(bottom);
                    else binding.put("resized", scale < 1);
                }
            } finally { graphics.dispose(); }
            byte[] bytes = encodeJpeg(sheet);
            String ref = attemptRef + "/" + id + ".jpg";
            Files.write(files.path(ref), bytes);
            attachments.add(new Attachment(id, kind, ref, digest(bytes), bytes.length, sheet.getWidth(), sheet.getHeight()));
            checkBudget(attachments);
        }
    }

    static void validateTimeline(List<Sample> frames, double start, double end, double interval) {
        if (frames.isEmpty() || frames.size() > Math.ceil((end - start) / interval) + 1)
            throw invalid("原画面采样数量无效，不能静默接受缺帧");
        double previous = start - 1;
        for (Sample sample : frames) {
            double time = sample.timestampSeconds();
            if (!Double.isFinite(time) || time < start - 0.001 || time >= end + 0.05 || time <= previous
                    || previous >= start && time - previous > interval + 0.15)
                throw invalid("原画面采样时间不连续或超出视频范围");
            previous = time;
        }
        if (frames.getFirst().timestampSeconds() > start + 0.15
                || end - frames.getLast().timestampSeconds() > interval + 0.15)
            throw invalid("原画面采样缺少开头或结尾覆盖，不能静默导出");
    }

    static void validateWindows(Prepared prepared, int episode, List<Window> windows) {
        if (prepared == null || prepared.context().path("episode").asInt() != episode
                || windows == null || windows.isEmpty() || windows.size() > 2
                || prepared.context().has("targetedReviewWindows"))
            throw invalid("每集仅支持一轮1至2个具体疑点窗口补看");
        double end = prepared.context().path("videoEndSeconds").asDouble(Double.NaN);
        for (Window window : windows) if (window == null || !Double.isFinite(window.startSeconds())
                || !Double.isFinite(window.endSeconds()) || window.startSeconds() < 0
                || window.endSeconds() <= window.startSeconds() || window.endSeconds() - window.startSeconds() > 6.00001
                || !Double.isFinite(end) || window.endSeconds() > end + 0.00001
                || window.question() == null || window.question().isBlank() || window.question().length() > 1000)
            throw invalid("补看窗口必须有具体疑点，位于本集范围内且不超过6秒");
    }

    private Path source(OutlineJob job, String ref) throws IOException {
        if (!ref.startsWith(job.id() + "/")) throw invalid("源视频不属于当前任务");
        Path source = files.path(ref);
        if (!source.startsWith(files.path(job.id())) || !Files.isRegularFile(source, LinkOption.NOFOLLOW_LINKS) || Files.size(source) <= 0
                || Files.size(source) > 100L * 1024 * 1024) throw invalid("本集原视频不可读取或超过100MB");
        return source;
    }

    private Path checkedFile(String ref, String prefix) throws IOException {
        if (!ref.startsWith(prefix + "/")) throw invalid("媒体检查点含越界文件引用");
        Path path = files.path(ref);
        if (!path.startsWith(files.path(prefix)) || !Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)
                || Files.size(path) <= 0 || Files.size(path) > MAX_INPUT_BYTES)
            throw invalid("媒体检查点文件不存在或超过大小限制");
        return path;
    }

    private static BufferedImage decodeImage(Path file) throws IOException {
        BufferedImage image = ImageIO.read(file.toFile());
        if (image == null || image.getWidth() < 1 || image.getHeight() < 1
                || (long) image.getWidth() * image.getHeight() > 33_554_432) throw invalid("原画面图片尺寸无效");
        return image;
    }

    static byte[] encodeJpeg(BufferedImage image) throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        ImageWriter writer = ImageIO.getImageWritersByFormatName("jpeg").next();
        try (var output = new MemoryCacheImageOutputStream(bytes)) {
            writer.setOutput(output);
            ImageWriteParam parameters = writer.getDefaultWriteParam();
            parameters.setCompressionMode(ImageWriteParam.MODE_EXPLICIT); parameters.setCompressionQuality(0.90f);
            IIOMetadata metadata = writer.getDefaultImageMetadata(ImageTypeSpecifier.createFromRenderedImage(image), parameters);
            Node tree = metadata.getAsTree("javax_imageio_jpeg_image_1.0");
            sampling444(tree); metadata.setFromTree("javax_imageio_jpeg_image_1.0", tree);
            writer.write(null, new IIOImage(image, null, metadata), parameters);
        } finally { writer.dispose(); }
        return bytes.toByteArray();
    }

    private static void sampling444(Node node) {
        if (node.getNodeName().equals("componentSpec")) {
            node.getAttributes().getNamedItem("HsamplingFactor").setNodeValue("1");
            node.getAttributes().getNamedItem("VsamplingFactor").setNodeValue("1");
        }
        for (Node child = node.getFirstChild(); child != null; child = child.getNextSibling()) sampling444(child);
    }

    static void checkBudget(List<Attachment> images) {
        long subtitleBytes = 0, sceneBytes = 0;
        for (Attachment image : images) {
            if (image.bytes() <= 0 || image.bytes() > MAX_INPUT_BYTES) throw invalid("单张联系图超过10MB，不能缩字或丢图");
            String kind = image.kind();
            if (kind == null || !(kind.equals("subtitle-band") || kind.equals("whole-frame")
                    || kind.matches("review-window-[01]")) || image.id() == null
                    || !image.id().matches("ep[1-9][0-9]*-" + kind + "-[1-9][0-9]*"))
                throw invalid("联系图缺少明确且一致的用途，不能绕过分组预算");
            if (kind.equals("subtitle-band")) subtitleBytes += image.bytes();
            else sceneBytes += image.bytes();
        }
        if (images.size() > MAX_INPUTS || subtitleBytes > MAX_TOTAL_BYTES || sceneBytes > MAX_TOTAL_BYTES)
            throw invalid("本集联系图超过32张，或字幕组、全画面及补看组任一超过20MB；原视频已保留，不能静默缩字或丢帧");
    }

    private void active(OutlineJob job) {
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("整集原画面处理已停止");
        store.requireRunning(job);
    }

    private static void verifyOutput(Path directory, Path log, int maxFrames) throws IOException {
        if (Files.size(log) > 8L * 1024 * 1024) throw invalid("原画面采样日志超过8MB");
        long bytes = 0; int count = 0;
        try (var entries = Files.list(directory.resolve("native"))) {
            for (Path path : entries.toList()) {
                if (!path.getFileName().toString().matches("frame-\\d{4}\\.jpg")) continue;
                long size = Files.size(path); bytes += size; count++;
                if (size > MAX_INPUT_BYTES || bytes > MAX_RAW_BYTES || count > maxFrames)
                    throw invalid("原画面采样超出保存限制，原视频已保留");
            }
        }
    }

    private static void drain(Process process) {
        boolean interrupted = Thread.interrupted();
        try {
            if (process.isAlive()) process.destroy();
            try {
                if (!process.waitFor(2, TimeUnit.SECONDS)) process.destroyForcibly();
            } catch (InterruptedException ignored) { interrupted = true; process.destroyForcibly(); }
            while (process.isAlive()) {
                try { process.waitFor(); }
                catch (InterruptedException ignored) { interrupted = true; process.destroyForcibly(); }
            }
        } finally { if (interrupted) Thread.currentThread().interrupt(); }
    }

    private static String digest(Path path) throws IOException {
        MessageDigest digest = sha256();
        try (var input = Files.newInputStream(path)) {
            byte[] buffer = new byte[1024 * 1024]; int read;
            while ((read = input.read(buffer)) >= 0) {
                if (Thread.currentThread().isInterrupted()) throw new CancellationException("媒体校验已停止");
                digest.update(buffer, 0, read);
            }
        }
        return HexFormat.of().formatHex(digest.digest());
    }

    private static String digest(byte[] bytes) { return HexFormat.of().formatHex(sha256().digest(bytes)); }
    private static MessageDigest sha256() {
        try { return MessageDigest.getInstance("SHA-256"); }
        catch (NoSuchAlgorithmException impossible) { throw new IllegalStateException(impossible); }
    }
    private static String decimal(double value) { return String.format(Locale.ROOT, "%.6f", value); }
    private static double elapsed(long start) { return (System.nanoTime() - start) / 1_000_000_000.0; }
    private static BusinessException invalid(String message) { return new BusinessException(400, message); }
    public record Prepared(String key, ObjectNode context, List<AiMultimodalInputVO> inputs, String sourceSha256, boolean cacheHit) {
        public Prepared { inputs = List.copyOf(inputs); }
    }
    public record Window(double startSeconds, double endSeconds, String question) { }
    record Sample(int index, long pts, double timestampSeconds, String ref, String sha256, int width, int height, String sourceYuvChecksum) { }
    record Attachment(String id, String kind, String ref, String sha256, long bytes, int width, int height) { }
}
