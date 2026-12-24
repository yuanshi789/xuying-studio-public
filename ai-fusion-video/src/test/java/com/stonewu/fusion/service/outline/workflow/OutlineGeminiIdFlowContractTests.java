package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.test.util.ReflectionTestUtils;

import java.time.Instant;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class OutlineGeminiIdFlowContractTests {
    private final ObjectMapper json = new ObjectMapper();
    private final OutlineNativeEvidenceFlowTests source = new OutlineNativeEvidenceFlowTests();

    private ObjectNode payload() {
        ObjectNode payload = json.createObjectNode().put("executionEngine", "codex-v1")
                .put("title", "合成协议测试").put("tolerancePercent", 10).put("codexRevision", 0)
                .put("codexModel", "gpt-6.1-sol").put("codexEffort", "max").put("codexConfigVersion", "codex-outline-v1");
        OutlineCodexNativeVideoProfile.freeze(payload, "original", OutlineCodexNativeVideoProfile.GEMINI_ID_FLOW_PROFILE, "f".repeat(64));
        return payload;
    }

    private ObjectNode request(ObjectNode payload) { return ReflectionTestUtils.invokeMethod(source, "request", payload); }

    private ObjectNode state(ObjectNode request, boolean supplement, boolean risk) {
        ObjectNode state = risk ? ReflectionTestUtils.invokeMethod(source, "sampledRiskState", request, "corrected")
                : ReflectionTestUtils.invokeMethod(source, "evidenceState", request, supplement);
        ObjectNode receipt = (ObjectNode) state.path("receipt");
        receipt.put("mediaMode", OutlineCodexNativeVideoProfile.GEMINI_ID_FLOW_PROFILE)
                .put("nativeWorkflowProfile", OutlineCodexNativeVideoProfile.GEMINI_ID_FLOW_PROFILE)
                .put("nativeSourceModel", "gemini-3.1-pro-low").put("nativeSourceEffort", "provider_default")
                .put("localFramesExtracted", 0).put("castIndexFramesExtracted", 0);
        nativeCall((ObjectNode) receipt.path("castIndexCall"));
        ((ObjectNode) receipt.path("castIndex")).set("sourceCall", receipt.path("castIndexCall").deepCopy());
        ObjectNode validation = (ObjectNode) receipt.path("programValidations").get(0);
        nativeCall((ObjectNode) validation.path("sourceVideoReadCall"));
        if (supplement || risk) {
            ObjectNode call = (ObjectNode) validation.path("sourceSupplementCall");
            nativeCall(call);
            ObjectNode attempt = (ObjectNode) receipt.path("sourceSupplementAttempts").path("1").get(0);
            attempt.put("model", "gemini-3.1-pro-low").put("effectiveEffort", "provider_default");
            if (risk) {
                ObjectNode observation = json.createObjectNode().put("start", 1).put("end", 2).put("channel", "visual")
                        .put("text", "").put("observation", "合成画面观察").put("episode", 1)
                        .put("videoSHA256", call.path("videoSHA256").asText()).put("callId", call.path("callId").asText())
                        .put("requestSHA256", call.path("requestSHA256").asText())
                        .put("responseSHA256", call.path("responseSHA256").asText())
                        .put("resultSHA256", call.path("resultSHA256").asText())
                        .put("classification", "unreviewed_native_video_observation").put("factPass", false);
                call.remove(List.of("sourceFrames", "subtitleSegments", "subtitleSources"));
                call.putArray("sourceVideoObservations").add(observation);
                ObjectNode check = (ObjectNode) validation.path("sourceRiskChecks").path("checks").get(0);
                check.putObject("mediaReferences").putArray("videoObservations").add(observation.deepCopy());
                ObjectNode declared = (ObjectNode) validation.path("sourceRiskChecks").path("declaredRisks").get(0);
                declared.putObject("sourceRefs").putArray("videoObservations");
                ObjectNode raw = declared.deepCopy(); raw.remove(List.of("before", "primaryMediaReferences"));
                ((ObjectNode) validation.path("sourceRiskChecks")).put("riskSetSha256", OutlineCodexHashes.json(json.createArrayNode().add(raw)));
                ((ObjectNode) receipt.path("sourceRiskChecks")).set("1", validation.path("sourceRiskChecks").deepCopy());
            }
            attempt.set("call", call.deepCopy());
        }
        refresh(state);
        return state;
    }

    private void nativeCall(ObjectNode call) {
        call.put("model", "gemini-3.1-pro-low").put("effort", "provider_default").put("videoIncluded", true)
                .put("derivedMediaIncluded", false).put("audioTrackIncluded", true).put("finishReason", "STOP")
                .put("transport", "gemini-native-video").put("sourceReadMode", "complete-original-mp4-with-audio")
                .put("mediaProfile", "native-video-fps2-high-v1").put("localFramesExtracted", 0).put("inputImages", 0)
                .put("completeVideoSubmitted", true).put("completeVideoRead", false)
                .put("windowSelection", "prompt_only").put("providerWindowVerified", false);
        call.putObject("responseDiagnostics").putObject("gatewayConfiguration")
                .put("schema", "outline-execution-config-v1").put("model", "gemini-3.1-pro-low")
                .put("requestedEffort", "provider_default").put("effectiveEffort", "provider_default")
                .put("transport", "gemini-generate-content").put("networkRoute", "direct_https")
                .put("providerOrigin", "https://sub2.jubaohuyuxlb.com")
                .put("endpoint", "/v1beta/models/gemini-3.1-pro-low:generateContent")
                .put("sourceMode", "complete-original-mp4-with-audio")
                .put("gatewayConfigurationObserved", true).put("providerExecutionVerified", false);
    }

    private void refresh(ObjectNode state) {
        ReflectionTestUtils.invokeMethod(source, "refreshValidationHash", (ObjectNode) state.path("receipt"));
    }

    private JsonNode validate(ObjectNode payload, ObjectNode request, ObjectNode state) {
        OutlineJob job = ReflectionTestUtils.invokeMethod(source, "job", payload, "running");
        return OutlineCodexProgramDeliveryGate.validate(new OutlineWorkflowDocuments(), job, request, state, List.of(1));
    }

    @Test
    void historicalProfilePreservesGeminiVideoAndGptMaxWritingButIsReadOnly() {
        ObjectNode payload = payload(), request = request(payload);
        assertThat(OutlineCodexNativeVideoProfile.isRunnableNative(payload)).isFalse();
        assertThat(request.path("nativeSourceModel").asText()).isEqualTo("gemini-3.1-pro-low");
        assertThat(request.path("nativeSourceEffort").asText()).isEqualTo("provider_default");
        assertThat(request.path("model").asText()).isEqualTo("gpt-6.1-sol");
        assertThat(request.path("effort").asText()).isEqualTo("max");
        assertThat(request.path("workflowPlanVersion").asText()).isEqualTo("typed-cast-evidence-v3");
        for (boolean supplement : List.of(false, true)) {
            ObjectNode state = state(request, supplement, false);
            assertThat(validate(payload, request, state)).isEqualTo(state.path("result"));
        }
    }

    @Test
    void newRiskProofBindsNativeVideoObservationAndKeepsFactPassFalse() {
        ObjectNode payload = payload(), request = request(payload), state = state(request, true, true);
        assertThat(validate(payload, request, state)).isEqualTo(state.path("result"));
        assertThat(state.path("receipt").path("sourceRiskChecks").path("1").path("factPass").asBoolean(true)).isFalse();
    }

    @Disabled("Public release excludes the private cross-runtime receipt fixture")
    @Test
    void acceptsExactRiskReferencesProducedByPythonNativeVideoWorkflow() throws Exception {
        JsonNode fixture = json.readTree(Files.readString(Path.of("../docker/outline-codex/tests/fixtures/gemini_mp4_source_risk_receipt.json")));
        assertThat(fixture.path("fixtureClassification").asText()).isEqualTo("synthetic-no-provider-execution");
        JsonNode check = fixture.path("sourceRiskChecks").path("checks").get(0);
        ReflectionTestUtils.invokeMethod(OutlineCodexProgramDeliveryGate.class, "nativeVideoRiskReferences",
                check.path("mediaReferences"), fixture.path("supplementCall"), fixture.path("video"), 1, check.path("window"));
    }

    @ParameterizedTest
    @ValueSource(strings = {"videoIncluded", "derivedMediaIncluded", "audioTrackIncluded", "localFramesExtracted",
            "finishReason", "sourceReadMode", "transport", "model", "effort", "mediaProfile",
            "completeVideoSubmitted", "completeVideoRead", "windowSelection", "providerWindowVerified"})
    void refusesIncompleteOrOldMediaReceipts(String field) {
        ObjectNode payload = payload(), request = request(payload), state = state(request, false, false);
        ObjectNode call = (ObjectNode) state.path("receipt").path("castIndexCall");
        switch (field) {
            case "videoIncluded", "audioTrackIncluded", "completeVideoSubmitted" -> call.put(field, false);
            case "derivedMediaIncluded", "completeVideoRead", "providerWindowVerified" -> call.put(field, true);
            case "localFramesExtracted" -> call.put(field, 1);
            default -> call.put(field, "wrong");
        }
        ((ObjectNode) state.path("receipt").path("castIndex")).set("sourceCall", call.deepCopy());
        assertThatThrownBy(() -> validate(payload, request, state)).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"model", "requestedEffort", "effectiveEffort", "transport", "networkRoute", "providerOrigin",
            "endpoint", "sourceMode", "gatewayConfigurationObserved", "providerExecutionVerified"})
    void refusesGatewayRoleDrift(String field) {
        ObjectNode payload = payload(), request = request(payload), state = state(request, false, false);
        ObjectNode call = (ObjectNode) state.path("receipt").path("castIndexCall");
        ObjectNode gateway = (ObjectNode) call.path("responseDiagnostics").path("gatewayConfiguration");
        gateway.remove(field);
        ((ObjectNode) state.path("receipt").path("castIndex")).set("sourceCall", call.deepCopy());
        assertThatThrownBy(() -> validate(payload, request, state)).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"unknown-observation", "outside-window", "speech-only", "callId", "requestSHA256",
            "responseSHA256", "resultSHA256", "videoSHA256", "episode", "classification", "factPass", "fake-frame"})
    void refusesUnboundRiskObservations(String issue) {
        ObjectNode payload = payload(), request = request(payload), state = state(request, true, true);
        ObjectNode validation = (ObjectNode) state.path("receipt").path("programValidations").get(0);
        ObjectNode observation = (ObjectNode) validation.path("sourceRiskChecks").path("checks").get(0)
                .path("mediaReferences").path("videoObservations").get(0);
        switch (issue) {
            case "unknown-observation" -> observation.put("observation", "改写过的观察");
            case "outside-window" -> observation.put("end", 99);
            case "speech-only" -> observation.put("channel", "speech").put("text", "合成语音");
            case "episode" -> observation.put(issue, 99);
            case "factPass" -> observation.put(issue, true);
            case "fake-frame" -> observation.putArray("frameIds").add("fake");
            default -> observation.put(issue, "different");
        }
        if (!issue.equals("unknown-observation")) {
            ObjectNode call = (ObjectNode) validation.path("sourceSupplementCall");
            call.putArray("sourceVideoObservations").add(observation.deepCopy());
            ((ObjectNode) state.path("receipt").path("sourceSupplementAttempts").path("1").get(0)).set("call", call.deepCopy());
        }
        ((ObjectNode) state.path("receipt").path("sourceRiskChecks")).set("1", validation.path("sourceRiskChecks").deepCopy());
        refresh(state);
        assertThatThrownBy(() -> validate(payload, request, state)).isInstanceOf(BusinessException.class);
    }

    @Test
    void explicitUpgradeChangesOnlyReaderProfileAndPreservesTrueElapsedFailureHistory() {
        OutlineJob job = OutlineCodexRetryAccountingTests.withMissingPredecessor();
        ObjectNode proof = OutlineCodexRetryAccountingTests.proof(job.payload().path("codexExecution").path("request"), 45, OutlineCodexRetryAccountingTests.START);
        OutlineCodexRetryAccountingTests.roles(proof, job.payload().path("codexExecution").path("request"));
        ObjectNode previous = OutlineCodexRetryAccountingTests.predecessorProof(job);
        ObjectNode upgraded = OutlineCodexRuntimeUpgrade.payload(job, proof, previous, "b".repeat(64),
                Instant.parse("2026-10-10T06:00:00Z"));
        assertThat(upgraded.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isEqualTo(1555.897844);
        assertThat(upgraded.path("codexFirstStartedAt")).isEqualTo(job.payload().path("codexFirstStartedAt"));
        assertThat(upgraded.path("codexModel").asText()).isEqualTo("gpt-6.1-sol");
        assertThat(upgraded.path("codexEffort").asText()).isEqualTo("max");
        assertThat(upgraded.path("codexNativeVideoProfile").path("id").asText()).isEqualTo(OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE);
        assertThat(upgraded.path(OutlineCodexRetryAccounting.HISTORY).get(0).path("elapsedSeconds").asDouble()).isEqualTo(120.998);
        assertThat(upgraded.path(OutlineCodexRuntimeUpgrade.HISTORY).get(0).path("priorResult")).isEqualTo(job.result());
    }
}
