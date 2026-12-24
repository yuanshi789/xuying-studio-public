package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.util.ReflectionTestUtils;

import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;

/** 明确合成合同；只连接本地测试HTTP，不连接供应商或生成剧情。 */
class OutlineNativeVideoProfileTests {
    private final ObjectMapper json = new ObjectMapper();
    @TempDir Path directory;

    private ObjectNode payload() {
        return json.createObjectNode().put("executionEngine", "codex-v1").put("codexRevision", 0)
                .put("title", "合成协议测试").put("tolerancePercent", 10)
                .put("codexModel", "gpt-6.1-sol").put("codexEffort", "ultra").put("codexConfigVersion", "codex-outline-v1");
    }

    private ObjectNode nativePayload() {
        ObjectNode saved = payload();
        OutlineCodexNativeVideoProfile.freeze(saved, "original", OutlineCodexNativeVideoProfile.PROFILE, "f".repeat(64));
        return saved;
    }

    private ObjectNode request(ObjectNode payload) {
        ObjectNode request = json.createObjectNode().put("jobId", "synthetic-job").put("revision", 0)
                .put("kind", "original").put("model", "gpt-6.1-sol").put("effort", "ultra")
                .put("configVersion", "codex-outline-v1").put("inputFingerprint", "a".repeat(64))
                .put("workerToken", "synthetic-worker");
        OutlineCodexNativeVideoProfile.copyToRequest(payload, "original", request);
        return request;
    }

    private OutlineJob job(ObjectNode payload) {
        return new OutlineJob("synthetic-job", 1, 1, "original", "running", "", null, null, 3L,
                payload, null, null, null, "synthetic-worker", LocalDateTime.now());
    }

    @Test void actualEngineBuilderForwardsFrozenNativeRolesAndPreservesOriginalSources() throws Exception {
        OutlineWorkflowFiles files = new OutlineWorkflowFiles(json, directory.toString());
        ObjectNode payload = nativePayload().put("template", files.template("synthetic-job"));
        byte[] mp4 = {0, 0, 0, 12, 'f', 't', 'y', 'p', 1, 2, 3, 4};
        String ref = files.upload("synthetic-job", new MockMultipartFile("file", "1.mp4", "video/mp4", mp4), true);
        payload.putArray("expectedEpisodes").add(1);
        payload.putObject("videos").putObject("1").put("name", "1.mp4").put("path", ref);
        OutlineCodexClient client = mock(OutlineCodexClient.class);
        OutlineCodexEngine engine = new OutlineCodexEngine(mock(OutlineWorkflowStore.class), files,
                mock(OutlineWorkflowDocuments.class), new OutlineWorkbookProcessor(), client,
                mock(OutlineCodexDeliveryGate.class), json);
        ObjectNode request = ReflectionTestUtils.invokeMethod(engine, "request", job(payload));
        assertThat(OutlineCodexNativeVideoProfile.requestRoute(request)).isEqualTo("native-original-v1");
        assertThat(request.path("nativeSourceEffort").asText()).isEqualTo("provider_default");
        assertThat(request.path("reviewConcurrency").asInt()).isEqualTo(4);
        assertThat(request.path("originalDesktopDenseAuto").asBoolean()).isFalse();
        assertThat(request.path("originalBoundedParallelAuthor").asBoolean()).isFalse();
        assertThat(request.path("input").path("videos").get(0).path("path").asText()).isEqualTo(ref);
        assertThat(files.read(ref)).containsExactly(mp4);
        assertThat(request.path("inputFingerprint").asText()).isEqualTo(OutlineCodexHashes.json(request.path("input")));
        verifyNoInteractions(client);
    }

    @Test void newEnvironmentCannotChangeLegacyOrReplacementAndTamperedNativeSnapshotIsRejected() {
        ObjectNode old = payload(), replacement = payload().put("codexEffort", "max");
        OutlineCodexNativeVideoProfile.freeze(old, "original", "legacy", "");
        OutlineCodexNativeVideoProfile.freeze(replacement, "replacement", OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE, "f".repeat(64));
        assertThat(old.has(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD)).isFalse();
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.route(old))
                .isInstanceOf(BusinessException.class).hasMessageContaining("禁止回退旧执行器");
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.requestRoute(request(old)))
                .isInstanceOf(BusinessException.class).hasMessageContaining("禁止回退旧执行器");
        assertThat(replacement.has(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD)).isTrue();
        ObjectNode saved = nativePayload(), request = request(saved);
        OutlineCodexNativeVideoProfile.verifyPersistedRequest(saved, "original", request);
        request.put("nativeSourceEffort", "high");
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.verifyPersistedRequest(saved, "original", request))
                .isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.verifyPersistedRequest(old, "original", request(saved)))
                .isInstanceOf(BusinessException.class);
        ((ObjectNode) saved.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD).path("options")).put("originalDesktopDenseAuto", true);
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.route(saved)).isInstanceOf(BusinessException.class);
    }

    @Test void onlyCurrentNativeProfilesAreRunnable() {
        assertThat(OutlineCodexNativeVideoProfile.isRunnableNative(nativePayload())).isFalse();
        ObjectNode current = payload().put("codexEffort", "max");
        OutlineCodexNativeVideoProfile.freeze(current, "original",
                OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE, "e".repeat(64));
        assertThat(OutlineCodexNativeVideoProfile.isRunnableNative(current)).isTrue();
        ObjectNode replacement = payload().put("codexEffort", "max");
        OutlineCodexNativeVideoProfile.freeze(replacement, "replacement",
                OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE, "c".repeat(64));
        assertThat(OutlineCodexNativeVideoProfile.isRunnableNative(replacement)).isTrue();
    }

    @Test void historicalEvidenceRolesStayReadableButCannotBecomeCurrentOrRunnable() {
        ObjectNode historical = payload();
        OutlineCodexNativeVideoProfile.freeze(historical, "original",
                OutlineCodexNativeVideoProfile.LEGACY_EVIDENCE_FLOW_PROFILE, "a".repeat(64));
        String before = historical.toString();
        ObjectNode outgoing = request(historical);
        assertThat(OutlineCodexNativeVideoProfile.hasValidFrozenSnapshot(historical)).isTrue();
        assertThat(OutlineCodexNativeVideoProfile.isRunnableNative(historical)).isFalse();
        assertThat(outgoing.path("nativeSourceModel").asText()).isEqualTo("gemini-3.1-pro-low");
        assertThat(outgoing.path("nativeSourceEffort").asText()).isEqualTo("provider_default");
        assertThat(outgoing.path("nativeVideoMediaProfile").asText()).isEqualTo("native-video-fps2-high-v1");
        OutlineCodexNativeVideoProfile.verifyPersistedRequest(historical, "original", outgoing);
        assertThat(historical.toString()).isEqualTo(before);
        outgoing.put("nativeWorkflowProfile", OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE);
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.requestRoute(outgoing)).isInstanceOf(BusinessException.class);
    }

    @Test void currentProfileRequiresMaxForBothSourceAndWriterRoles() {
        ObjectNode current = payload().put("codexEffort", "max");
        OutlineCodexNativeVideoProfile.freeze(current, "original", OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE, "a".repeat(64));
        ObjectNode outgoing = json.createObjectNode().put("kind", "original").put("model", "gpt-6.1-sol").put("effort", "max");
        OutlineCodexNativeVideoProfile.copyToRequest(current, "original", outgoing);
        assertThat(OutlineCodexNativeVideoProfile.requestRoute(outgoing)).isEqualTo("native-original-v1");
        assertThat(outgoing.path("nativeSourceModel").asText()).isEqualTo("gpt-6.1-sol");
        assertThat(outgoing.path("nativeSourceEffort").asText()).isEqualTo("max");
        for (String field : List.of("effort", "nativeSourceEffort")) {
            ObjectNode invalid = outgoing.deepCopy().put(field, "ultra");
            assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.requestRoute(invalid)).isInstanceOf(BusinessException.class);
        }
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.freeze(payload(), "original",
                OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE, "a".repeat(64))).isInstanceOf(BusinessException.class);
    }

    @Test void nativeInputRejectsNonMp4WrongContainerOversizeAndLegacyFallback() {
        ObjectNode saved = nativePayload();
        OutlineCodexNativeVideoProfile.validateVideo(saved,
                new MockMultipartFile("file", "1.mp4", "video/mp4", new byte[]{0,0,0,8,'f','t','y','p'}));
        for (String name : List.of("1.mov", "1.mkv", "1.xlsx"))
            assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.validateVideo(saved,
                    new MockMultipartFile("file", name, "video/mp4", new byte[]{0,0,0,8,'f','t','y','p'})))
                    .isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.validateVideo(saved,
                new MockMultipartFile("file", "1.mp4", "video/mp4", new byte[]{1,2,3,4,5,6,7,8})))
                .isInstanceOf(BusinessException.class);
        MockMultipartFile oversized = new MockMultipartFile("file", "1.mp4", "video/mp4", new byte[]{0,0,0,8,'f','t','y','p'}) {
            @Override public long getSize() { return OutlineCodexNativeVideoProfile.MAX_VIDEO_BYTES + 1; }
        };
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.validateVideo(saved, oversized)).isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.validateVideo(payload(),
                new MockMultipartFile("file", "1.mov", "video/mov", new byte[]{1})))
                .isInstanceOf(BusinessException.class);
    }

    @Test void fullNativeLifecycleAndStopByInputUseOnlyFrozenRouteAndMissingRouteCannotFallback() throws Exception {
        List<String> legacy = new ArrayList<>(), nativeCalls = new ArrayList<>();
        HttpServer legacyServer = server(legacy), nativeServer = server(nativeCalls);
        try {
            Path token = directory.resolve("synthetic-token");
            Files.writeString(token, "synthetic-only");
            OutlineCodexClient client = new OutlineCodexClient(json, url(legacyServer), token.toString());
            ReflectionTestUtils.setField(client, "nativeRunnerUrl", url(nativeServer));
            ObjectNode saved = nativePayload(), request = request(saved);
            saved.putObject("codexExecution").put("workerToken", "synthetic-worker").set("request", request);
            OutlineCodexClient selected = client.forRequest(request);
            client.find(request); client.create(request);
            selected.get("synthetic-run"); selected.attach("synthetic-run", "synthetic-worker", null, true);
            assertThat(client.quiesce(job(saved))).isTrue();
            client.delete("synthetic-run", "native-original-v1"); client.deleteJob("synthetic-job", "native-original-v1");
            assertThat(nativeCalls).hasSize(7);
            assertThat(nativeCalls).anyMatch(item -> item.startsWith("POST /v1/runs/stop-by-input"));
            assertThat(legacy).isEmpty();
            assertThatThrownBy(() -> client.find(request(payload()))).isInstanceOf(BusinessException.class);
            assertThat(legacy).isEmpty();
            ObjectNode invalid = request.deepCopy().put("runnerRoute", "legacy");
            assertThatThrownBy(() -> client.create(invalid)).isInstanceOf(BusinessException.class);
            ReflectionTestUtils.setField(client, "nativeRunnerUrl", "");
            assertThatThrownBy(() -> client.create(request)).isInstanceOf(BusinessException.class);
            assertThat(nativeCalls).hasSize(7);
            assertThat(legacy).isEmpty();
        } finally {
            legacyServer.stop(0); nativeServer.stop(0);
        }
    }

    @Test void completionMustBindNativeAuditToActualVideoAndCannotClaimFrameBasedReceipt() {
        ObjectNode request = request(nativePayload());
        request.putObject("input").putArray("videos").addObject().put("episode", 1).put("sha256", "b".repeat(64));
        ObjectNode state = json.createObjectNode().put("status", "completed").put("runtimeFingerprint", "f".repeat(64))
                .put("runtimeVersion", "codex-outline-v1");
        ObjectNode receipt = state.putObject("receipt").put("runtimeFingerprint", "f".repeat(64))
                .put("nativeSourceModel", "gemini-3.1-pro-low").put("nativeSourceEffort", "provider_default")
                .put("localFramesExtracted", 0);
        ObjectNode pass = receipt.putArray("bodyPasses").addObject().put("episode", 1).put("videoSha256", "b".repeat(64))
                .put("nativeVideoCallId", "synthetic-only-call").put("nativeAuditSha256", "c".repeat(64));
        OutlineCodexNativeVideoProfile.verifyRuntime(request, state);
        pass.put("videoSha256", "d".repeat(64));
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.verifyRuntime(request, state)).isInstanceOf(BusinessException.class);
        pass.put("videoSha256", "b".repeat(64)); receipt.put("localFramesExtracted", 1);
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.verifyRuntime(request, state)).isInstanceOf(BusinessException.class);
    }

    private HttpServer server(List<String> calls) throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            calls.add(exchange.getRequestMethod() + " " + exchange.getRequestURI());
            exchange.getRequestBody().readAllBytes();
            byte[] response = "{\"status\":\"stopped\",\"quiescent\":true}".getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(200, response.length);
            exchange.getResponseBody().write(response); exchange.close();
        });
        server.start(); return server;
    }

    private String url(HttpServer server) { return "http://127.0.0.1:" + server.getAddress().getPort(); }
}
