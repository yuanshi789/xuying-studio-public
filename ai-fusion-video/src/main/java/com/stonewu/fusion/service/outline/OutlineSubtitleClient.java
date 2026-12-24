package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.ObjectReader;
import com.stonewu.fusion.common.BusinessException;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.io.FileSystemResource;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.stereotype.Component;
import org.springframework.util.LinkedMultiValueMap;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;

import java.io.IOException;
import java.net.http.HttpClient;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CancellationException;

/** 字幕OCR独立于ASR，保留来源与时间戳；服务地址只接受服务器配置。 */
@Component
public class OutlineSubtitleClient {
    public static final String CACHE_VERSION = "v3";
    public static final String RECOGNITION_VERSION = "spatial-consensus-" + CACHE_VERSION;
    private static final int MAX_RESPONSE_BYTES = 2 * 1024 * 1024;
    private final RestClient client;
    private final ObjectMapper mapper;

    public OutlineSubtitleClient(ObjectMapper mapper,
            @Value("${OUTLINE_OCR_URL:http://asr:8000}") String baseUrl) {
        this.mapper = mapper;
        HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(10)).build();
        JdkClientHttpRequestFactory factory = new JdkClientHttpRequestFactory(http);
        factory.setReadTimeout(Duration.ofMinutes(25));
        client = RestClient.builder().baseUrl(baseUrl).requestFactory(factory).build();
    }

    public Transcript read(Path video, double duration) {
        ensureActive();
        if (!Double.isFinite(duration) || duration <= 0 || duration > 600.1)
            throw new BusinessException(400, "字幕识别仅支持600秒以内的视频");
        return validate(recognize(video), duration);
    }

    /** 可与语音处理并行；调用方必须取得真实媒体时长并validate后才能保存或使用结果。 */
    public Transcript recognize(Path video) {
        ensureActive();
        try {
            if (!Files.isRegularFile(video) || Files.size(video) == 0 || Files.size(video) > 100L * 1024 * 1024)
                throw new BusinessException(400, "字幕识别视频必须存在且不超过100MB");
        } catch (IOException exception) {
            throw new BusinessException(500, "字幕识别源视频不可读取");
        }
        HttpHeaders headers = new HttpHeaders();
        headers.setContentType(MediaType.APPLICATION_OCTET_STREAM);
        LinkedMultiValueMap<String, Object> form = new LinkedMultiValueMap<>();
        form.add("file", new HttpEntity<>(new FileSystemResource(video), headers));
        try {
            Transcript result = client.post().uri("/subtitles")
                    .contentType(MediaType.MULTIPART_FORM_DATA).body(form)
                    .exchange((request, response) -> {
                        if (!response.getStatusCode().is2xxSuccessful())
                            throw invalid("字幕识别服务失败（HTTP " + response.getStatusCode().value() + "），本集尚未提取完成");
                        byte[] bytes = response.getBody().readNBytes(MAX_RESPONSE_BYTES + 1);
                        if (bytes.length > MAX_RESPONSE_BYTES) throw invalid("字幕识别结果超过大小限制");
                        return transcriptReader().readValue(bytes);
                    });
            ensureActive();
            return result;
        } catch (BusinessException exception) {
            throw exception;
        } catch (RestClientException | IllegalArgumentException exception) {
            ensureActive();
            throw invalid("无法完成字幕识别，请检查服务连接与响应格式；本集尚未提取完成");
        }
    }

    public Transcript readCheckpoint(JsonNode saved, double duration) {
        ensureActive();
        try {
            return validate(transcriptReader().readValue(saved.toString()), duration);
        } catch (IOException | IllegalArgumentException exception) {
            throw invalid("字幕检查点缺少有效的空间识别字段，原文件已保留");
        }
    }

    private ObjectReader transcriptReader() {
        return mapper.readerFor(Transcript.class)
                .with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS)
                .with(DeserializationFeature.FAIL_ON_NULL_FOR_PRIMITIVES)
                .with(DeserializationFeature.FAIL_ON_MISSING_CREATOR_PROPERTIES)
                .without(DeserializationFeature.ACCEPT_FLOAT_AS_INT);
    }

    public Transcript validate(Transcript result, double duration) {
        if (!Double.isFinite(duration) || duration <= 0 || duration > 600.1 || result == null
                || !RECOGNITION_VERSION.equals(result.recognitionVersion()) || result.sampleIntervalSeconds() != 0.5
                || result.segments() == null || result.segments().size() > 10000)
            throw invalid("字幕识别响应缺少有效的空间一致性版本、半秒采样及时间戳分段");
        double previousStart = -1;
        long characters = 0;
        for (SubtitleLine segment : result.segments()) {
            if (!validLine(segment, duration) || segment.start() < previousStart)
                throw invalid("字幕识别时间戳或文本无效，不能生成完整大纲");
            characters += segment.text().length();
            if (characters > 200000) throw invalid("字幕识别文本超过大小限制");
            previousStart = segment.start();
        }
        return new Transcript(RECOGNITION_VERSION, result.sampleIntervalSeconds(), List.copyOf(result.segments()));
    }

    private void ensureActive() {
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("字幕识别已停止");
    }

    private BusinessException invalid(String message) { return new BusinessException(502, message); }

    private static boolean validBounds(List<Double> bounds) {
        return bounds != null && bounds.size() == 4 && bounds.stream().allMatch(value -> value != null && Double.isFinite(value))
                && bounds.get(0) >= 0 && bounds.get(1) >= 0 && bounds.get(2) <= 1 && bounds.get(3) <= 1
                && bounds.get(2) > bounds.get(0) && bounds.get(3) > bounds.get(1);
    }

    static boolean validLine(SubtitleLine line, double duration) {
        return line != null && line.text() != null && !line.text().isBlank() && line.text().length() <= 20000
                && Double.isFinite(line.start()) && Double.isFinite(line.end()) && line.start() >= 0
                && line.end() > line.start() && line.end() <= duration + 0.5
                && line.sampleCount() >= 1 && line.sampleCount() <= 1201
                && Double.isFinite(line.confidence()) && line.confidence() >= 0 && line.confidence() <= 1
                && Double.isFinite(line.representativeTimestampSeconds())
                && line.representativeTimestampSeconds() >= line.start()
                && line.representativeTimestampSeconds() < line.end() && validBounds(line.bounds());
    }

    public record SubtitleLine(double start, double end, String text, double confidence, int sampleCount,
            double representativeTimestampSeconds, List<Double> bounds) { }

    public record Transcript(String recognitionVersion, double sampleIntervalSeconds, List<SubtitleLine> segments) { }
}
