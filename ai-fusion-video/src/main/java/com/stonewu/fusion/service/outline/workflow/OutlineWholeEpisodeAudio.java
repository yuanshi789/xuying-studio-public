package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineAsrClient;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Prepared;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.concurrent.CancellationException;

/** 独立原图审查要求补听时才转写；保留真实时间段，不将模型猜测当对白。 */
@Component
@RequiredArgsConstructor
public class OutlineWholeEpisodeAudio {
    private static final String VERSION = "whole-audio-v1";
    private final OutlineWorkflowFiles files;
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowCancellation cancellation;
    private final OutlineMediaExtractor extractor;
    private final OutlineAsrClient asr;
    private final ObjectMapper mapper;

    public Prepared supplement(OutlineJob job, int episode, Prepared media) throws IOException {
        try (var scope = cancellation.enter(job)) {
            active(job);
            String sourceRef = job.payload().path("videos").path(Integer.toString(episode)).path("path").asText();
            if (!sourceRef.startsWith(job.id() + "/"))
                throw new BusinessException(409, "补听原文件不属于本任务");
            Path source = files.path(sourceRef);
            if (!digest(job, source).equals(media.sourceSha256()))
                throw new BusinessException(409, "原视频与整集画面不一致，不能补充语音");
            double duration = media.context().path("durationSeconds").asDouble(Double.NaN);
            if (!Double.isFinite(duration) || duration <= 0 || duration > 600
                    || !media.context().path("hasAudio").isBoolean())
                throw new BusinessException(502, "整集语音补充缺少有效媒体信息");
            JsonNode prior = media.context().path("audioSupplement");
            if (!prior.isMissingNode()) {
                if (!prior.isObject() || !prior.path("version").asText().equals(VERSION)
                        || !prior.path("sourceSha256").asText().equals(media.sourceSha256())
                        || !prior.path("hasAudio").equals(media.context().path("hasAudio")))
                    throw new BusinessException(502, "已补听材料与本集原视频不一致");
                if (!media.context().path("segments").isArray()
                        || !media.context().path("audioProvided").isBoolean()
                        || media.context().path("audioProvided").asBoolean() != prior.path("hasAudio").asBoolean())
                    throw new BusinessException(502, "已补听材料缺少有效转写标记");
                if (prior.path("hasAudio").asBoolean()) {
                    ObjectNode value = mapper.createObjectNode().put("text", media.context().path("transcript").asText())
                            .put("language", media.context().path("language").asText());
                    value.set("segments", media.context().path("segments"));
                    asr.validate(mapper.treeToValue(value, OutlineAsrClient.Transcript.class), duration);
                } else if (!media.context().path("segments").isEmpty())
                    throw new BusinessException(502, "无音轨原片不能含语音转写片段");
                active(job);
                return media;
            }
            if (!media.context().path("hasAudio").asBoolean()) {
                ObjectNode context = media.context().deepCopy();
                context.putObject("audioSupplement").put("version", VERSION).put("hasAudio", false)
                        .put("sourceSha256", media.sourceSha256());
                context.putArray("segments");
                context.put("audioProvided", false);
                active(job);
                return amended(media, context, false);
            }
            String ref = job.id() + "/" + VERSION + "/" + episode + "-" + media.sourceSha256() + ".json";
            JsonNode cached = files.json(ref);
            OutlineAsrClient.Transcript transcript;
            boolean cacheHit = cached != null;
            if (cached != null) {
                if (!cached.path("version").asText().equals(VERSION)
                        || !cached.path("sourceSha256").asText().equals(media.sourceSha256())
                        || Double.compare(cached.path("durationSeconds").asDouble(Double.NaN), duration) != 0)
                    throw new BusinessException(502, "整集语音检查点与本次原片不一致");
                JsonNode value = cached.path("transcript");
                if (!cached.path("transcriptFingerprint").asText().equals(OutlineWorkflowCheckpoints.fingerprint(value.toString())))
                    throw new BusinessException(502, "整集语音检查点校验失败");
                transcript = asr.validate(mapper.treeToValue(value, OutlineAsrClient.Transcript.class), duration);
            } else {
                store.progress(job, "补听第" + episode + "集的对白与旁白");
                Path parent = files.path(job.id() + "/" + VERSION);
                Files.createDirectories(parent);
                Path attempt = Files.createTempDirectory(parent, "attempt-");
                active(job);
                Path audio = extractor.extractAudio(source, attempt, duration);
                active(job);
                transcript = asr.transcribe(audio, duration);
                active(job);
                ObjectNode receipt = mapper.createObjectNode().put("version", VERSION)
                        .put("sourceSha256", media.sourceSha256()).put("durationSeconds", duration);
                JsonNode value = mapper.valueToTree(transcript);
                receipt.set("transcript", value);
                receipt.put("transcriptFingerprint", OutlineWorkflowCheckpoints.fingerprint(value.toString()));
                if (!digest(job, source).equals(media.sourceSha256()))
                    throw new BusinessException(409, "语音处理期间原视频发生变化，不能保存补听结果");
                active(job);
                store.saveMediaCheckpoint(job, () -> files.writeJson(ref, receipt));
            }
            active(job);
            ObjectNode context = media.context().deepCopy();
            context.set("segments", mapper.valueToTree(transcript.segments()));
            context.put("transcript", transcript.text()).put("language", transcript.language()).put("audioProvided", true);
            context.putObject("audioSupplement").put("version", VERSION).put("hasAudio", true)
                    .put("sourceSha256", media.sourceSha256());
            return amended(media, context, cacheHit);
        }
    }

    private Prepared amended(Prepared media, ObjectNode context, boolean cacheHit) {
        String key = "whole-media-audio-" + OutlineWorkflowCheckpoints.fingerprint(context.toString());
        return new Prepared(key, context, media.inputs(), media.sourceSha256(), cacheHit);
    }

    private void active(OutlineJob job) {
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("整集补听已停止");
        store.requireRunning(job);
    }

    private String digest(OutlineJob job, Path path) throws IOException {
        active(job);
        try {
            MessageDigest hash = MessageDigest.getInstance("SHA-256");
            try (var input = Files.newInputStream(path)) {
                byte[] buffer = new byte[128 * 1024];
                int count;
                while ((count = input.read(buffer)) >= 0) {
                    active(job);
                    hash.update(buffer, 0, count);
                }
            }
            return HexFormat.of().formatHex(hash.digest());
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException("SHA-256 unavailable", impossible);
        }
    }
}
