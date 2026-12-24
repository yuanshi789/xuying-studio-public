package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** Model routing checks only; these tests never call a provider or create a job. */
class OutlineGeminiReplacementProfileTests {
    private final ObjectMapper json = new ObjectMapper();
    private static final String PROFILE = OutlineCodexNativeVideoProfile.REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE;
    private static final String MODEL = OutlineCodexNativeVideoProfile.GEMINI_FLASH_SOURCE_MODEL;

    private ObjectNode payload(String profile, String model, String effort) {
        ObjectNode payload = json.createObjectNode().put("executionEngine", "codex-v1")
            .put("codexModel", model).put("codexEffort", effort);
        OutlineCodexNativeVideoProfile.freeze(payload, "replacement", profile, "f".repeat(64));
        return payload;
    }

    private ObjectNode request(ObjectNode payload) {
        ObjectNode request = json.createObjectNode().put("kind", "replacement")
            .put("model", payload.path("codexModel").asText()).put("effort", payload.path("codexEffort").asText());
        OutlineCodexNativeVideoProfile.copyToRequest(payload, "replacement", request);
        return request;
    }

    @Test void gemini38SnapshotAndRequestKeepAnIndependentTextRole() {
        ObjectNode payload = payload(PROFILE, MODEL, "provider_default");
        ObjectNode request = request(payload);
        assertThat(OutlineCodexNativeVideoProfile.requestRoute(request)).isEqualTo("native-replacement-v1");
        assertThat(OutlineCodexNativeVideoProfile.isRunnableNative(payload)).isTrue();
        assertThat(OutlineCodexNativeVideoProfile.isGeminiWriter(request)).isTrue();
        assertThat(OutlineCodexNativeVideoProfile.isGeminiWriterProfile(PROFILE)).isFalse();
        assertThat(OutlineCodexNativeVideoProfile.isGeminiReplacementProfile(PROFILE)).isTrue();
        assertThat(OutlineCodexNativeVideoProfile.geminiWriterModel(PROFILE)).isEqualTo(MODEL);
        assertThat(request.path("actualEngine").asText()).isEqualTo("gemini-native");
        assertThat(request.has("desktopAgentWorkflow")).isFalse();
        assertThat(request.path("replacementNativeCanonicalHybrid").asBoolean()).isTrue();
        assertThat(request.path("originalNativeVideoEvidence").asBoolean()).isFalse();
        assertThat(request.path("originalNativeAllGemini").asBoolean()).isFalse();
        assertThat(request.has("nativeVideoMediaProfile")).isFalse();
        assertThat(request.has("nativeSourceModel")).isFalse();
        OutlineCodexNativeVideoProfile.verifyPersistedRequest(payload, "replacement", request);
    }

    @Test void replacementRejectsOriginalKindVideoRolesAndWrongModelOrEffort() {
        ObjectNode payload = payload(PROFILE, MODEL, "provider_default");
        ObjectNode request = request(payload);
        request.put("kind", "original");
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.requestRoute(request)).isInstanceOf(BusinessException.class);
        request.put("kind", "replacement").put("nativeSourceModel", MODEL);
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.requestRoute(request)).isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> payload(PROFILE, "gemini-4-argon-high", "provider_default"))
            .isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> payload(PROFILE, MODEL, "max")).isInstanceOf(BusinessException.class);
    }

    @Test void historicalGptReplacementRetainsItsFrozenOptionsAndModel() {
        ObjectNode canonical = payload(OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE, "gpt-6.1-sol", "ultra");
        ObjectNode oldRequest = request(canonical);
        assertThat(oldRequest.has("originalNativeVideoEvidence")).isFalse();
        assertThat(oldRequest.has("originalNativeAllGemini")).isFalse();
        assertThat(OutlineCodexNativeVideoProfile.requestRoute(oldRequest)).isEqualTo("native-replacement-v1");
    }

    @Test void applicationDefaultsFreezeGemini38AndPreserveIndependentExtractionSelection() {
        OutlineWorkflowApplication app = new OutlineWorkflowApplication(null, null, null, null, null, null, null, json, null);
        ReflectionTestUtils.setField(app, "codexEnabled", true);
        ReflectionTestUtils.setField(app, "replacementNativeRuntimeFingerprint", "f".repeat(64));
        ObjectNode frozen = json.createObjectNode();
        ReflectionTestUtils.invokeMethod(app, "configureCodex", frozen, "replacement", 2);
        assertThat(frozen.path("codexModel").asText()).isEqualTo(MODEL);
        assertThat(frozen.path("codexEffort").asText()).isEqualTo("provider_default");
        assertThat(ReflectionTestUtils.getField(app, "replacementNativeProfile")).isEqualTo(PROFILE);
        assertThat(ReflectionTestUtils.getField(app, "codexModel")).isEqualTo("gpt-6.1-sol");
    }

    @Test void replacementRejectsDesktopMarkerAndOriginalVideoFlags() {
        for (String flag : new String[] {"desktopAgentWorkflow", "nativeVideoMediaProfile", "originalNativeOnePass"}) {
            ObjectNode request = request(payload(PROFILE, MODEL, "provider_default"));
            request.put(flag, "invalid");
            assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.requestRoute(request)).isInstanceOf(BusinessException.class);
        }
        for (String flag : new String[] {"originalNativeVideoEvidence", "originalNativeAllGemini"}) {
            ObjectNode request = request(payload(PROFILE, MODEL, "provider_default"));
            request.put(flag, true);
            assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.requestRoute(request)).isInstanceOf(BusinessException.class);
        }
    }

    @Test void applicationRejectsMismatchedGeminiModelAndEffortWithoutFallback() {
        OutlineWorkflowApplication app = new OutlineWorkflowApplication(null, null, null, null, null, null, null, json, null);
        ReflectionTestUtils.setField(app, "codexEnabled", true);
        ReflectionTestUtils.setField(app, "replacementNativeRuntimeFingerprint", "f".repeat(64));
        ReflectionTestUtils.setField(app, "replacementModel", "gpt-6.1-sol");
        assertThatThrownBy(() -> ReflectionTestUtils.invokeMethod(app, "configureCodex", json.createObjectNode(), "replacement", 1))
            .isInstanceOf(BusinessException.class);
        ReflectionTestUtils.setField(app, "replacementModel", MODEL);
        ReflectionTestUtils.setField(app, "replacementEffort", "max");
        assertThatThrownBy(() -> ReflectionTestUtils.invokeMethod(app, "configureCodex", json.createObjectNode(), "replacement", 1))
            .isInstanceOf(BusinessException.class);
    }
}
