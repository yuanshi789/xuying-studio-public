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

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.data.Offset.offset;

class OutlineCodexRetryAccountingTests {
    static final ObjectMapper JSON = new ObjectMapper();
    static final String RUNTIME = "a".repeat(64);
    static final String SOURCE_MANIFEST = "f".repeat(64);
    static final Instant NOW = Instant.parse("2026-10-09T13:00:00Z");
    static final String START = "2026-10-09T12:03:05.396952+00:00";

    /** Real frozen request copied from the actual-JAR upgrade fixture, without depending on that test class. */
    static OutlineJob fixture() {
        ObjectNode payload = JSON.createObjectNode().put("executionEngine", "codex-v1")
                .put("title", "真实原片任务").put("template", "job/template.xlsx")
                .put("tolerancePercent", 10).put("codexModel", "gpt-6.1-sol").put("codexEffort", "max")
                .put("codexConfigVersion", "codex-outline-v1").put("codexRevision", 0)
                .put("createdAt", "2026-10-09T12:00:00Z").put("codexBudgetSeconds", 3600)
                .put("codexMaxModelCalls", 120);
        payload.putArray("expectedEpisodes").add(1).add(2);
        ObjectNode videos = payload.putObject("videos");
        videos.putObject("1").put("path", "job/1.mp4").put("name", "第1集.mp4");
        videos.putObject("2").put("path", "job/2.mp4").put("name", "第2集.mp4");
        OutlineCodexNativeVideoProfile.freeze(payload, "original", OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE, RUNTIME);
        ObjectNode input = JSON.createObjectNode();
        input.set("expectedEpisodes", payload.path("expectedEpisodes").deepCopy());
        input.putObject("template").put("sha256", "c".repeat(64));
        input.putArray("videos").addObject().put("episode", 1).put("sha256", "d".repeat(64));
        ((ArrayNode) input.path("videos")).addObject().put("episode", 2).put("sha256", "e".repeat(64));
        ObjectNode request = JSON.createObjectNode().put("jobId", "job").put("revision", 0)
                .put("kind", "original").put("title", "真实原片任务").put("tolerancePercent", 10)
                .put("model", "gpt-6.1-sol").put("effort", "max").put("configVersion", "codex-outline-v1")
                .put("workerToken", "historical-private-lease").put("inputFingerprint", OutlineCodexHashes.json(input));
        request.set("input", input);
        OutlineCodexNativeVideoProfile.copyToRequest(payload, "original", request);
        ObjectNode execution = payload.putObject("codexExecution").put("runId", OutlineCodexHashes.runId(request));
        execution.set("request", request);
        ObjectNode result = JSON.createObjectNode().put("deliveryStage", "codex-program-validation");
        result.putArray("episodes").addObject().put("episode", 2).put("content", "历史部分稿");
        ObjectNode mapping = JSON.createObjectNode().put("historicalMapping", true);
        OutlineJob job = new OutlineJob("job", 35, 7, "original", "failed", "原文提取失败", "真实旧失败", null,
                1L, payload, result, mapping, "/historical.xlsx", null, LocalDateTime.of(2026, 10, 9, 20, 16, 26));
        execution.set("lastState", proof(job));
        return job;
    }

    static OutlineJob geminiFixture() {
        OutlineJob job = fixture();
        ObjectNode payload = (ObjectNode) job.payload();
        payload.remove(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD);
        OutlineCodexNativeVideoProfile.freeze(payload, "original", OutlineCodexNativeVideoProfile.GEMINI_ID_FLOW_PROFILE, RUNTIME);
        OutlineCodexNativeVideoProfile.copyToRequest(payload, "original", (ObjectNode) payload.path("codexExecution").path("request"));
        ((ObjectNode) payload.path("codexExecution")).set("lastState", proof(job));
        return job;
    }

    static OutlineJob gptDeliveryFixture() {
        OutlineJob job = fixture();
        ObjectNode payload = (ObjectNode) job.payload();
        payload.remove(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD);
        OutlineCodexNativeVideoProfile.freeze(payload, "original", OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE, RUNTIME);
        OutlineCodexNativeVideoProfile.copyToRequest(payload, "original", (ObjectNode) payload.path("codexExecution").path("request"));
        ((ObjectNode) payload.path("codexExecution")).set("lastState", proof(job));
        return job;
    }

    static OutlineJob replacementFixture() {
        OutlineJob old = fixture();
        ObjectNode payload = (ObjectNode) old.payload();
        payload.remove(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD);
        payload.put("replacementPath", "job/replacement.xlsx");
        OutlineCodexNativeVideoProfile.freeze(payload, "replacement", OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE, RUNTIME);
        ObjectNode input = JSON.createObjectNode();
        input.set("expectedEpisodes", payload.path("expectedEpisodes").deepCopy());
        input.putObject("template").put("sha256", "c".repeat(64));
        input.putObject("replacement").put("sha256", "d".repeat(64));
        input.putObject("source").put("kind", "generated-outline").put("jobId", "original-job")
                .put("documentSha256", OutlineCodexHashes.json(old.result())).set("document", old.result().deepCopy());
        ObjectNode request = JSON.createObjectNode().put("jobId", old.id()).put("revision", 0).put("kind", "replacement")
                .put("title", payload.path("title").asText()).put("tolerancePercent", 10)
                .put("model", "gpt-6.1-sol").put("effort", "max").put("configVersion", "codex-outline-v1")
                .put("workerToken", "historical-private-lease").put("inputFingerprint", OutlineCodexHashes.json(input));
        request.set("input", input);
        OutlineCodexNativeVideoProfile.copyToRequest(payload, "replacement", request);
        ObjectNode execution = payload.putObject("codexExecution").put("runId", OutlineCodexHashes.runId(request));
        execution.set("request", request);
        OutlineJob job = new OutlineJob(old.id(), old.projectId(), old.userId(), "replacement", old.status(), old.progress(),
                old.error(), "original-job", old.modelId(), payload, old.result(), old.mapping(), old.fileUrl(), null, old.updatedAt());
        execution.set("lastState", proof(job));
        return job;
    }

    static ObjectNode proof(OutlineJob job) {
        return proof(job.payload().path("codexExecution").path("request"), 801.272, START);
    }

    static ObjectNode proof(JsonNode request, double elapsed, String start) {
        ObjectNode state = JSON.createObjectNode().put("runId", OutlineCodexHashes.runId(request))
                .put("jobId", request.path("jobId").asText()).put("revision", request.path("revision").asInt())
                .put("kind", request.path("kind").asText()).put("inputFingerprint", request.path("inputFingerprint").asText())
                .put("runtimeFingerprint", request.path("expectedRuntimeFingerprint").asText())
                .put("runtimeVersion", "codex-outline-v1").put("sourceManifestSHA256", SOURCE_MANIFEST)
                .put("status", "failed").put("quiescent", true).put("ownedProcessCount", 0);
        state.putObject("pipelineProgress").put("elapsedSeconds", elapsed).put("startedAt", start).put("generatedCount", 1);
        return state;
    }

    static void roles(ObjectNode state, String kind) {
        ObjectNode roles = state.putObject("executionManifest").putObject("roles");
        for (String name : kind.equals("original") ? new String[]{"videoReader", "outlineWriter", "coreWriter"}
                : new String[]{"outlineWriter", "coreWriter"})
            roles.putObject(name).put("model", "gpt-6.1-sol").put("requestedEffort", "max").put("effectiveEffort", "max");
    }

    static void roles(ObjectNode state, JsonNode request) {
        roles(state, request.path("kind").asText());
        if (request.path("kind").asText().equals("original")) {
            ObjectNode reader = (ObjectNode) state.path("executionManifest").path("roles").path("videoReader");
            reader.set("model", request.path("nativeSourceModel").deepCopy());
            reader.set("requestedEffort", request.path("nativeSourceEffort").deepCopy());
            reader.set("effectiveEffort", request.path("nativeSourceEffort").deepCopy());
        }
    }

    static OutlineJob changed(OutlineJob job, String status, String worker, JsonNode payload) {
        return new OutlineJob(job.id(), job.projectId(), job.userId(), job.kind(), status, job.progress(), job.error(),
                job.sourceJobId(), job.modelId(), payload, job.result(), job.mapping(), job.fileUrl(), worker, job.updatedAt());
    }

    static OutlineJob withMissingPredecessor() {
        return withMissingPredecessor(fixture());
    }

    static OutlineJob withMissingPredecessor(OutlineJob job) {
        ObjectNode payload = (ObjectNode) job.payload();
        ObjectNode request = (ObjectNode) payload.path("codexExecution").path("request");
        payload.put("codexRevision", 6).put("codexRuntimeElapsedBeforeSeconds", 1389.899844)
                .put("codexFirstStartedAt", "2026-10-09T10:00:00+00:00");
        request.put("revision", 6);
        ObjectNode predecessor = request.deepCopy().put("revision", 5);
        payload.put("codexResumeFromRunId", OutlineCodexHashes.runId(predecessor))
                .put("codexPreviousInputFingerprint", request.path("inputFingerprint").asText());
        ((ObjectNode) payload.path("codexExecution")).put("runId", OutlineCodexHashes.runId(request)).set("lastState", proof(job));
        return job;
    }

    static ObjectNode predecessorProof(OutlineJob job) {
        JsonNode request = OutlineCodexRetryAccounting.missingPredecessorRequest(job);
        ObjectNode proof = proof(request, 120.998, "2026-10-09T12:01:00Z");
        roles(proof, request);
        return proof;
    }

    @Test
    void accountsRawTerminalElapsedAndPreservesFrozenInputExecutionAndPriorContent() {
        OutlineJob job = fixture();
        JsonNode original = job.payload().deepCopy();
        ObjectNode result = OutlineCodexRetryAccounting.payload(job, proof(job), null, NOW);
        assertThat(result.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isEqualTo(801.272);
        assertThat(Instant.parse(result.path("codexFirstStartedAt").asText())).isEqualTo(Instant.parse(START));
        for (String field : new String[]{"videos", "template", "expectedEpisodes", "title", "tolerancePercent",
                "codexModel", "codexEffort", "codexConfigVersion", "codexBudgetSeconds", "codexMaxModelCalls",
                "createdAt", "codexRevision", "codexExecution", OutlineCodexNativeVideoProfile.PAYLOAD_FIELD})
            assertThat(result.path(field)).as(field).isEqualTo(original.path(field));
        JsonNode entry = result.path(OutlineCodexRetryAccounting.HISTORY).get(0);
        assertThat(entry.path("runId").asText()).isEqualTo(OutlineCodexRetryAccounting.runId(job));
        assertThat(entry.path("elapsedSeconds").asDouble()).isEqualTo(801.272);
        assertThat(entry.path("recoveredPredecessor").asBoolean(true)).isFalse();
        assertThat(entry.path("priorResult")).isEqualTo(job.result());
        assertThat(entry.path("priorMapping")).isEqualTo(job.mapping());
        assertThat(entry.path("priorFileUrl").asText()).isEqualTo(job.fileUrl());
        assertThat(entry.path("priorError").asText()).isEqualTo(job.error());
        assertThat(job.payload()).isEqualTo(original);
    }

    @Test
    void repairsOnlyTheContinuousSameInputPredecessorAndPreservesOriginalStartText() {
        OutlineJob job = withMissingPredecessor();
        JsonNode original = job.payload().deepCopy();
        ObjectNode current = proof(job);
        roles(current, job.kind());
        ObjectNode result = OutlineCodexRetryAccounting.payload(job, current, predecessorProof(job), NOW);
        assertThat(result.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isCloseTo(2312.169844, offset(0.0000001));
        assertThat(result.path("codexFirstStartedAt").asText()).isEqualTo("2026-10-09T10:00:00+00:00");
        JsonNode history = result.path(OutlineCodexRetryAccounting.HISTORY);
        assertThat(history).hasSize(2);
        assertThat(history.get(0).path("runId")).isEqualTo(original.path("codexResumeFromRunId"));
        assertThat(history.get(0).path("revision").asInt()).isEqualTo(5);
        assertThat(history.get(0).path("elapsedSeconds").asDouble()).isEqualTo(120.998);
        assertThat(history.get(0).path("recoveredPredecessor").asBoolean()).isTrue();
        assertThat(history.get(1).path("revision").asInt()).isEqualTo(6);
        assertThat(history.get(1).path("elapsedSeconds").asDouble()).isEqualTo(801.272);
        assertThat(result.path("codexExecution")).isEqualTo(original.path("codexExecution"));
        assertThat(job.payload()).isEqualTo(original);
    }

    @Test
    void geminiReaderAndGptMaxWriterRolesAreCheckedAgainstTheirOwnFrozenConfiguration() {
        OutlineJob job = withMissingPredecessor(geminiFixture());
        JsonNode request = OutlineCodexRetryAccounting.request(job);
        ObjectNode current = proof(job);
        roles(current, request);
        ObjectNode previous = predecessorProof(job);
        JsonNode readers = previous.path("executionManifest").path("roles").path("videoReader");
        assertThat(readers.path("model").asText()).isEqualTo("gemini-3.1-pro-low");
        assertThat(readers.path("effectiveEffort").asText()).isEqualTo("provider_default");
        assertThat(previous.path("executionManifest").path("roles").path("outlineWriter").path("model").asText())
                .isEqualTo("gpt-6.1-sol");
        assertThat(OutlineCodexRetryAccounting.payload(job, current, previous, NOW)
                .path("codexRuntimeElapsedBeforeSeconds").asDouble()).isCloseTo(2312.169844, offset(0.0000001));
        ((ObjectNode) readers).put("model", "gpt-6.1-sol").put("requestedEffort", "max").put("effectiveEffort", "max");
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.verify(job, current, previous)).isInstanceOf(BusinessException.class);
    }

    @Test
    void replacementPredecessorAccountingRequiresOnlyItsWriterRoles() {
        OutlineJob job = withMissingPredecessor(replacementFixture());
        ObjectNode current = proof(job);
        roles(current, OutlineCodexRetryAccounting.request(job));
        ObjectNode previous = predecessorProof(job);
        assertThat(previous.path("executionManifest").path("roles").has("videoReader")).isFalse();
        assertThat(OutlineCodexRetryAccounting.payload(job, current, previous, NOW)
                .path("codexRuntimeElapsedBeforeSeconds").asDouble()).isCloseTo(2312.169844, offset(0.0000001));
    }

    @ParameterizedTest
    @ValueSource(strings = {"failed", "stopped", "needs_review"})
    void acceptsEveryQuiescentRetryTerminalState(String status) {
        OutlineJob job = changed(fixture(), status, null, fixture().payload());
        ObjectNode state = proof(job).put("status", status);
        assertThat(OutlineCodexRetryAccounting.payload(job, state, null, NOW)
                .path("codexRuntimeElapsedBeforeSeconds").asDouble()).isEqualTo(801.272);
    }

    @ParameterizedTest
    @ValueSource(strings = {"draft", "queued", "running", "stopping", "completed"})
    void rejectsUnreleasedOrNonRetryableJobStates(String status) {
        OutlineJob job = fixture();
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.request(changed(job, status, null, job.payload())))
                .isInstanceOf(BusinessException.class);
    }

    @Test
    void rejectsAnUnreleasedWorkerLease() {
        OutlineJob job = fixture();
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.request(changed(job, "failed", "active-lease", job.payload())))
                .isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"jobId", "runId", "revision", "revision-string", "inputFingerprint", "kind",
            "runtimeFingerprint", "runtimeVersion", "sourceManifestSHA256", "missing-source-manifest",
            "nonterminal", "not-quiescent", "quiescent-string", "live-process", "missing-process-count",
            "process-count-string", "elapsed", "elapsed-string", "negative-elapsed", "nan-elapsed",
            "infinite-elapsed", "startedAt", "missing-startedAt", "public-total"})
    void rejectsUnboundUnquietOrUnverifiableCurrentProof(String field) {
        OutlineJob job = fixture();
        ObjectNode state = proof(job);
        invalidateProof(state, field);
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.verify(job, state, null)).isInstanceOf(BusinessException.class);
    }

    static void invalidateProof(ObjectNode state, String field) {
        ObjectNode progress = (ObjectNode) state.path("pipelineProgress");
        switch (field) {
            case "revision" -> state.put("revision", 99);
            case "revision-string" -> state.put("revision", "0");
            case "missing-source-manifest" -> state.remove("sourceManifestSHA256");
            case "nonterminal" -> state.put("status", "running");
            case "not-quiescent" -> state.put("quiescent", false);
            case "quiescent-string" -> state.put("quiescent", "true");
            case "live-process" -> state.put("ownedProcessCount", 1);
            case "missing-process-count" -> state.remove("ownedProcessCount");
            case "process-count-string" -> state.put("ownedProcessCount", "0");
            case "elapsed" -> progress.remove("elapsedSeconds");
            case "elapsed-string" -> progress.put("elapsedSeconds", "801.272");
            case "negative-elapsed" -> progress.put("elapsedSeconds", -1);
            case "nan-elapsed" -> progress.put("elapsedSeconds", Double.NaN);
            case "infinite-elapsed" -> progress.put("elapsedSeconds", Double.POSITIVE_INFINITY);
            case "startedAt" -> progress.put("startedAt", "not-time");
            case "missing-startedAt" -> progress.remove("startedAt");
            case "public-total" -> progress.put("currentRunElapsedSeconds", 801.272);
            default -> state.put(field, "different");
        }
    }

    @ParameterizedTest
    @ValueSource(strings = {"title", "tolerancePercent", "codexModel", "codexEffort", "codexConfigVersion",
            "codexRevision", "input", "runId", "expectedEpisodes"})
    void rejectsPersistedRequestOrSourceDrift(String field) {
        OutlineJob job = fixture();
        ObjectNode payload = (ObjectNode) job.payload();
        switch (field) {
            case "input" -> ((ObjectNode) payload.path("codexExecution").path("request").path("input")).put("injected", "bad");
            case "runId" -> ((ObjectNode) payload.path("codexExecution")).put("runId", "b".repeat(32));
            case "codexRevision", "tolerancePercent" -> payload.put(field, 9);
            case "expectedEpisodes" -> payload.putArray(field).add(99);
            default -> payload.put(field, "changed");
        }
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.request(job)).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"unknown-run", "revision-gap", "different-input", "missing-fingerprint", "resume-input", "fingerprint-input"})
    void cannotInventOrSkipAnUnaccountedPredecessor(String field) {
        OutlineJob job = withMissingPredecessor();
        ObjectNode payload = (ObjectNode) job.payload();
        ObjectNode request = (ObjectNode) payload.path("codexExecution").path("request");
        if (field.equals("unknown-run")) payload.put("codexResumeFromRunId", "b".repeat(32));
        if (field.equals("revision-gap")) {
            ObjectNode old = request.deepCopy().put("revision", 4);
            payload.put("codexResumeFromRunId", OutlineCodexHashes.runId(old));
        }
        if (field.equals("different-input")) payload.put("codexPreviousInputFingerprint", "b".repeat(64));
        if (field.equals("missing-fingerprint")) payload.remove("codexPreviousInputFingerprint");
        if (field.endsWith("-input")) {
            ((ObjectNode) request.path("input")).put(field.equals("resume-input") ? "resumeFromRunId" : "previousInputFingerprint", "unknown");
            request.put("inputFingerprint", OutlineCodexHashes.json(request.path("input")));
            ((ObjectNode) payload.path("codexExecution")).put("runId", OutlineCodexHashes.runId(request));
        }
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.missingPredecessorRequest(job)).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"jobId", "runId", "revision", "inputFingerprint", "runtimeFingerprint", "runtimeVersion",
            "kind", "nonterminal", "live-process", "negative-elapsed", "startedAt", "sourceManifestSHA256",
            "different-manifest", "missing-roles", "role-model", "requested-effort", "effective-effort", "newer-start"})
    void rejectsInvalidPredecessorProofOrConfiguration(String field) {
        OutlineJob job = withMissingPredecessor();
        ObjectNode previous = predecessorProof(job);
        switch (field) {
            case "different-manifest" -> previous.put("sourceManifestSHA256", "b".repeat(64));
            case "missing-roles" -> previous.remove("executionManifest");
            case "role-model" -> ((ObjectNode) previous.path("executionManifest").path("roles").path("videoReader")).put("model", "gpt-6-astra");
            case "requested-effort" -> ((ObjectNode) previous.path("executionManifest").path("roles").path("outlineWriter")).put("requestedEffort", "high");
            case "effective-effort" -> ((ObjectNode) previous.path("executionManifest").path("roles").path("coreWriter")).put("effectiveEffort", "high");
            case "newer-start" -> ((ObjectNode) previous.path("pipelineProgress")).put("startedAt", "2026-10-09T12:30:00Z");
            default -> invalidateProof(previous, field);
        }
        ObjectNode current = proof(job);
        roles(current, job.kind());
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.verify(job, current, previous)).isInstanceOf(BusinessException.class);
    }

    @Test
    void predecessorProofIsRequiredOnlyWhenItsRunHasNotAlreadyBeenAccounted() {
        OutlineJob job = withMissingPredecessor();
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.verify(job, proof(job), null)).isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.verify(fixture(), proof(fixture()), predecessorProof(job)))
                .isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"retry", "upgrade", "preflight-source"})
    void recognizesExistingAccountingAcrossAllHistoryRoutes(String route) {
        OutlineJob job = withMissingPredecessor();
        ObjectNode payload = (ObjectNode) job.payload();
        String previous = payload.path("codexResumeFromRunId").asText();
        if (route.equals("retry")) payload.putArray(OutlineCodexRetryAccounting.HISTORY).addObject()
                .put("runId", previous).put("elapsedSeconds", 120.998);
        else {
            ObjectNode entry = payload.putArray(OutlineCodexRuntimeUpgrade.HISTORY).addObject().put("priorElapsedSeconds", 120.998);
            entry.put("priorRunId", route.equals("upgrade") ? previous : "b".repeat(32));
            if (route.equals("preflight-source")) entry.put("executionElapsedRunId", previous);
        }
        assertThat(OutlineCodexRetryAccounting.missingPredecessorRequest(job)).isNull();
        ObjectNode result = OutlineCodexRetryAccounting.payload(job, proof(job), null, NOW);
        assertThat(result.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isCloseTo(2191.171844, offset(0.0000001));
        assertThat(result.path(OutlineCodexRuntimeUpgrade.HISTORY)).isEqualTo(payload.path(OutlineCodexRuntimeUpgrade.HISTORY));
    }

    @Test
    void repeatedAccountingCannotIncreaseElapsedOrAppendTheSameRunAgain() {
        OutlineJob job = fixture();
        ObjectNode first = OutlineCodexRetryAccounting.payload(job, proof(job), null, NOW);
        OutlineJob alreadyAccounted = changed(job, "failed", null, first);
        ObjectNode second = OutlineCodexRetryAccounting.payload(alreadyAccounted, proof(alreadyAccounted), null, NOW.plusSeconds(1));
        assertThat(second.path("codexRuntimeElapsedBeforeSeconds")).isEqualTo(first.path("codexRuntimeElapsedBeforeSeconds"));
        assertThat(second.path(OutlineCodexRetryAccounting.HISTORY)).isEqualTo(first.path(OutlineCodexRetryAccounting.HISTORY));
    }

    @ParameterizedTest
    @ValueSource(strings = {"retry-history", "upgrade-history", "elapsed-string", "negative-before", "nan-before", "overflow",
            "bad-first-start", "later-first-start", "future-start"})
    void rejectsMalformedHistoricalAccountingOrImpossibleTiming(String field) {
        OutlineJob job = fixture();
        ObjectNode payload = (ObjectNode) job.payload();
        ObjectNode state = proof(job);
        switch (field) {
            case "retry-history" -> payload.put(OutlineCodexRetryAccounting.HISTORY, "invalid");
            case "upgrade-history" -> payload.put(OutlineCodexRuntimeUpgrade.HISTORY, "invalid");
            case "elapsed-string" -> payload.put("codexRuntimeElapsedBeforeSeconds", "90");
            case "negative-before" -> payload.put("codexRuntimeElapsedBeforeSeconds", -1);
            case "nan-before" -> payload.put("codexRuntimeElapsedBeforeSeconds", Double.NaN);
            case "overflow" -> {
                payload.put("codexRuntimeElapsedBeforeSeconds", Double.MAX_VALUE);
                ((ObjectNode) state.path("pipelineProgress")).put("elapsedSeconds", Double.MAX_VALUE);
            }
            case "bad-first-start" -> payload.put("codexFirstStartedAt", "not-time");
            case "later-first-start" -> payload.put("codexFirstStartedAt", "2026-10-09T12:30:00Z");
            case "future-start" -> ((ObjectNode) state.path("pipelineProgress")).put("startedAt", NOW.plusSeconds(1).toString());
            default -> throw new IllegalArgumentException(field);
        }
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.payload(job, state, null, NOW)).isInstanceOf(BusinessException.class);
    }

    @Test
    void auditRecordsContainNoPrivateLeaseOrRawSessionPayload() {
        OutlineJob job = fixture();
        ObjectNode state = proof(job).put("workerToken", "private-live-proof-token");
        state.putObject("sessions").put("raw", "private-raw-session");
        JsonNode history = OutlineCodexRetryAccounting.payload(job, state, null, NOW).path(OutlineCodexRetryAccounting.HISTORY);
        assertThat(history.toString()).doesNotContain("historical-private-lease", "private-live-proof-token", "private-raw-session");
        assertThat(history.get(0).path("quiescentProof").path("runId")).isEqualTo(state.path("runId"));
    }

    @Test
    void automaticReviewUsesOnlyTheDurablyBoundRawTerminalState() {
        OutlineJob base = fixture();
        OutlineJob job = changed(base, "needs_review", null, base.payload());
        ((ObjectNode) job.payload().path("codexExecution").path("lastState")).put("status", "needs_review");
        ObjectNode result = OutlineCodexRetryAccounting.automaticPayload(job, NOW);
        assertThat(result.path("codexRuntimeElapsedBeforeSeconds").asDouble()).isEqualTo(801.272);
        assertThat(result.path("codexExecution")).isEqualTo(job.payload().path("codexExecution"));
    }

    @Test
    void automaticReviewDoesNotGuessAnUnaccountedPredecessor() {
        OutlineJob job = withMissingPredecessor();
        assertThatThrownBy(() -> OutlineCodexRetryAccounting.automaticPayload(job, NOW)).isInstanceOf(BusinessException.class);
    }
}
