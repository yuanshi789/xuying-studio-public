package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** Synthetic boundary checks; never runs a provider or supplies real narrative facts. */
class OutlineGptDeliveryFlowContractTests {
    private final ObjectMapper json = new ObjectMapper();
    private final OutlineNativeEvidenceFlowTests fixtures = new OutlineNativeEvidenceFlowTests();

    private ObjectNode payload() {
        ObjectNode payload = json.createObjectNode().put("executionEngine", "codex-v1")
                .put("title", "合成协议测试").put("tolerancePercent", 10).put("codexRevision", 0)
                .put("codexModel", "gpt-6.1-sol").put("codexEffort", "max").put("codexConfigVersion", "codex-outline-v1");
        OutlineCodexNativeVideoProfile.freeze(payload, "original", OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE,
                "f".repeat(64));
        return payload;
    }

    private ObjectNode request(ObjectNode payload) {
        ObjectNode request = ReflectionTestUtils.invokeMethod(fixtures, "request", payload);
        request.put("inputFingerprint", OutlineCodexHashes.json(request.path("input")));
        return request;
    }

    private ObjectNode state(ObjectNode request, boolean supplement, boolean risk) {
        ObjectNode state = risk ? ReflectionTestUtils.invokeMethod(fixtures, "sampledRiskState", request, "corrected")
                : ReflectionTestUtils.invokeMethod(fixtures, "evidenceState", request, supplement);
        ((ObjectNode) state.path("receipt")).put("mediaMode", OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE)
                .put("nativeWorkflowProfile", OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE);
        refresh(state);
        return state;
    }

    private void refresh(ObjectNode state) {
        ReflectionTestUtils.invokeMethod(fixtures, "refreshValidationHash", (ObjectNode) state.path("receipt"));
    }

    private JsonNode validate(ObjectNode payload, ObjectNode request, ObjectNode state) {
        OutlineJob job = ReflectionTestUtils.invokeMethod(fixtures, "job", payload, "running");
        return OutlineCodexProgramDeliveryGate.validate(new OutlineWorkflowDocuments(), job, request, state, List.of(1));
    }

    @Test
    void newFlowUsesGptMaxForEveryModelRoleAndRealLocalMediaContract() {
        ObjectNode payload = payload(), request = request(payload);
        assertThat(OutlineCodexNativeVideoProfile.isRunnableNative(payload)).isTrue();
        assertThat(OutlineCodexNativeVideoProfile.isEvidenceFlow(request)).isTrue();
        assertThat(OutlineCodexNativeVideoProfile.isLocalMediaFlow(request)).isTrue();
        assertThat(OutlineCodexNativeVideoProfile.isGeminiIdFlow(request)).isFalse();
        for (String field : List.of("model", "nativeSourceModel"))
            assertThat(request.path(field).asText()).isEqualTo("gpt-6.1-sol");
        for (String field : List.of("effort", "nativeSourceEffort"))
            assertThat(request.path(field).asText()).isEqualTo("max");
        assertThat(request.path("nativeVideoMediaProfile").asText()).isEqualTo("gpt-local-frames-asr-v1");
        assertThat(request.path("workflowPlanVersion").asText()).isEqualTo("typed-cast-evidence-v3");
        for (boolean supplement : List.of(false, true)) {
            ObjectNode state = state(request, supplement, false);
            assertThat(validate(payload, request, state)).isEqualTo(state.path("result"));
        }
    }

    @Test
    void acceptsBoundedRiskReferencesToExactOriginalFramesAndKeepsAccuracyClaimFalse() {
        ObjectNode payload = payload(), request = request(payload), state = state(request, true, true);
        assertThat(validate(payload, request, state)).isEqualTo(state.path("result"));
        assertThat(state.path("receipt").path("sourceRiskChecks").path("1").path("factPass").asBoolean(true)).isFalse();
        assertThat(state.path("receipt").path("factualAccuracyVerified").asBoolean(true)).isFalse();
    }

    @ParameterizedTest
    @ValueSource(strings = {OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE,
            OutlineCodexNativeVideoProfile.GEMINI_ID_FLOW_PROFILE})
    void olderProfilesRemainReadableWithTheirOwnRolesButCannotRun(String profile) {
        ObjectNode historical = json.createObjectNode().put("executionEngine", "codex-v1")
                .put("codexModel", "gpt-6.1-sol").put("codexEffort", "max");
        OutlineCodexNativeVideoProfile.freeze(historical, "original", profile, "a".repeat(64));
        JsonNode before = historical.deepCopy();
        assertThat(OutlineCodexNativeVideoProfile.hasValidFrozenSnapshot(historical)).isTrue();
        assertThat(OutlineCodexNativeVideoProfile.isRunnableNative(historical)).isFalse();
        assertThat(historical).isEqualTo(before);
    }

    @ParameterizedTest
    @ValueSource(strings = {"model", "effort", "nativeSourceModel", "nativeSourceEffort", "nativeVideoMediaProfile",
            "workflowPlanVersion", "originalNativeAllGemini"})
    void refusesTamperedRolesPlanOrMediaOptions(String field) {
        ObjectNode request = request(payload());
        switch (field) {
            case "model", "nativeSourceModel" -> request.put(field, "gemini-3.1-pro-low");
            case "effort", "nativeSourceEffort" -> request.put(field, "ultra");
            case "workflowPlanVersion" -> request.put(field, "lean-timed-evidence-v2");
            case "originalNativeAllGemini" -> request.put(field, true);
            default -> request.put(field, "native-video-fps2-high-v1");
        }
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.requestRoute(request)).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"videoIncluded", "derivedMediaIncluded", "finishReason", "transport", "sourceReadMode",
            "mediaProfile", "localFramesExtracted", "inputImages", "model", "effort"})
    void refusesGeminiCallsOrIncompleteLocalMediaEvidence(String field) {
        ObjectNode payload = payload(), request = request(payload), state = state(request, false, false);
        ObjectNode call = (ObjectNode) state.path("receipt").path("castIndexCall");
        switch (field) {
            case "videoIncluded" -> call.put(field, true);
            case "derivedMediaIncluded" -> call.put(field, false);
            case "localFramesExtracted" -> call.put(field, 0);
            case "inputImages" -> call.put(field, 99);
            case "model" -> call.put(field, "gemini-3.1-pro-low");
            case "effort" -> call.put(field, "provider_default");
            default -> call.put(field, "gemini-native-video");
        }
        ((ObjectNode) state.path("receipt").path("castIndex")).set("sourceCall", call.deepCopy());
        assertThatThrownBy(() -> validate(payload, request, state)).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"model", "effectiveEffort", "transport", "networkRoute", "providerOrigin", "endpoint",
            "sourceMode", "gatewayConfigurationObserved", "providerExecutionVerified"})
    void refusesSourceGatewayConfigurationDrift(String field) {
        ObjectNode payload = payload(), request = request(payload), state = state(request, false, false);
        ObjectNode call = (ObjectNode) state.path("receipt").path("castIndexCall");
        ((ObjectNode) call.path("responseDiagnostics").path("gatewayConfiguration")).remove(field);
        ((ObjectNode) state.path("receipt").path("castIndex")).set("sourceCall", call.deepCopy());
        assertThatThrownBy(() -> validate(payload, request, state)).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"sourceVideoObservations", "completeVideoSubmitted", "audioTrackIncluded",
            "originalAudioPreserved", "windowSelection", "providerWindowVerified"})
    void refusesNativeVideoDeclarationsEvenWhenAValidLocalReceiptIsAlsoPresent(String field) {
        ObjectNode payload = payload(), request = request(payload), state = state(request, false, false);
        ObjectNode call = (ObjectNode) state.path("receipt").path("castIndexCall");
        if (field.equals("sourceVideoObservations")) call.putArray(field);
        else if (field.equals("windowSelection")) call.put(field, "prompt_only");
        else call.put(field, false);
        ((ObjectNode) state.path("receipt").path("castIndex")).set("sourceCall", call.deepCopy());
        assertThatThrownBy(() -> validate(payload, request, state)).isInstanceOf(BusinessException.class);
    }

    @Test
    void explicitGeminiUpgradeStoresOldProofAndTimesBeforeSwitchingSourceRole() {
        OutlineJob job = OutlineCodexRetryAccountingTests.geminiFixture();
        JsonNode before = job.payload().deepCopy();
        ObjectNode proof = OutlineCodexRetryAccountingTests.proof(job);
        OutlineCodexRetryAccountingTests.roles(proof, before.path("codexExecution").path("request"));
        ObjectNode upgraded = OutlineCodexRuntimeUpgrade.payload(job, proof, "b".repeat(64), OutlineCodexRetryAccountingTests.NOW);
        assertThat(upgraded.path("codexNativeVideoProfile").path("id").asText())
                .isEqualTo(OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE);
        assertThat(upgraded.path("codexNativeVideoProfile").path("options").path("nativeSourceModel").asText())
                .isEqualTo("gpt-6.1-sol");
        assertThat(upgraded.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isEqualTo(801.272);
        assertThat(upgraded.path(OutlineCodexRuntimeUpgrade.HISTORY).get(0).path("priorExecution").path("request")
                .path("nativeSourceModel").asText()).isEqualTo("gemini-3.1-pro-low");
        assertThat(upgraded.path(OutlineCodexRuntimeUpgrade.HISTORY).get(0).path("quiescentProof")).isEqualTo(proof);
        assertThat(job.payload()).isEqualTo(before);
    }

    @ParameterizedTest
    @ValueSource(strings = {"stale-body", "outside-window", "video-observation-only", "mixed-video-observation"})
    void refusesUnboundRiskReferencesAndNativeObservationSubstitution(String issue) {
        ObjectNode payload = payload(), request = request(payload), state = state(request, true, true);
        ObjectNode validation = (ObjectNode) state.path("receipt").path("programValidations").get(0);
        ObjectNode refs = (ObjectNode) validation.path("sourceRiskChecks").path("checks").get(0).path("mediaReferences");
        if (issue.equals("video-observation-only")) {
            refs.remove("frames"); refs.putArray("videoObservations").addObject().put("observation", "未经核对的观察");
        } else if (issue.equals("mixed-video-observation")) {
            refs.putArray("videoObservations");
        } else {
            ObjectNode frame = (ObjectNode) refs.path("frames").get(0);
            if (issue.equals("stale-body")) frame.put("sourceFrameSHA256", "0".repeat(64));
            else frame.put("timeSeconds", 99);
        }
        ((ObjectNode) state.path("receipt").path("sourceRiskChecks")).set("1", validation.path("sourceRiskChecks").deepCopy());
        refresh(state);
        assertThatThrownBy(() -> validate(payload, request, state)).isInstanceOf(BusinessException.class);
    }
}
