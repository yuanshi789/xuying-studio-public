package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.util.List;
import java.util.Set;
import java.util.TreeSet;

/** Quality retries credit each durably approved episode at most once per job. */
final class OutlineCodexReviewRecovery {
    private static final String VERSION = "approved-episodes-v1";

    private OutlineCodexReviewRecovery() { }

    static int stalledAttempts(OutlineJob job, ObjectNode payload) {
        int attempts = Math.max(0, payload.path("automaticReviewRetries").asInt(0));
        payload.put("automaticReviewRetriesTotal", Math.max(attempts,
                payload.path("automaticReviewRetriesTotal").asLong(0)));
        JsonNode proof = validProof(job, payload);
        if (proof == null) return attempts;
        Set<Integer> approved = episodes(proof.path("approvedEpisodes"));
        JsonNode previous = payload.path("automaticReviewProgress");
        Set<Integer> credited = episodes(previous.path("creditedEpisodes"));
        Set<Integer> expected = episodes(payload.path("codexExecution").path("request").path("input").path("expectedEpisodes"));
        if (previous.isMissingNode()) {
            // No historical comparison exists for old jobs. Establish a
            // baseline without replenishing an already exhausted allowance.
            saveProgress(payload, proof, approved);
        } else if (VERSION.equals(previous.path("version").asText())
                && previous.path("sourceFingerprint").equals(proof.path("sourceFingerprint"))
                && hash(previous.path("contentBinding")) && credited != null && expected.containsAll(credited)) {
            if (previous.path("contentBinding").equals(proof.path("contentBinding"))) {
                // A regression, a changed draft, or restoring a previously
                // credited approval must not create another retry allowance.
                if (approved.containsAll(credited) && approved.size() > credited.size()) {
                    attempts = 0;
                    saveProgress(payload, proof, approved);
                }
            } else {
                // A code/model/mapping binding change starts a new baseline,
                // not a new allowance. Keep the job-wide high-water set so
                // switching bindings cannot repeatedly credit the same work.
                TreeSet<Integer> baseline = new TreeSet<>(credited);
                baseline.addAll(approved);
                saveProgress(payload, proof, baseline);
            }
        }
        payload.put("automaticReviewRetries", attempts);
        return attempts;
    }

    static void recordRetry(ObjectNode payload, int stalledAttempts) {
        payload.put("automaticReviewRetries", stalledAttempts + 1);
        payload.put("automaticReviewRetriesTotal", payload.path("automaticReviewRetriesTotal").asLong(0) + 1);
    }

    private static void saveProgress(ObjectNode payload, JsonNode proof, Set<Integer> credited) {
        ObjectNode progress = payload.putObject("automaticReviewProgress")
                .put("version", VERSION)
                .put("sourceFingerprint", proof.path("sourceFingerprint").asText())
                .put("contentBinding", proof.path("contentBinding").asText());
        var values = progress.putArray("creditedEpisodes");
        credited.stream().sorted().forEach(values::add);
    }

    private static JsonNode validProof(OutlineJob job, ObjectNode payload) {
        JsonNode execution = payload.path("codexExecution");
        JsonNode request = execution.path("request");
        JsonNode state = execution.path("lastState");
        JsonNode receipt = state.path("receipt");
        JsonNode proof = receipt.path("recoveryProgress");
        if (!request.isObject() || !request.path("input").isObject()
                || !job.id().equals(request.path("jobId").asText())
                || !job.kind().equals(request.path("kind").asText())
                || !"needs_review".equals(state.path("status").asText()) || !state.path("quiescent").asBoolean(false)
                || !"codex-v1".equals(receipt.path("engine").asText())
                || !receipt.path("passed").isBoolean() || receipt.path("passed").asBoolean()
                || !VERSION.equals(proof.path("version").asText()) || !hash(proof.path("contentBinding"))
                || !hash(state.path("runtimeFingerprint"))
                || !state.path("runtimeFingerprint").equals(receipt.path("runtimeFingerprint"))) return null;
        for (String key : List.of("jobId", "revision", "inputFingerprint"))
            if (!request.path(key).equals(state.path(key))) return null;
        String runId = OutlineCodexHashes.runId(request);
        if (!runId.equals(execution.path("runId").asText()) || !runId.equals(state.path("runId").asText())
                || !OutlineCodexHashes.json(request.path("input")).equals(request.path("inputFingerprint").asText())) return null;
        ObjectNode input = (ObjectNode) request.path("input").deepCopy();
        input.remove(List.of("resumeFromRunId", "previousInputFingerprint", "mapping"));
        ObjectNode source = input.objectNode().put("kind", job.kind());
        source.set("input", input);
        if (!OutlineCodexHashes.json(source).equals(proof.path("sourceFingerprint").asText())) return null;
        Set<Integer> expected = episodes(input.path("expectedEpisodes"));
        Set<Integer> approved = episodes(proof.path("approvedEpisodes"));
        if (expected == null || expected.isEmpty() || approved == null || !expected.containsAll(approved)) return null;
        return proof;
    }

    private static boolean hash(JsonNode value) {
        return value.isTextual() && value.asText().matches("[a-f0-9]{64}");
    }

    private static Set<Integer> episodes(JsonNode values) {
        if (!values.isArray() || values.size() > 500) return null;
        Set<Integer> result = new TreeSet<>();
        for (JsonNode value : values) {
            if (!value.isIntegralNumber() || !value.canConvertToInt() || value.intValue() < 1
                    || !result.add(value.intValue())) return null;
        }
        return result;
    }
}
