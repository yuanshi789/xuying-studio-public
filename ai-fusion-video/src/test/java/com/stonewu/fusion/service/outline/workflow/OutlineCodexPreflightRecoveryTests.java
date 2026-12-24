package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.Instant;
import java.time.LocalDateTime;
import java.math.BigInteger;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class OutlineCodexPreflightRecoveryTests {
    static final ObjectMapper JSON = new ObjectMapper();
    static final String OLD = "a".repeat(64);
    static final String NEXT = "b".repeat(64);
    static final Instant NOW = Instant.parse("2026-10-10T04:10:00Z");
    static final String FIRST = "2026-10-10T03:40:01.189204+00:00";

    static OutlineJob fixture() {
        ObjectNode p = JSON.createObjectNode().put("executionEngine", "codex-v1")
                .put("title", "真实原片任务").put("template", "job/template.xlsx")
                .put("tolerancePercent", 10).put("codexModel", "gpt-6.1-sol").put("codexEffort", "max")
                .put("codexConfigVersion", "codex-outline-v1").put("codexRevision", 2)
                .put("createdAt", "2026-10-10T03:39:54Z");
        p.putArray("expectedEpisodes").add(1).add(2);
        p.putObject("videos").putObject("1").put("path", "job/1.mp4").put("name", "第1集.mp4");
        ((ObjectNode) p.path("videos")).putObject("2").put("path", "job/2.mp4").put("name", "第2集.mp4");
        OutlineCodexNativeVideoProfile.freeze(p, "original", OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE, OLD);
        ObjectNode base = JSON.createObjectNode();
        base.set("expectedEpisodes", p.path("expectedEpisodes").deepCopy());
        base.putObject("template").put("path", "job/template.xlsx").put("sha256", "c".repeat(64));
        base.putArray("videos").addObject().put("episode", 1).put("path", "job/1.mp4").put("sha256", "d".repeat(64));
        ((ArrayNode) base.path("videos")).addObject().put("episode", 2).put("path", "job/2.mp4").put("sha256", "e".repeat(64));
        ObjectNode current = request(p, 0, base);
        for (int revision = 1; revision <= 2; revision++) {
            ObjectNode input = base.deepCopy().put("resumeFromRunId", OutlineCodexHashes.runId(current))
                    .put("previousInputFingerprint", current.path("inputFingerprint").asText());
            current = request(p, revision, input);
        }
        p.put("codexResumeFromRunId", current.path("input").path("resumeFromRunId").asText())
                .put("codexPreviousInputFingerprint", current.path("input").path("previousInputFingerprint").asText());
        p.putObject("codexExecution").put("workerToken", "private-current-lease").set("request", current);
        return new OutlineJob("job", 35, 7, "original", "failed", "处理失败，原件保留", "runner HTTP 422",
                null, 1L, p, null, null, null, null, LocalDateTime.of(2026, 10, 10, 11, 52, 53));
    }

    private static ObjectNode request(ObjectNode payload, int revision, ObjectNode input) {
        ObjectNode q = JSON.createObjectNode().put("jobId", "job").put("revision", revision)
                .put("kind", "original").put("title", "真实原片任务").put("tolerancePercent", 10)
                .put("model", "gpt-6.1-sol").put("effort", "max").put("configVersion", "codex-outline-v1")
                .put("workerToken", "private-current-lease").put("inputFingerprint", OutlineCodexHashes.json(input));
        q.set("input", input);
        OutlineCodexNativeVideoProfile.copyToRequest(payload, "original", q);
        return q;
    }

    static ObjectNode recoveryProof(OutlineJob job) {
        JsonNode q = job.payload().path("codexExecution").path("request");
        ObjectNode base = q.path("input").deepCopy();
        base.remove(List.of("resumeFromRunId", "previousInputFingerprint"));
        ObjectNode sourceRequest = request((ObjectNode) job.payload(), 0, base);
        ObjectNode firstRejectedInput = base.deepCopy().put("resumeFromRunId", OutlineCodexHashes.runId(sourceRequest))
                .put("previousInputFingerprint", sourceRequest.path("inputFingerprint").asText());
        ObjectNode firstRejectedRequest = request((ObjectNode) job.payload(), 1, firstRejectedInput);
        ObjectNode p = JSON.createObjectNode().put("version", OutlineCodexPreflightRecovery.VERSION)
                .put("readOnly", true).put("jobId", job.id())
                .put("rejectedRunId", OutlineCodexHashes.runId(q)).put("rejectedRevision", 2)
                .put("rejectedInputFingerprint", q.path("inputFingerprint").asText())
                .put("inputContentFingerprint", OutlineCodexHashes.json(base))
                .put("configurationFingerprint", OutlineCodexPreflightRecovery.configurationFingerprint(q))
                .put("normalizedConfigurationFingerprint", "f".repeat(64)).put("sourceRequestHash", "9".repeat(64))
                .put("sourceRunId", OutlineCodexHashes.runId(sourceRequest)).put("sourceRevision", 0)
                .put("sourceInputFingerprint", sourceRequest.path("inputFingerprint").asText())
                .put("sourceRuntimeFingerprint", OLD).put("sourceFirstStartedAt", FIRST)
                .put("sourceElapsedSeconds", 9.393844).put("sourceWasExecuted", true)
                .put("modelCallsStarted", false).put("resultsReused", false);
        ArrayNode chain = p.putArray("rejectedChain");
        rejected(chain, q, "2026-10-10T03:52:53Z");
        rejected(chain, firstRejectedRequest, "2026-10-10T03:52:43Z");
        ObjectNode source = p.putObject("sourceState").put("jobId", job.id()).put("kind", "original")
                .put("runId", p.path("sourceRunId").asText()).put("revision", 0)
                .put("inputFingerprint", p.path("sourceInputFingerprint").asText())
                .put("runtimeFingerprint", OLD).put("runtimeVersion", "codex-outline-v1")
                .put("status", "failed").put("quiescent", true).put("ownedProcessCount", 0).put("modelCalls", 0)
                .put("createdAt", "2026-10-10T03:40:00.819221+00:00")
                .put("updatedAt", "2026-10-10T03:40:10.583048+00:00");
        source.putObject("pipelineProgress").put("startedAt", FIRST).put("elapsedSeconds", 1.505)
                .put("stage", "build-cast-index").put("generatedCount", 0).put("videoReadCount", 0);
        ArrayNode bindings = p.putArray("sourceMediaBindings");
        bindings.addObject().put("kind", "template").put("path", base.path("template").path("path").asText())
                .put("sha256", base.path("template").path("sha256").asText()).put("verified", true);
        for (JsonNode row : base.path("videos")) bindings.addObject().put("kind", "video")
                .put("episode", row.path("episode").asInt()).put("path", row.path("path").asText())
                .put("sha256", row.path("sha256").asText()).put("verified", true);
        return p;
    }

    private static void rejected(ArrayNode chain, JsonNode request, String created) {
        chain.addObject().put("jobId", request.path("jobId").asText()).put("runId", OutlineCodexHashes.runId(request))
                .put("revision", request.path("revision").asInt()).put("inputFingerprint", request.path("inputFingerprint").asText())
                .put("status", "stopped").put("preflightOnly", true).put("tombstone", true)
                .put("quiescent", true).put("hasRequestFile", false).put("executionIdPresent", false)
                .put("hasResult", false).put("modelCalls", 0).put("sessionCount", 0).put("ownedProcessCount", 0)
                .put("createdAt", created).put("updatedAt", created)
                .put("inputResumeFromRunId", request.path("input").path("resumeFromRunId").asText())
                .put("previousInputFingerprint", request.path("input").path("previousInputFingerprint").asText());
    }

    static ObjectNode publicTombstone(OutlineJob job) {
        JsonNode q = job.payload().path("codexExecution").path("request");
        ObjectNode tombstone = JSON.createObjectNode().put("jobId", job.id()).put("runId", OutlineCodexHashes.runId(q))
                .put("revision", q.path("revision").asInt()).put("inputFingerprint", q.path("inputFingerprint").asText())
                .put("status", "stopped").put("quiescent", true);
        tombstone.putNull("runtimeFingerprint");
        tombstone.putNull("ownedProcessCount");
        return tombstone;
    }

    @Test
    void exactAuthenticatedChainPreservesFirstTimeOriginalFailureAndRejectedIdentitiesWithoutApprovals() {
        OutlineJob job = fixture(); ObjectNode proof = recoveryProof(job);
        JsonNode before = job.payload().deepCopy();
        ObjectNode upgraded = OutlineCodexRuntimeUpgrade.payload(job, proof, NEXT, NOW);
        assertThat(job.payload()).isEqualTo(before);
        assertThat(upgraded.path("codexRevision").asInt()).isEqualTo(3);
        assertThat(upgraded.path("codexResumeFromRunId")).isEqualTo(proof.path("sourceRunId"));
        assertThat(upgraded.path("codexPreviousInputFingerprint")).isEqualTo(proof.path("sourceInputFingerprint"));
        assertThat(upgraded.path("codexFirstStartedAt").asText()).isEqualTo(FIRST);
        assertThat(upgraded.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isEqualTo(9.393844);
        JsonNode history = upgraded.path(OutlineCodexRuntimeUpgrade.HISTORY).get(0);
        assertThat(history.path("priorError").asText()).contains("HTTP 422");
        assertThat(history.path("priorRunId")).isEqualTo(proof.path("rejectedRunId"));
        assertThat(history.path("preflightRecoveryProof")).isEqualTo(proof);
        assertThat(history.path("preflightRecoveryProof").path("sourceState").path("pipelineProgress").path("elapsedSeconds").asDouble()).isEqualTo(1.505);
        assertThat(history.path("preflightAttemptElapsedSeconds").asDouble()).isZero();
        assertThat(history.path("oldApprovalsReused").asBoolean(true)).isFalse();
        assertThat(history.path("priorExecution").path("request").has("workerToken")).isFalse();
        for (String field : new String[]{"videos", "template", "expectedEpisodes", "title", "tolerancePercent", "codexModel", "codexEffort"})
            assertThat(upgraded.path(field)).isEqualTo(before.path(field));
    }

    @Test
    void sparsePublicTombstoneNeverPassesTheOrdinaryProofGate() {
        OutlineJob job = fixture();
        assertThat(OutlineCodexPreflightRecovery.requiresProof(job, publicTombstone(job))).isTrue();
        assertThatThrownBy(() -> OutlineCodexRuntimeUpgrade.proof(job, publicTombstone(job))).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"version", "readOnly", "sourceWasExecuted", "modelCallsStarted", "resultsReused", "jobId", "rejectedRunId", "rejectedRevision", "rejectedInputFingerprint", "inputContentFingerprint", "configurationFingerprint", "normalizedConfigurationFingerprint", "sourceRequestHash", "sourceRunId", "sourceRevision", "sourceInputFingerprint", "sourceRuntimeFingerprint", "sourceFirstStartedAt", "sourceElapsedMissing", "sourceElapsedNegative", "sourceElapsedNaN", "sourceElapsedInflated", "sourceStateStatus", "sourceStateQuiescent", "sourceStateOwnedProcessCount", "sourceStateOwnedOverflow", "sourceStateRuntime", "sourceStateStarted", "sourceStateCreated", "sourceStateUpdated", "sourceStateResult", "workerToken", "sourceKind"})
    void rejectsIdentityConfigurationExecutionOrTimingDrift(String field) {
        OutlineJob job = fixture(); ObjectNode p = recoveryProof(job); ObjectNode source = (ObjectNode) p.path("sourceState");
        switch (field) {
            case "readOnly", "sourceWasExecuted" -> p.put(field, false);
            case "modelCallsStarted", "resultsReused" -> p.put(field, true);
            case "rejectedRevision", "sourceRevision" -> p.put(field, 9);
            case "sourceElapsedMissing" -> p.remove("sourceElapsedSeconds");
            case "sourceElapsedNegative" -> p.put("sourceElapsedSeconds", -1);
            case "sourceElapsedNaN" -> p.put("sourceElapsedSeconds", Double.NaN);
            case "sourceElapsedInflated" -> p.put("sourceElapsedSeconds", 600);
            case "sourceStateStatus" -> source.put("status", "running");
            case "sourceStateQuiescent" -> source.put("quiescent", false);
            case "sourceStateOwnedProcessCount" -> source.put("ownedProcessCount", 1);
            case "sourceStateOwnedOverflow" -> source.set("ownedProcessCount", JSON.getNodeFactory().numberNode(new BigInteger("18446744073709551616")));
            case "sourceStateRuntime" -> source.put("runtimeFingerprint", NEXT);
            case "sourceStateStarted" -> ((ObjectNode) source.path("pipelineProgress")).put("startedAt", "invalid");
            case "sourceStateCreated" -> source.put("createdAt", "2026-10-10T04:00:00Z");
            case "sourceStateUpdated" -> source.put("updatedAt", "2026-10-10T03:00:00Z");
            case "sourceStateResult" -> source.putObject("result").put("injected", true);
            case "workerToken" -> source.put("workerToken", "private-value-must-never-be-audited");
            case "sourceKind" -> source.put("kind", "replacement");
            default -> p.put(field, "different");
        }
        assertThatThrownBy(() -> OutlineCodexRuntimeUpgrade.proof(job, p)).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"jobId", "runId", "revision", "revision-overflow", "inputFingerprint", "status", "preflightOnly", "tombstone", "quiescent", "hasRequestFile", "executionIdPresent", "hasResult", "modelCalls", "sessionCount", "ownedProcessCount", "ownedProcessOverflow", "inputResumeFromRunId", "previousInputFingerprint", "createdAt", "updatedAt", "missing", "empty", "cycle", "overlong"})
    void refusesIncompleteExecutedDiscontinuousOrOverlongRejectedChain(String field) {
        OutlineJob job = fixture(); ObjectNode p = recoveryProof(job); ArrayNode rows = (ArrayNode) p.path("rejectedChain");
        ObjectNode row = (ObjectNode) rows.get(0);
        switch (field) {
            case "preflightOnly", "tombstone", "quiescent" -> row.put(field, false);
            case "hasRequestFile", "executionIdPresent", "hasResult" -> row.put(field, true);
            case "modelCalls", "sessionCount", "ownedProcessCount", "revision" -> row.put(field, 9);
            case "ownedProcessOverflow" -> row.put("ownedProcessCount", 4294967296L);
            case "revision-overflow" -> row.put("revision", 4294967298L);
            case "createdAt" -> ((ObjectNode) rows.get(1)).put("createdAt", "2026-10-10T04:00:00Z");
            case "updatedAt" -> row.put("updatedAt", "2026-10-10T03:00:00Z");
            case "missing" -> p.remove("rejectedChain");
            case "empty" -> p.putArray("rejectedChain");
            case "cycle" -> rows.add(row.deepCopy());
            case "overlong" -> { for (int n = 0; n < 16; n++) rows.add(row.deepCopy()); }
            default -> row.put(field, "different");
        }
        assertThatThrownBy(() -> OutlineCodexRuntimeUpgrade.proof(job, p)).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"template-sha", "video-sha", "template-path", "video-path", "video-episode", "video-order", "unverified", "missing", "extra", "secret"})
    void requiresEveryExactOriginalTemplateAndVideoBinding(String field) {
        OutlineJob job = fixture(); ObjectNode p = recoveryProof(job); ArrayNode rows = (ArrayNode) p.path("sourceMediaBindings");
        ObjectNode row = (ObjectNode) rows.get(field.startsWith("template") ? 0 : 1);
        switch (field) {
            case "template-sha", "video-sha" -> row.put("sha256", "f".repeat(64));
            case "template-path", "video-path" -> row.put("path", "other/source");
            case "video-episode" -> row.put("episode", 9);
            case "video-order" -> { JsonNode a = rows.get(1).deepCopy(); rows.set(1, rows.get(2).deepCopy()); rows.set(2, a); }
            case "unverified" -> row.put("verified", false);
            case "missing" -> rows.remove(2);
            case "extra" -> rows.add(row.deepCopy());
            case "secret" -> row.put("apiKey", "never-include");
        }
        assertThatThrownBy(() -> OutlineCodexRuntimeUpgrade.proof(job, p)).isInstanceOf(BusinessException.class);
    }

    @Test
    void neverRecountsAnAlreadyAuditedExecutionOrResetsItsFirstStart() {
        OutlineJob job = fixture(); ObjectNode p = (ObjectNode) job.payload(); ObjectNode proof = recoveryProof(job);
        p.put("codexRuntimeElapsedBeforeSeconds", 9.393844).put("codexFirstStartedAt", "2026-10-10T03:00:00Z");
        p.putArray(OutlineCodexRuntimeUpgrade.HISTORY).addObject().put("executionElapsedRunId", proof.path("sourceRunId").asText())
                .put("priorElapsedSeconds", 9.393844)
                .put("fromRuntimeFingerprint", "8".repeat(64)).put("toRuntimeFingerprint", "7".repeat(64));
        ObjectNode result = OutlineCodexRuntimeUpgrade.payload(job, proof, NEXT, NOW);
        assertThat(result.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isEqualTo(9.393844);
        assertThat(result.path("codexFirstStartedAt").asText()).isEqualTo("2026-10-10T03:00:00Z");
        assertThat(result.path(OutlineCodexRuntimeUpgrade.HISTORY).get(1).path("priorElapsedSeconds").asDouble()).isZero();
    }

    @Test
    void preflightNeverRecountsASourceAlreadyAuditedByOrdinaryRetry() {
        OutlineJob job = fixture(); ObjectNode payload = (ObjectNode) job.payload(); ObjectNode proof = recoveryProof(job);
        double elapsed = proof.path("sourceElapsedSeconds").asDouble();
        payload.put("codexRuntimeElapsedBeforeSeconds", elapsed).put("codexFirstStartedAt", "2026-10-10T03:00:00Z");
        payload.putArray(OutlineCodexRetryAccounting.HISTORY).addObject()
                .put("runId", proof.path("sourceRunId").asText()).put("elapsedSeconds", elapsed);
        ObjectNode result = OutlineCodexRuntimeUpgrade.payload(job, proof, NEXT, NOW);
        assertThat(result.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isEqualTo(elapsed);
        assertThat(result.path(OutlineCodexRuntimeUpgrade.HISTORY).get(0).path("priorElapsedSeconds").asDouble()).isZero();
    }

    private static ObjectNode emptyProgress(OutlineJob job) {
        ObjectNode progress = JSON.createObjectNode().put("kind", job.kind())
                .put("title", job.payload().path("title").asText()).put("deliveryStage", "codex-processing");
        for (String field : List.of("episodes", "events", "characters", "notes")) progress.putArray(field);
        return progress;
    }

    private static OutlineJob withResult(OutlineJob job, JsonNode result, JsonNode mapping, String fileUrl) {
        return new OutlineJob(job.id(), job.projectId(), job.userId(), job.kind(), job.status(), job.progress(),
                job.error(), job.sourceJobId(), job.modelId(), job.payload(), result, mapping, fileUrl,
                job.workerToken(), job.updatedAt());
    }

    @Test
    void exactZeroContentEngineProgressIsAllowedAndPreservedInTheUpgradeAudit() {
        OutlineJob source = fixture(); ObjectNode progress = emptyProgress(source);
        OutlineJob job = withResult(source, progress, null, null);
        ObjectNode upgraded = OutlineCodexRuntimeUpgrade.payload(job, recoveryProof(job), NEXT, NOW);
        assertThat(upgraded.path(OutlineCodexRuntimeUpgrade.HISTORY).get(0).path("priorResult")).isEqualTo(progress);
        assertThat(job.result()).isEqualTo(progress);
        assertThat(upgraded.path("codexRevision").asInt()).isEqualTo(3);
        assertThat(upgraded.path("codexFirstStartedAt").asText()).isEqualTo(FIRST);
        assertThat(upgraded.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isEqualTo(9.393844);
    }

    @ParameterizedTest
    @ValueSource(strings = {"episodes", "events", "characters", "notes", "stage", "missing-stage", "kind", "kind-number", "title", "title-number", "missing-array", "null-array", "object-array", "approval", "review", "extra-null", "empty-object", "null-node", "mapping", "fileUrl"})
    void neverConfusesActualContentReviewOrAnUnknownEmptyObjectWithEngineProgress(String field) {
        OutlineJob source = fixture(); ObjectNode p = emptyProgress(source);
        JsonNode result = p; JsonNode mapping = null; String fileUrl = null;
        switch (field) {
            case "episodes", "events", "characters", "notes" -> ((ArrayNode) p.path(field)).addObject().put("content", "actual content");
            case "stage" -> p.put("deliveryStage", "codex-program-validation");
            case "missing-stage" -> p.remove("deliveryStage");
            case "kind" -> p.put("kind", "replacement");
            case "kind-number" -> p.put("kind", 0);
            case "title" -> p.put("title", "other title");
            case "title-number" -> p.put("title", 0);
            case "missing-array" -> p.remove("notes");
            case "null-array" -> p.putNull("episodes");
            case "object-array" -> p.putObject("episodes");
            case "approval" -> p.put("approved", false);
            case "review" -> p.putArray("review");
            case "extra-null" -> p.putNull("unknown");
            case "empty-object" -> result = JSON.createObjectNode();
            case "null-node" -> result = JSON.nullNode();
            case "mapping" -> mapping = JSON.createObjectNode();
            case "fileUrl" -> fileUrl = "";
        }
        OutlineJob job = withResult(source, result, mapping, fileUrl);
        assertThatThrownBy(() -> OutlineCodexRuntimeUpgrade.proof(job, recoveryProof(job)))
                .isInstanceOf(BusinessException.class).hasMessageContaining("已有成果");
    }
}
