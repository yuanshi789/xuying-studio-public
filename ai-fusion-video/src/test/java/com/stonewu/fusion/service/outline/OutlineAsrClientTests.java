package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Segment;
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

class OutlineAsrClientTests {

    @TempDir
    Path directory;

    @Test
    void sendsWavMultipartToConfiguredSidecarAndRetainsDialogueTimestamps() throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        AtomicReference<String> requestBody = new AtomicReference<>();
        server.createContext("/transcribe", exchange -> {
            requestBody.set(new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8));
            byte[] response = "{\"text\":\"你好\",\"language\":\"zh\",\"segments\":[{\"start\":0.5,\"end\":1.5,\"text\":\"你好\"}]}"
                    .getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, response.length);
            exchange.getResponseBody().write(response);
            exchange.close();
        });
        server.start();
        try {
            Path wav = Files.writeString(directory.resolve("audio.wav"), "fixture-wav");
            var client = new OutlineAsrClient(new ObjectMapper(), "http://127.0.0.1:" + server.getAddress().getPort());
            var result = client.transcribe(wav, 3);

            assertThat(result.text()).isEqualTo("你好");
            assertThat(result.segments()).containsExactly(new Segment(0.5, 1.5, "你好"));
            assertThat(requestBody.get()).contains("name=\"file\"", "filename=\"audio.wav\"", "audio/wav", "fixture-wav");
        } finally {
            server.stop(0);
        }
    }

    @Test
    void rejectsTranscriptWithoutTimestampsOrOutsideVideoInsteadOfDroppingDialogue() {
        var client = new OutlineAsrClient(new ObjectMapper(), "http://127.0.0.1:1");
        assertThatThrownBy(() -> client.validate(new OutlineAsrClient.Transcript("对白", List.of(), "zh"), 10))
                .isInstanceOf(BusinessException.class).hasMessageContaining("没有时间戳");
        assertThatThrownBy(() -> client.validate(new OutlineAsrClient.Transcript("对白",
                List.of(new Segment(0, 50, "对白")), "zh"), 10))
                .isInstanceOf(BusinessException.class).hasMessageContaining("时间戳或文本无效");
        assertThat(client.validate(new OutlineAsrClient.Transcript("", List.of(), "zh"), 10).segments()).isEmpty();
    }

    @Test
    void rejectsUnavailableAsrInsteadOfReturningSuccessfulEmptyTranscript() throws Exception {
        Path wav = Files.writeString(directory.resolve("audio.wav"), "fixture-wav");
        var client = new OutlineAsrClient(new ObjectMapper(), "http://127.0.0.1:1");
        assertThatThrownBy(() -> client.transcribe(wav, 10)).isInstanceOf(BusinessException.class)
                .hasMessageContaining("本集尚未提取完成");
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void interruptsInFlightTranscriptionBeforeHeadersAndWhileReadingBody(boolean sendHeaders) throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        CountDownLatch received = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        AtomicReference<Throwable> failure = new AtomicReference<>();
        AtomicBoolean interrupted = new AtomicBoolean();
        server.createContext("/transcribe", exchange -> {
            try {
                exchange.getRequestBody().readAllBytes();
                if (sendHeaders) {
                    exchange.sendResponseHeaders(200, 100);
                    exchange.getResponseBody().write('{');
                    exchange.getResponseBody().flush();
                }
                received.countDown();
                release.await(10, TimeUnit.SECONDS);
            } catch (InterruptedException exception) {
                Thread.currentThread().interrupt();
            } finally {
                exchange.close();
            }
        });
        server.start();
        Path wav = Files.writeString(directory.resolve("cancel.wav"), "fixture-wav");
        var client = new OutlineAsrClient(new ObjectMapper(), "http://127.0.0.1:" + server.getAddress().getPort());
        Thread request = Thread.ofPlatform().unstarted(() -> {
            try {
                client.transcribe(wav, 3);
            } catch (Throwable exception) {
                failure.set(exception);
                interrupted.set(Thread.currentThread().isInterrupted());
            }
        });
        try {
            request.start();
            assertThat(received.await(5, TimeUnit.SECONDS)).isTrue();
            request.interrupt();
            assertThat(request.join(Duration.ofSeconds(5))).isTrue();
            assertThat(failure.get()).isInstanceOf(CancellationException.class).hasMessageContaining("已停止");
            assertThat(interrupted.get()).isTrue();
        } finally {
            release.countDown();
            server.stop(0);
            request.interrupt();
            request.join(Duration.ofSeconds(5));
        }
    }
}
