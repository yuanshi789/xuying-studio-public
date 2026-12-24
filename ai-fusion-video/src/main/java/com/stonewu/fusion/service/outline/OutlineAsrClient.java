package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Segment;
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

import java.net.http.HttpClient;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.TimeUnit;

/** ASR 地址来自服务器配置，不接受用户 URL。 */
@Component
public class OutlineAsrClient {

    private static final int MAX_RESPONSE_BYTES = 2 * 1024 * 1024;
    private final RestClient client;
    private final ObjectMapper mapper;
    @Value("${STUDIO_TRANSCRIBE:}")
    private String transcribeTool = "";
    @Value("${STUDIO_PYTHON:}")
    private String python;
    @Value("${STUDIO_MEDIA_HOME:}")
    private String mediaHome;
    @Value("${STUDIO_PYTHON_PATH:}")
    private String pythonPath;

    public OutlineAsrClient(ObjectMapper mapper,
            @Value("${OUTLINE_ASR_URL:http://asr:8000}") String baseUrl) {
        this.mapper = mapper;
        // JDK HTTP 在等待响应头及响应正文时均响应线程中断，停止任务不必等待转写超时。
        HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(10)).build();
        JdkClientHttpRequestFactory factory = new JdkClientHttpRequestFactory(http);
        factory.setReadTimeout(Duration.ofMinutes(10));
        client = RestClient.builder().baseUrl(baseUrl).requestFactory(factory).build();
    }

    public Transcript transcribe(Path audio, double duration) {
        ensureActive();
        if (!transcribeTool.isBlank()) return localTranscript(audio, duration);
        HttpHeaders headers = new HttpHeaders();
        headers.setContentType(MediaType.parseMediaType("audio/wav"));
        LinkedMultiValueMap<String, Object> form = new LinkedMultiValueMap<>();
        form.add("file", new HttpEntity<>(new FileSystemResource(audio), headers));
        try {
            Transcript result = client.post().uri("/transcribe")
                    .contentType(MediaType.MULTIPART_FORM_DATA).body(form)
                    .exchange((request, response) -> {
                        if (!response.getStatusCode().is2xxSuccessful()) {
                            throw new BusinessException(502, "语音转写服务失败（HTTP "
                                    + response.getStatusCode().value() + "），请稍后重试；本集尚未提取完成");
                        }
                        byte[] bytes = response.getBody().readNBytes(MAX_RESPONSE_BYTES + 1);
                        if (bytes.length > MAX_RESPONSE_BYTES) {
                            throw invalid("语音转写结果过大");
                        }
                        return mapper.readValue(bytes, Transcript.class);
                    });
            ensureActive();
            return validate(result, duration);
        } catch (BusinessException exception) {
            throw exception;
        } catch (RestClientException | IllegalArgumentException exception) {
            ensureActive();
            throw new BusinessException(502, "无法完成语音转写，请检查转写服务连接与响应格式；本集尚未提取完成");
        }
    }

    private Transcript localTranscript(Path audio, double duration) {
        Process process = null;
        Path result = audio.resolveSibling("transcript.json");
        try {
            ProcessBuilder command = new ProcessBuilder(python, "-B", transcribeTool, audio.toString());
            command.directory(audio.getParent().toFile());
            var env = command.environment();
            env.clear();
            env.put("HOME", mediaHome);
            env.put("PATH", "/usr/bin:/bin");
            env.put("PYTHONPATH", pythonPath);
            env.put("LANG", "en_US.UTF-8");
            process = command.redirectOutput(result.toFile())
                    .redirectError(audio.resolveSibling("transcription-error.log").toFile()).start();
            if (!process.waitFor(10, TimeUnit.MINUTES)) throw invalid("本机语音转写超时，已保留音轨和原片");
            if (process.exitValue() != 0 || Files.size(result) > MAX_RESPONSE_BYTES)
                throw invalid("本机语音转写失败，请检查离线模型和转写环境；已保留音轨和原片");
            return validate(mapper.readValue(Files.readAllBytes(result), Transcript.class), duration);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new CancellationException("本机语音转写已停止");
        } catch (IOException failure) {
            throw invalid("无法读取本机语音转写结果，已保留原片");
        } finally {
            if (process != null && process.isAlive()) process.destroyForcibly();
        }
    }

    private void ensureActive() {
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("语音转写已停止");
    }

    public Transcript validate(Transcript result, double duration) {
        if (result == null || result.text() == null || result.segments() == null
                || result.text().length() > 200000 || result.segments().size() > 10000) {
            throw invalid("语音转写响应缺少有效文本或时间戳分段");
        }
        if (!result.text().isBlank() && result.segments().isEmpty()) {
            throw invalid("语音转写响应有文本但没有时间戳分段");
        }
        double previousStart = -1;
        for (Segment segment : result.segments()) {
            if (segment == null || segment.text() == null || segment.text().isBlank()
                    || segment.text().length() > 20000 || !Double.isFinite(segment.start())
                    || !Double.isFinite(segment.end()) || segment.start() < 0
                    || segment.end() < segment.start() || segment.end() > duration + 1
                    || segment.start() < previousStart) {
                throw invalid("语音转写时间戳或文本无效，不能生成完整大纲");
            }
            previousStart = segment.start();
        }
        return new Transcript(result.text(), List.copyOf(result.segments()), result.language());
    }

    private BusinessException invalid(String message) {
        return new BusinessException(502, message);
    }

    public record Transcript(String text, List<Segment> segments, String language) { }
}
