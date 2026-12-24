package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import java.time.LocalDateTime;
import java.util.List;
import java.util.function.Consumer;

import static org.assertj.core.api.Assertions.assertThat;

class OutlineCodexReviewRecoveryTests {
    private final ObjectMapper mapper = new ObjectMapper();
    private final ObjectNode payload = mapper.createObjectNode().put("executionEngine", "codex-v1");
    private final String firstBinding = "a".repeat(64);
    private final String otherBinding = "b".repeat(64);

    private OutlineJob job() {
        return new OutlineJob("job", 11, 7, "original", "needs_review", "", null, null, 3L,
                payload, null, null, null, "lease-token", LocalDateTime.now());
    }

    private ObjectNode snapshot(int revision, String binding, int... approved) {
        ObjectNode input = mapper.createObjectNode();
        input.putArray("expectedEpisodes").add(1).add(2).add(3).add(4).add(5);
        input.putObject("template").put("path", "job/template.xlsx").put("sha256", "c".repeat(64));
        ObjectNode source = mapper.createObjectNode().put("kind", "original");
        source.set("input", input.deepCopy());
        if (revision > 0) input.put("resumeFromRunId", "d".repeat(32))
                .put("previousInputFingerprint", "e".repeat(64));
        ObjectNode request = mapper.createObjectNode().put("jobId", "job").put("kind", "original")
                .put("revision", revision).put("inputFingerprint", OutlineCodexHashes.json(input));
        request.set("input", input);
        String runId = OutlineCodexHashes.runId(request);
        ObjectNode execution = payload.putObject("codexExecution").put("runId", runId);
        execution.set("request", request);
        ObjectNode state = execution.putObject("lastState").put("status", "needs_review").put("quiescent", true)
                .put("jobId", "job").put("revision", revision).put("runId", runId)
                .put("inputFingerprint", request.path("inputFingerprint").asText()).put("runtimeFingerprint", "f".repeat(64));
        ObjectNode proof = state.putObject("receipt").put("engine", "codex-v1").put("passed", false)
                .put("runtimeFingerprint", "f".repeat(64)).putObject("recoveryProgress")
                .put("version", "approved-episodes-v1").put("contentBinding", binding)
                .put("sourceFingerprint", OutlineCodexHashes.json(source));
        var episodes = proof.putArray("approvedEpisodes");
        for (int episode : approved) episodes.add(episode);
        return state;
    }

    private int attempts() { return OutlineCodexReviewRecovery.stalledAttempts(job(), payload); }

    private void retry() {
        int count = attempts();
        assertThat(count).isLessThan(3);
        OutlineCodexReviewRecovery.recordRetry(payload, count);
    }

    @Test
    void newlyApprovedEpisodeResetsStallLimitButKeepsTotalAcrossRevisions() {
        snapshot(0, firstBinding, 1); retry();
        snapshot(1, firstBinding, 1); retry();
        snapshot(2, firstBinding, 1); retry();
        assertThat(payload.path("automaticReviewRetries").asInt()).isEqualTo(3);
        snapshot(3, firstBinding, 1, 2); retry();
        assertThat(payload.path("automaticReviewRetries").asInt()).isEqualTo(1);
        assertThat(payload.path("automaticReviewRetriesTotal").asInt()).isEqualTo(4);
        assertThat(payload.path("automaticReviewProgress").path("creditedEpisodes").toString()).isEqualTo("[1,2]");
        assertThat(payload.has("automaticRecoveries")).isFalse();
    }

    @Test
    void sameStallStopsAfterThreeRetriesEvenWhenCandidatesAndTextChange() {
        snapshot(0, firstBinding, 1); retry();
        snapshot(1, firstBinding, 1); retry();
        snapshot(2, firstBinding, 1); retry();
        ObjectNode state = snapshot(3, firstBinding, 1);
        state.put("progress", "new progress label").put("modelCalls", 99);
        state.putObject("preview").putArray("episodes").addObject().put("episode", 5).put("content", "new draft");
        assertThat(attempts()).isEqualTo(3);
        assertThat(payload.path("automaticReviewRetriesTotal").asInt()).isEqualTo(3);
    }

    @Test
    void revokedThenRestoredApprovalCannotBeCreditedTwice() {
        snapshot(0, firstBinding, 1, 2); retry();
        payload.put("automaticReviewRetries", 3);
        snapshot(1, firstBinding, 1);
        assertThat(attempts()).isEqualTo(3);
        snapshot(2, firstBinding, 1, 2);
        assertThat(attempts()).isEqualTo(3);
        snapshot(3, firstBinding, 1, 3); // A new episode cannot hide a revoked old approval.
        assertThat(attempts()).isEqualTo(3);
        snapshot(4, firstBinding, 1, 2, 3);
        assertThat(attempts()).isZero();
    }

    @Test
    void bindingChangesEstablishBaselineWithoutGrantingRepeatedAllowance() {
        snapshot(0, firstBinding, 1); retry();
        payload.put("automaticReviewRetries", 3);
        snapshot(1, otherBinding, 1, 2);
        assertThat(attempts()).isEqualTo(3);
        snapshot(2, firstBinding, 1, 2);
        assertThat(attempts()).isEqualTo(3);
        snapshot(3, firstBinding, 1, 2, 3);
        assertThat(attempts()).isZero();
        payload.put("automaticReviewRetries", 3);
        snapshot(4, otherBinding, 1, 2, 3);
        assertThat(attempts()).isEqualTo(3);
    }

    @Test
    void oldJobsWithoutProgressMetadataCannotResetAnExhaustedAllowance() {
        payload.put("automaticReviewRetries", 3);
        snapshot(0, firstBinding, 1, 2);
        assertThat(attempts()).isEqualTo(3);
        assertThat(payload.path("automaticReviewRetriesTotal").asInt()).isEqualTo(3);
        ((ObjectNode) payload.path("codexExecution").path("lastState").path("receipt")).remove("recoveryProgress");
        assertThat(attempts()).isEqualTo(3);
    }

    @Test
    void unboundMalformedOrUnquiescentProofNeverReplenishesRetries() {
        snapshot(0, firstBinding, 1); retry();
        payload.put("automaticReviewRetries", 3);
        List<Consumer<ObjectNode>> corruptions = List.of(
                state -> state.put("runId", "0".repeat(32)),
                state -> state.put("jobId", "other-job"),
                state -> state.put("revision", 9),
                state -> state.put("inputFingerprint", "0".repeat(64)),
                state -> state.put("quiescent", false),
                state -> state.put("status", "stopped"),
                state -> state.put("runtimeFingerprint", "0".repeat(64)),
                state -> ((ObjectNode) state.path("receipt")).put("passed", true),
                state -> proof(state).put("sourceFingerprint", "0".repeat(64)),
                state -> proof(state).put("contentBinding", "invalid"),
                state -> proof(state).putArray("approvedEpisodes").add(1).add(1).add(2),
                state -> proof(state).putArray("approvedEpisodes").add(1).add(99),
                state -> proof(state).putArray("approvedEpisodes").add(1).add(true));
        for (Consumer<ObjectNode> corrupt : corruptions) {
            ObjectNode state = snapshot(1, firstBinding, 1, 2);
            corrupt.accept(state);
            assertThat(attempts()).isEqualTo(3);
            assertThat(payload.path("automaticReviewProgress").path("creditedEpisodes").toString()).isEqualTo("[1]");
        }
    }

    @Test
    void changedSourceCannotBorrowPreviousJobsApprovedProgress() {
        snapshot(0, firstBinding, 1); retry();
        payload.put("automaticReviewRetries", 3);
        ObjectNode state = snapshot(1, firstBinding, 1, 2);
        ObjectNode request = (ObjectNode) payload.path("codexExecution").path("request");
        ObjectNode input = (ObjectNode) request.path("input");
        ((ObjectNode) input.path("template")).put("sha256", "9".repeat(64));
        request.put("inputFingerprint", OutlineCodexHashes.json(input));
        state.put("inputFingerprint", request.path("inputFingerprint").asText());
        String runId = OutlineCodexHashes.runId(request);
        state.put("runId", runId);
        ((ObjectNode) payload.path("codexExecution")).put("runId", runId);
        ObjectNode normalized = input.deepCopy();
        normalized.remove(List.of("resumeFromRunId", "previousInputFingerprint"));
        ObjectNode source = mapper.createObjectNode().put("kind", "original");
        source.set("input", normalized);
        proof(state).put("sourceFingerprint", OutlineCodexHashes.json(source));
        assertThat(attempts()).isEqualTo(3);
    }

    private ObjectNode proof(JsonNode state) { return (ObjectNode) state.path("receipt").path("recoveryProgress"); }
}
