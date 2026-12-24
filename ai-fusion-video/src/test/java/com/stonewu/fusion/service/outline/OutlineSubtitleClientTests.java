package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class OutlineSubtitleClientTests {
    @TempDir Path directory;

    @Test
    void keepsShortOcrLinesAndMultipartVideoSeparateFromSpeech() throws Exception {
        AtomicReference<String> upload = new AtomicReference<>();
        HttpServer server = server("{\"recognitionVersion\":\"spatial-consensus-v3\",\"sampleIntervalSeconds\":0.5,\"segments\":[{\"start\":6.5,\"end\":7.5,\"text\":\"一共六万三\",\"confidence\":0.97,\"sampleCount\":2,\"representativeTimestampSeconds\":7.0,\"bounds\":[0.1,0.7,0.9,0.9]}]}", 200, upload);
        try {
            Path video = Files.writeString(directory.resolve("video.mp4"), "source-video");
            var result = client(server).read(video, 10);
            assertThat(result.sampleIntervalSeconds()).isEqualTo(0.5);
            assertThat(result.segments()).containsExactly(new OutlineSubtitleClient.SubtitleLine(6.5, 7.5, "一共六万三", 0.97, 2, 7.0,
                    List.of(0.1, 0.7, 0.9, 0.9)));
            assertThat(upload.get()).contains("name=\"file\"", "filename=\"video.mp4\"", "source-video");
        } finally { server.stop(0); }
    }

    @Test
    void allowsConfirmedEmptySubtitlesButRejectsInvalidTimesSamplingAndText() {
        var client = new OutlineSubtitleClient(new ObjectMapper(), "http://127.0.0.1:1");
        assertThat(client.validate(new OutlineSubtitleClient.Transcript(OutlineSubtitleClient.RECOGNITION_VERSION, 0.5, List.of()), 10).segments()).isEmpty();
        assertThatThrownBy(() -> client.validate(new OutlineSubtitleClient.Transcript(OutlineSubtitleClient.RECOGNITION_VERSION, 2, List.of()), 10))
                .isInstanceOf(BusinessException.class).hasMessageContaining("半秒");
        for (List<OutlineSubtitleClient.SubtitleLine> segments : List.of(List.of(line(0, 12, "字幕", 1, 0.5)),
                List.of(line(-1, 1, "字幕", 1, 0)), List.of(line(0, 1, " ", 1, 0.5)),
                List.of(line(Double.NaN, 1, "字幕", 1, 0)),
                List.of(line(2, 3, "第二句", 1, 2.5), line(1, 2, "第一句", 1, 1.5)))) {
            assertThatThrownBy(() -> client.validate(new OutlineSubtitleClient.Transcript(OutlineSubtitleClient.RECOGNITION_VERSION, 0.5, segments), 10))
                    .isInstanceOf(BusinessException.class).hasMessageContaining("时间戳或文本无效");
        }
    }

    @Test
    void rejectsOldCacheVersionsAndInvalidSpatialMetadata() {
        var client = new OutlineSubtitleClient(new ObjectMapper(), "http://127.0.0.1:1");
        OutlineSubtitleClient.SubtitleLine valid = line(1, 2, "不付", 0.9, 1.5);
        for (String oldVersion : List.of("v1", "spatial-consensus-v2")) {
            assertThatThrownBy(() -> client.validate(new OutlineSubtitleClient.Transcript(oldVersion, 0.5, List.of(valid)), 10))
                    .isInstanceOf(BusinessException.class).hasMessageContaining("空间一致性");
        }
        for (OutlineSubtitleClient.SubtitleLine malformed : List.of(
                new OutlineSubtitleClient.SubtitleLine(1, 2, "不付", 0.9, 0, 1.5, valid.bounds()),
                new OutlineSubtitleClient.SubtitleLine(1, 2, "不付", 1.1, 2, 1.5, valid.bounds()),
                new OutlineSubtitleClient.SubtitleLine(1, 2, "不付", 0.9, 2, 2, valid.bounds()),
                new OutlineSubtitleClient.SubtitleLine(1, 2, "不付", 0.9, 2, 1.5,
                        List.of(0.0, 0.0, 0.0, 0.0)))) {
            assertThatThrownBy(() -> client.validate(new OutlineSubtitleClient.Transcript(
                    OutlineSubtitleClient.RECOGNITION_VERSION, 0.5, List.of(malformed)), 10))
                    .isInstanceOf(BusinessException.class).hasMessageContaining("时间戳或文本");
        }
    }

    private static OutlineSubtitleClient.SubtitleLine line(double start, double end, String text, double confidence, double representative) {
        return new OutlineSubtitleClient.SubtitleLine(start, end, text, confidence, 1, representative,
                List.of(0.1, 0.7, 0.9, 0.9));
    }

    @ParameterizedTest
    @ValueSource(strings = {"{}", "{\"segments\":[],\"sampleIntervalSeconds\":0.5} {}",
            "{\"segments\":[{\"start\":0,\"text\":\"少了结束时间\"}],\"sampleIntervalSeconds\":0.5}"})
    void rejectsMalformedResponseInsteadOfTreatingItAsNoSubtitles(String response) throws Exception {
        HttpServer server = server(response, 200, new AtomicReference<>());
        try {
            Path video = Files.writeString(directory.resolve("video.mp4"), "source-video");
            assertThatThrownBy(() -> client(server).read(video, 10)).isInstanceOf(BusinessException.class);
        } finally { server.stop(0); }
    }

    @Test
    void rejectsOversizedResponsesAndSidecarErrors() throws Exception {
        for (int status : List.of(200, 503)) {
            HttpServer server = server(status == 200 ? "x".repeat(2 * 1024 * 1024 + 1) : "unavailable", status, new AtomicReference<>());
            try {
                Path video = Files.writeString(directory.resolve("video.mp4"), "source-video");
                assertThatThrownBy(() -> client(server).read(video, 10)).isInstanceOf(BusinessException.class)
                        .hasMessageContaining(status == 200 ? "大小限制" : "HTTP 503");
            } finally { server.stop(0); }
        }
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void interruptionCancelsBeforeHeadersAndWhileReadingBody(boolean sendHeaders) throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        CountDownLatch received = new CountDownLatch(1), release = new CountDownLatch(1);
        AtomicReference<Throwable> failure = new AtomicReference<>();
        AtomicBoolean interrupted = new AtomicBoolean();
        server.createContext("/subtitles", exchange -> {
            try {
                exchange.getRequestBody().readAllBytes();
                if (sendHeaders) {
                    exchange.sendResponseHeaders(200, 100);
                    exchange.getResponseBody().write('{'); exchange.getResponseBody().flush();
                }
                received.countDown(); release.await(10, TimeUnit.SECONDS);
            } catch (InterruptedException exception) { Thread.currentThread().interrupt(); }
            finally { exchange.close(); }
        });
        server.start();
        Path video = Files.writeString(directory.resolve("cancel.mp4"), "source-video");
        var client = client(server);
        Thread request = Thread.ofPlatform().unstarted(() -> {
            try { client.read(video, 10); }
            catch (Throwable exception) { failure.set(exception); interrupted.set(Thread.currentThread().isInterrupted()); }
        });
        try {
            request.start(); assertThat(received.await(5, TimeUnit.SECONDS)).isTrue(); request.interrupt();
            assertThat(request.join(Duration.ofSeconds(5))).isTrue();
            assertThat(failure.get()).isInstanceOf(CancellationException.class);
            assertThat(interrupted.get()).isTrue();
        } finally {
            release.countDown(); server.stop(0); request.interrupt(); request.join(Duration.ofSeconds(5));
        }
    }

    private OutlineSubtitleClient client(HttpServer server) {
        return new OutlineSubtitleClient(new ObjectMapper(), "http://127.0.0.1:" + server.getAddress().getPort());
    }

    private HttpServer server(String body, int status, AtomicReference<String> upload) throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/subtitles", exchange -> {
            upload.set(new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8));
            byte[] response = body.getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(status, response.length);
            exchange.getResponseBody().write(response); exchange.close();
        });
        server.start(); return server;
    }
}
