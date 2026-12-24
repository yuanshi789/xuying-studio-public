package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class OutlineDeploymentPredecessorTests {
    private static final ObjectMapper JSON = new ObjectMapper();

    private ObjectNode first() {
        ObjectNode request = JSON.createObjectNode().put("jobId", "same-uploaded-drama").put("revision", 0)
                .put("expectedRuntimeFingerprint", "a".repeat(64)).put("workerToken", "private-lease");
        ObjectNode input = request.putObject("input");
        input.putObject("template").put("sha256", "b".repeat(64));
        input.putArray("videos").addObject().put("episode", 1).put("sha256", "c".repeat(64));
        return request.put("inputFingerprint", OutlineCodexHashes.json(input));
    }

    private ObjectNode next(ObjectNode previous, int revision) {
        ObjectNode request = previous.deepCopy();
        ObjectNode input = (ObjectNode) request.path("input");
        input.put("resumeFromRunId", OutlineCodexHashes.runId(previous))
                .put("previousInputFingerprint", previous.path("inputFingerprint").asText());
        return request.put("revision", revision).put("inputFingerprint", OutlineCodexHashes.json(input));
    }

    @Test void reconstructsExactInputAndIdAcrossThreeRevisionsWithoutChangingCurrentRequest() {
        ObjectNode second = next(first(), 1), third = next(second, 2), current = next(third, 3);
        ObjectNode original = current.deepCopy();
        ObjectNode rebuilt = OutlineCodexRuntimeUpgrade.deploymentPredecessor(current);
        assertThat(rebuilt.path("input")).isEqualTo(third.path("input"));
        assertThat(OutlineCodexHashes.runId(rebuilt)).isEqualTo(OutlineCodexHashes.runId(third));
        assertThat(rebuilt.path("expectedRuntimeFingerprint")).isEqualTo(third.path("expectedRuntimeFingerprint"));
        assertThat(rebuilt.has("workerToken")).isFalse();
        assertThat(current).isEqualTo(original);
    }

    @Test void zeroCallRevisionsMayResumeTheirExactlyBoundEarlierSource() {
        ObjectNode source = next(next(first(), 1), 2), current = next(source, 4);
        assertThat(OutlineCodexHashes.runId(OutlineCodexRuntimeUpgrade.deploymentPredecessor(current)))
                .isEqualTo(OutlineCodexHashes.runId(source));
    }

    @ParameterizedTest @ValueSource(strings = {"run", "fingerprint", "media", "missing", "overflow"})
    void rejectsInventedAncestryAndChangedOriginalMedia(String mutation) {
        ObjectNode current = next(next(first(), 1), 2), input = (ObjectNode) current.path("input");
        switch (mutation) {
            case "run" -> input.put("resumeFromRunId", "d".repeat(32));
            case "fingerprint" -> input.put("previousInputFingerprint", "e".repeat(64));
            case "media" -> ((ObjectNode) input.path("videos").get(0)).put("sha256", "f".repeat(64));
            case "missing" -> input.remove("previousInputFingerprint");
            case "overflow" -> current.put("revision", 105);
        }
        current.put("inputFingerprint", OutlineCodexHashes.json(input));
        assertThatThrownBy(() -> OutlineCodexRuntimeUpgrade.deploymentPredecessor(current))
                .isInstanceOf(BusinessException.class);
    }
}
