package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.data.Offset.offset;

/** Historical revisions kept their resume fields in input; only saved authenticated lineage can reconstruct them. */
class OutlineRetryLineageAccountingTests {
    private static final String OLD_RUNTIME = "b".repeat(64);
    private static final String NEXT_RUNTIME = "9".repeat(64);
    private static final String PREVIOUS_START = "2026-10-09T12:02:00Z";
    private static final String CURRENT_START = "2026-10-09T12:05:00Z";

    private record Fixture(OutlineJob job, ObjectNode previousRequest, ObjectNode current, ObjectNode previous) { }

    private Fixture fixture() {
        OutlineJob job = OutlineCodexRetryAccountingTests.withMissingPredecessor();
        ObjectNode payload = (ObjectNode) job.payload();
        ObjectNode request = currentRequest(job);
        ObjectNode base = request.path("input").deepCopy();
        ObjectNode template = (ObjectNode) base.path("template");
        template.put("path", "job/template.xlsx").put("bytes", 4096).put("kind", "canonical-xlsx");
        ObjectNode canonical = template.putObject("workbookCanonical").put("schema", "outline-workbook-canonical-v1")
                .put("sourceSha256", template.path("sha256").asText());
        canonical.putArray("sheets").addObject().put("name", "原片模板").putArray("rows").addArray().add("剧情").add("人物");
        for (JsonNode row : base.path("videos")) {
            ObjectNode video = (ObjectNode) row;
            int episode = video.path("episode").asInt();
            video.put("path", "job/" + episode + ".mp4").put("name", "第" + episode + "集.mp4").put("bytes", 100_000 + episode);
        }
        ObjectNode older = request.deepCopy().put("revision", 3).put("expectedRuntimeFingerprint", OLD_RUNTIME);
        bindInput(older, base.deepCopy());
        ObjectNode old = request.deepCopy().put("revision", 4).put("expectedRuntimeFingerprint", OLD_RUNTIME);
        bindInput(old, base.deepCopy().put("resumeFromRunId", OutlineCodexHashes.runId(older))
                .put("previousInputFingerprint", older.path("inputFingerprint").asText()));
        old.remove(List.of("workerToken", "previousWorkerToken"));
        ObjectNode historicalProof = oldProof(old);
        ObjectNode anchor = payload.putArray(OutlineCodexRuntimeUpgrade.HISTORY).addObject()
                .put("version", "explicit-evidence-runtime-upgrade-v1").put("upgradedAt", "2026-10-09T11:06:00Z")
                .put("fromRuntimeFingerprint", OLD_RUNTIME).put("toRuntimeFingerprint", OutlineCodexRetryAccountingTests.RUNTIME)
                .put("priorRunId", OutlineCodexHashes.runId(old)).put("priorRevision", 4).put("nextRevision", 5)
                .put("priorInputFingerprint", old.path("inputFingerprint").asText()).put("priorStatus", "failed")
                .put("priorElapsedSeconds", 300.5).put("elapsedBeforeNextRunSeconds", 1389.899844)
                .put("oldApprovalsReused", false);
        ObjectNode execution = anchor.putObject("priorExecution").put("runId", OutlineCodexHashes.runId(old));
        execution.set("request", old);
        execution.set("lastState", historicalProof.deepCopy());
        anchor.set("quiescentProof", historicalProof);
        ObjectNode previousRequest = request.deepCopy().put("revision", 5);
        bindInput(previousRequest, base.deepCopy().put("resumeFromRunId", anchor.path("priorRunId").asText())
                .put("previousInputFingerprint", anchor.path("priorInputFingerprint").asText()));
        bindInput(request, base.deepCopy().put("resumeFromRunId", OutlineCodexHashes.runId(previousRequest))
                .put("previousInputFingerprint", previousRequest.path("inputFingerprint").asText()));
        payload.put("codexResumeFromRunId", OutlineCodexHashes.runId(previousRequest))
                .put("codexPreviousInputFingerprint", previousRequest.path("inputFingerprint").asText())
                .put("createdAt", "2026-10-09T10:00:00Z");
        ((ObjectNode) payload.path("codexExecution")).put("runId", OutlineCodexHashes.runId(request));
        ObjectNode current = timedProof(request, 45, CURRENT_START);
        ObjectNode previous = timedProof(previousRequest, 120.998, PREVIOUS_START);
        ((ObjectNode) payload.path("codexExecution")).set("lastState", current.deepCopy());
        return new Fixture(job, previousRequest, current, previous);
    }

    private static ObjectNode currentRequest(OutlineJob job) {
        return (ObjectNode) job.payload().path("codexExecution").path("request");
    }

    private static ObjectNode anchor(Fixture value) {
        return (ObjectNode) value.job().payload().path(OutlineCodexRuntimeUpgrade.HISTORY).get(0);
    }

    private static ObjectNode oldRequest(Fixture value) {
        return (ObjectNode) anchor(value).path("priorExecution").path("request");
    }

    private static void bindInput(ObjectNode request, ObjectNode input) {
        request.set("input", input);
        request.put("inputFingerprint", OutlineCodexHashes.json(input));
    }

    private static ObjectNode timedProof(JsonNode request, double elapsed, String started) {
        ObjectNode proof = OutlineCodexRetryAccountingTests.proof(request, elapsed, started);
        OutlineCodexRetryAccountingTests.roles(proof, request);
        return proof;
    }

    private static ObjectNode oldProof(JsonNode request) {
        return timedProof(request, 300.5, "2026-10-09T11:00:00Z")
                .put("createdAt", "2026-10-09T10:59:00Z").put("updatedAt", "2026-10-09T11:05:00.500Z")
                .put("sourceManifestSHA256", "8".repeat(64));
    }

    /** Keep all hashes, proofs and subsequent pointers consistent, leaving only the intended source/config drift. */
    private static void rebindAfterHistoricalRequestChange(Fixture value) {
        ObjectNode old = oldRequest(value);
        old.put("inputFingerprint", OutlineCodexHashes.json(old.path("input")));
        ObjectNode anchor = anchor(value);
        anchor.put("priorRunId", OutlineCodexHashes.runId(old)).put("priorInputFingerprint", old.path("inputFingerprint").asText());
        ObjectNode execution = (ObjectNode) anchor.path("priorExecution");
        execution.put("runId", OutlineCodexHashes.runId(old)).set("lastState", oldProof(old));
        anchor.set("quiescentProof", oldProof(old));
        ObjectNode current = currentRequest(value.job());
        ObjectNode base = current.path("input").deepCopy();
        base.remove(List.of("resumeFromRunId", "previousInputFingerprint"));
        bindInput(value.previousRequest(), base.deepCopy().put("resumeFromRunId", anchor.path("priorRunId").asText())
                .put("previousInputFingerprint", anchor.path("priorInputFingerprint").asText()));
        bindInput(current, base.deepCopy().put("resumeFromRunId", OutlineCodexHashes.runId(value.previousRequest()))
                .put("previousInputFingerprint", value.previousRequest().path("inputFingerprint").asText()));
        ObjectNode payload = (ObjectNode) value.job().payload();
        payload.put("codexResumeFromRunId", OutlineCodexHashes.runId(value.previousRequest()))
                .put("codexPreviousInputFingerprint", value.previousRequest().path("inputFingerprint").asText());
        ((ObjectNode) payload.path("codexExecution")).put("runId", OutlineCodexHashes.runId(current));
        value.current().removeAll();
        value.current().setAll(timedProof(current, 45, CURRENT_START));
        value.previous().removeAll();
        value.previous().setAll(timedProof(value.previousRequest(), 120.998, PREVIOUS_START));
    }

    private static void rebindCurrentIdentity(Fixture value) {
        ObjectNode current = currentRequest(value.job());
        current.put("inputFingerprint", OutlineCodexHashes.json(current.path("input")));
        ((ObjectNode) value.job().payload().path("codexExecution")).put("runId", OutlineCodexHashes.runId(current));
    }

    @Test
    void reconstructsTheExactPredecessorIncludingItsOwnSavedResumeFields() {
        Fixture value = fixture();
        JsonNode original = value.job().payload().deepCopy();
        JsonNode reconstructed = OutlineCodexRetryAccounting.missingPredecessorRequest(value.job());
        assertThat(reconstructed).isEqualTo(value.previousRequest());
        assertThat(reconstructed.path("revision").asInt()).isEqualTo(5);
        assertThat(reconstructed.path("input").path("resumeFromRunId")).isEqualTo(anchor(value).path("priorRunId"));
        assertThat(reconstructed.path("input").path("previousInputFingerprint")).isEqualTo(anchor(value).path("priorInputFingerprint"));
        assertThat(OutlineCodexHashes.json(reconstructed.path("input"))).isEqualTo(original.path("codexPreviousInputFingerprint").asText());
        ObjectNode stripped = reconstructed.path("input").deepCopy();
        stripped.remove(List.of("resumeFromRunId", "previousInputFingerprint"));
        assertThat(OutlineCodexHashes.json(stripped)).isNotEqualTo(reconstructed.path("inputFingerprint").asText());
        assertThat(value.job().payload()).isEqualTo(original);
    }

    @Test
    void accountsExactlyTheLost120Point998SecondsAndCurrent45Seconds() {
        Fixture value = fixture();
        JsonNode original = value.job().payload().deepCopy();
        ObjectNode result = OutlineCodexRetryAccounting.payload(value.job(), value.current(), value.previous(), OutlineCodexRetryAccountingTests.NOW);
        assertThat(result.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isCloseTo(1555.897844, offset(0.0000001));
        assertThat(result.path("codexFirstStartedAt")).isEqualTo(original.path("codexFirstStartedAt"));
        JsonNode history = result.path(OutlineCodexRetryAccounting.HISTORY);
        assertThat(history).hasSize(2);
        assertThat(history.get(0).path("runId")).isEqualTo(value.previous().path("runId"));
        assertThat(history.get(0).path("elapsedSeconds").asDouble()).isEqualTo(120.998);
        assertThat(history.get(0).path("recoveredPredecessor").asBoolean()).isTrue();
        assertThat(history.get(0).path("request").path("input")).isEqualTo(value.previousRequest().path("input"));
        assertThat(history.get(1).path("elapsedSeconds").asDouble()).isEqualTo(45);
        assertThat(result.path("codexExecution")).isEqualTo(original.path("codexExecution"));
        assertThat(result.path(OutlineCodexRuntimeUpgrade.HISTORY)).isEqualTo(original.path(OutlineCodexRuntimeUpgrade.HISTORY));
        assertThat(value.job().payload()).isEqualTo(original);
    }

    @Test
    void profileUpgradeCreditsTheReconstructedPredecessorBeforeCountingTheCurrentRunOnce() {
        Fixture value = fixture();
        JsonNode original = value.job().payload().deepCopy();
        ObjectNode result = OutlineCodexRuntimeUpgrade.payload(value.job(), value.current(), value.previous(),
                NEXT_RUNTIME, OutlineCodexRetryAccountingTests.NOW);
        assertThat(result.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isCloseTo(1555.897844, offset(0.0000001));
        assertThat(result.path("codexRevision").asInt()).isEqualTo(7);
        assertThat(result.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD).path("id").asText())
                .isEqualTo(OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE);
        assertThat(result.path(OutlineCodexRetryAccounting.HISTORY)).hasSize(1);
        assertThat(result.path(OutlineCodexRetryAccounting.HISTORY).get(0).path("elapsedSeconds").asDouble()).isEqualTo(120.998);
        assertThat(result.path(OutlineCodexRuntimeUpgrade.HISTORY)).hasSize(2);
        assertThat(result.path(OutlineCodexRuntimeUpgrade.HISTORY).get(1).path("priorElapsedSeconds").asDouble()).isEqualTo(45);
        assertThat(result.path(OutlineCodexRuntimeUpgrade.HISTORY).get(1).path("priorExecution").path("request").path("input"))
                .isEqualTo(original.path("codexExecution").path("request").path("input"));
        assertThat(value.job().payload()).isEqualTo(original);
    }

    @ParameterizedTest
    @ValueSource(strings = {"payload-run", "payload-fingerprint", "current-input-run", "current-input-fingerprint",
            "missing-input-run", "missing-input-fingerprint", "numeric-input-run", "current-sha", "current-run"})
    void rejectsBrokenCurrentAndPayloadPointersWithoutGuessingTheOldInput(String field) {
        Fixture value = fixture();
        ObjectNode payload = (ObjectNode) value.job().payload();
        ObjectNode current = currentRequest(value.job());
        ObjectNode input = (ObjectNode) current.path("input");
        switch (field) {
            case "payload-run" -> payload.put("codexResumeFromRunId", "0".repeat(32));
            case "payload-fingerprint" -> payload.put("codexPreviousInputFingerprint", "0".repeat(64));
            case "current-input-run" -> input.put("resumeFromRunId", "0".repeat(32));
            case "current-input-fingerprint" -> input.put("previousInputFingerprint", "0".repeat(64));
            case "missing-input-run" -> input.remove("resumeFromRunId");
            case "missing-input-fingerprint" -> input.remove("previousInputFingerprint");
            case "numeric-input-run" -> input.put("resumeFromRunId", 123);
            case "current-sha" -> current.put("inputFingerprint", "0".repeat(64));
            case "current-run" -> ((ObjectNode) payload.path("codexExecution")).put("runId", "0".repeat(32));
            default -> throw new IllegalArgumentException(field);
        }
        if (field.startsWith("current-input") || field.startsWith("missing-input") || field.equals("numeric-input-run"))
            rebindCurrentIdentity(value);
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.missingPredecessorRequest(value.job())).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"missing-history", "invalid-history", "missing-request", "old-request-sha", "old-run",
            "execution-run", "prior-revision", "prior-revision-string", "next-revision", "next-revision-string",
            "prior-fingerprint", "from-runtime", "to-runtime", "old-runtime", "ambiguous"})
    void rejectsMissingAmbiguousOrUnboundSavedUpgradeAnchors(String field) {
        Fixture value = fixture();
        ObjectNode payload = (ObjectNode) value.job().payload();
        ObjectNode anchor = anchor(value);
        switch (field) {
            case "missing-history" -> payload.remove(OutlineCodexRuntimeUpgrade.HISTORY);
            case "invalid-history" -> payload.put(OutlineCodexRuntimeUpgrade.HISTORY, "invalid");
            case "missing-request" -> ((ObjectNode) anchor.path("priorExecution")).remove("request");
            case "old-request-sha" -> oldRequest(value).put("inputFingerprint", "0".repeat(64));
            case "old-run" -> anchor.put("priorRunId", "0".repeat(32));
            case "execution-run" -> ((ObjectNode) anchor.path("priorExecution")).put("runId", "0".repeat(32));
            case "prior-revision" -> anchor.put("priorRevision", 3);
            case "prior-revision-string" -> anchor.put("priorRevision", "4");
            case "next-revision" -> anchor.put("nextRevision", 6);
            case "next-revision-string" -> anchor.put("nextRevision", "5");
            case "prior-fingerprint" -> anchor.put("priorInputFingerprint", "0".repeat(64));
            case "from-runtime" -> anchor.put("fromRuntimeFingerprint", "0".repeat(64));
            case "to-runtime" -> anchor.put("toRuntimeFingerprint", "0".repeat(64));
            case "old-runtime" -> oldRequest(value).put("expectedRuntimeFingerprint", "0".repeat(64));
            case "ambiguous" -> ((ArrayNode) payload.path(OutlineCodexRuntimeUpgrade.HISTORY)).add(anchor.deepCopy());
            default -> throw new IllegalArgumentException(field);
        }
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.missingPredecessorRequest(value.job())).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"video-sha", "video-path", "video-bytes", "video-episode", "template-sha", "template-path",
            "template-bytes", "canonical", "expected-episodes", "title", "tolerance", "model", "effort", "protocol",
            "source-model", "source-effort", "budget", "max-calls", "gateway-route", "plan"})
    void rejectsHistoricalSourceOrConfigurationDriftEvenWhenEveryIdentityHashIsRebound(String field) {
        Fixture value = fixture();
        ObjectNode old = oldRequest(value);
        ObjectNode input = (ObjectNode) old.path("input");
        ObjectNode template = (ObjectNode) input.path("template");
        ObjectNode video = (ObjectNode) input.path("videos").get(0);
        switch (field) {
            case "video-sha" -> video.put("sha256", "0".repeat(64));
            case "video-path" -> video.put("path", "other/video.mp4");
            case "video-bytes" -> video.put("bytes", 200_000);
            case "video-episode" -> video.put("episode", 99);
            case "template-sha" -> template.put("sha256", "0".repeat(64));
            case "template-path" -> template.put("path", "other/template.xlsx");
            case "template-bytes" -> template.put("bytes", 8192);
            case "canonical" -> ((ObjectNode) template.path("workbookCanonical")).put("sourceSha256", "0".repeat(64));
            case "expected-episodes" -> input.putArray("expectedEpisodes").add(99);
            case "title" -> old.put("title", "另一部剧");
            case "tolerance" -> old.put("tolerancePercent", 9);
            case "model" -> old.put("model", "gpt-6-astra");
            case "effort" -> old.put("effort", "high");
            case "protocol" -> old.put("configVersion", "different-protocol");
            case "source-model" -> old.put("nativeSourceModel", "gemini-3.1-pro-low");
            case "source-effort" -> old.put("nativeSourceEffort", "provider_default");
            case "budget" -> old.put("budgetSeconds", 3601);
            case "max-calls" -> old.put("maxModelCalls", 121);
            case "gateway-route" -> old.put("nativeGatewayTransportRoute", "http_proxy");
            case "plan" -> old.put("workflowPlanVersion", "lean-timed-evidence-v2");
            default -> throw new IllegalArgumentException(field);
        }
        rebindAfterHistoricalRequestChange(value);
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.missingPredecessorRequest(value.job())).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"jobId", "runId", "revision", "inputFingerprint", "runtimeFingerprint", "runtimeVersion", "kind",
            "nonterminal", "not-quiescent", "live-process", "missing-process-count", "negative-elapsed", "startedAt", "public-total"})
    void rejectsAnUnboundOrLiveHistoricalExecutionProof(String field) {
        Fixture value = fixture();
        ObjectNode proof = (ObjectNode) anchor(value).path("quiescentProof");
        OutlineCodexRetryAccountingTests.invalidateProof(proof, field);
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.missingPredecessorRequest(value.job())).isInstanceOf(BusinessException.class);
    }

    @Test
    void historicalProofCannotBeOmittedOrReplacedByAnUnboundPersistedLastState() {
        Fixture value = fixture();
        anchor(value).remove("quiescentProof");
        ((ObjectNode) anchor(value).path("priorExecution").path("lastState")).put("runId", "0".repeat(32));
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.missingPredecessorRequest(value.job())).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"live-process", "negative-elapsed", "runtimeFingerprint", "inputFingerprint", "sourceManifestSHA256"})
    void reconstructedIdentityStillNeedsFreshTerminalProofForThePreviousRun(String field) {
        Fixture value = fixture();
        OutlineCodexRetryAccountingTests.invalidateProof(value.previous(), field);
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.payload(value.job(), value.current(), value.previous(),
                OutlineCodexRetryAccountingTests.NOW)).isInstanceOf(BusinessException.class);
    }

    @Test
    void anAlreadyAccountedPredecessorIsNotAddedAgainAndDoesNotRequireReconstruction() {
        Fixture value = fixture();
        ObjectNode payload = (ObjectNode) value.job().payload();
        payload.putArray(OutlineCodexRetryAccounting.HISTORY).addObject()
                .put("runId", value.previous().path("runId").asText()).put("elapsedSeconds", 120.998);
        payload.put("codexRuntimeElapsedBeforeSeconds", 1510.897844);
        assertThat(OutlineCodexRetryAccounting.missingPredecessorRequest(value.job())).isNull();
        ObjectNode result = OutlineCodexRetryAccounting.payload(value.job(), value.current(), null, OutlineCodexRetryAccountingTests.NOW);
        assertThat(result.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isCloseTo(1555.897844, offset(0.0000001));
        assertThat(result.path(OutlineCodexRetryAccounting.HISTORY)).hasSize(2);
    }
}
