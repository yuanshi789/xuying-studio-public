package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.LocalDateTime;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class OutlineCodexBudgetPolicyTests {
    private final ObjectMapper mapper = new ObjectMapper();

    @ParameterizedTest
    @CsvSource({"1,3600,120", "20,3600,704", "21,18900,736", "65,58500,2144", "92,82800,3008", "189,86400,6112", "200,86400,6464", "500,86400,16064"})
    void defaultCeilingsCoverTheManifestAndRemainBounded(int episodes, int seconds, int calls) {
        ObjectNode payload = mapper.createObjectNode();
        OutlineCodexBudgetPolicy.configure(payload, episodes, 3600, 120, "auto");
        assertThat(payload.path("codexBudgetPolicy").asText()).isEqualTo(OutlineCodexBudgetPolicy.SCALED);
        assertThat(payload.path("codexBudgetSeconds").asInt()).isEqualTo(seconds);
        assertThat(payload.path("codexMaxModelCalls").asInt()).isEqualTo(calls);
        assertThat(payload.path("codexBudgetEpisodeCount").asInt()).isEqualTo(episodes);
    }

    @ParameterizedTest
    @CsvSource({"7200,120", "3600,121", "86400,500", "86400,16064"})
    void eitherNonDefaultOperatorLimitPreservesTheExactPair(int seconds, int calls) {
        ObjectNode payload = mapper.createObjectNode();
        OutlineCodexBudgetPolicy.configure(payload, 65, seconds, calls, "auto");
        assertThat(payload.path("codexBudgetPolicy").asText()).isEqualTo(OutlineCodexBudgetPolicy.FIXED);
        assertThat(payload.path("codexBudgetSeconds").asInt()).isEqualTo(seconds);
        assertThat(payload.path("codexMaxModelCalls").asInt()).isEqualTo(calls);
    }

    @Test
    void explicitFixedModeCanKeepTheOldPairForALargeJob() {
        ObjectNode payload = mapper.createObjectNode();
        OutlineCodexBudgetPolicy.configure(payload, 65, 3600, 120, "fixed");
        assertThat(payload.path("codexBudgetPolicy").asText()).isEqualTo(OutlineCodexBudgetPolicy.FIXED);
        assertThat(payload.path("codexBudgetSeconds").asInt()).isEqualTo(3600);
        assertThat(payload.path("codexMaxModelCalls").asInt()).isEqualTo(120);
    }

    @Test
    void unstartedLegacyDraftUpgradesOnceWithoutChangingSourcesOrModel() {
        ObjectNode payload = legacy();
        ObjectNode source = payload.deepCopy();
        OutlineCodexBudgetPolicy.upgradeLegacyDraft(job("draft", payload), payload, "auto");
        assertThat(payload.path("codexBudgetSeconds").asInt()).isEqualTo(58500);
        assertThat(payload.path("codexMaxModelCalls").asInt()).isEqualTo(2144);
        assertThat(payload.path("codexBudgetUpgrade").asText()).isEqualTo("unstarted-legacy-defaults-v1");
        assertThat(payload.path("videos")).isEqualTo(source.path("videos"));
        assertThat(payload.path("codexEffort")).isEqualTo(source.path("codexEffort"));
        ObjectNode frozen = payload.deepCopy();
        OutlineCodexBudgetPolicy.upgradeLegacyDraft(job("draft", payload), payload, "auto");
        assertThat(payload).isEqualTo(frozen);
    }

    @ParameterizedTest
    @ValueSource(strings = {"queued", "running", "completed", "failed", "needs_review", "stopped"})
    void previouslyAdmittedJobsNeverUpgradeTheirFrozenBudgets(String status) {
        ObjectNode payload = legacy(), before = payload.deepCopy();
        OutlineCodexBudgetPolicy.upgradeLegacyDraft(job(status, payload), payload, "auto");
        assertThat(payload).isEqualTo(before);
    }

    @ParameterizedTest
    @ValueSource(strings = {"codexBudgetPolicy", "codexExecution", "codexResumeFromRunId", "codexPreviousInputFingerprint"})
    void policyOrExecutionHistoryPreventsLegacyUpgrade(String field) {
        ObjectNode payload = legacy().put(field, "already-recorded"), before = payload.deepCopy();
        OutlineCodexBudgetPolicy.upgradeLegacyDraft(job("draft", payload), payload, "auto");
        assertThat(payload).isEqualTo(before);
    }

    @Test
    void customRevisionEngineAndOperatorModeDoNotQualifyAsLegacyDefaults() {
        for (ObjectNode payload : new ObjectNode[]{legacy().put("codexRevision", 1),
                legacy().put("executionEngine", "other"), legacy().put("codexBudgetSeconds", 7200),
                legacy().put("codexMaxModelCalls", 121), legacy().put("codexBudgetSeconds", "3600")}) {
            ObjectNode before = payload.deepCopy();
            OutlineCodexBudgetPolicy.upgradeLegacyDraft(job("draft", payload), payload, "auto");
            assertThat(payload).isEqualTo(before);
        }
        ObjectNode payload = legacy(), before = payload.deepCopy();
        OutlineCodexBudgetPolicy.upgradeLegacyDraft(job("draft", payload), payload, "fixed");
        assertThat(payload).isEqualTo(before);
    }

    @Test
    void invalidConfigurationFailsBeforeWritingPolicy() {
        ObjectNode payload = mapper.createObjectNode();
        assertThatThrownBy(() -> OutlineCodexBudgetPolicy.configure(payload, 65, 0, 120, "auto")).hasMessageContaining("时间预算");
        assertThatThrownBy(() -> OutlineCodexBudgetPolicy.configure(payload, 65, 3600, 16065, "auto")).hasMessageContaining("模型调用预算");
        assertThatThrownBy(() -> OutlineCodexBudgetPolicy.configure(payload, 65, 3600, 120, "unknown")).hasMessageContaining("预算策略");
        assertThat(payload.isEmpty()).isTrue();
    }

    @Test
    void auditedRuntimeUpgradePreservesTimeSourcesExecutionAndActualCallHistory() {
        ObjectNode payload = oldScaled(189);
        payload.putObject("codexExecution").put("runId", "old-run").put("modelCalls", 500);
        payload.putArray("codexHistory").addObject().put("runId", "older-run").put("modelCalls", 283);
        ObjectNode before = payload.deepCopy();
        assertThat(OutlineCodexBudgetPolicy.upgradeRuntimeBudget(payload)).isTrue();
        assertThat(payload.path("codexBudgetPolicy").asText()).isEqualTo(OutlineCodexBudgetPolicy.SCALED);
        assertThat(payload.path("codexMaxModelCalls").asInt()).isEqualTo(6112);
        assertThat(payload.path("codexBudgetSeconds")).isEqualTo(before.path("codexBudgetSeconds"));
        ObjectNode preserved = payload.deepCopy();
        preserved.set("codexBudgetPolicy", before.path("codexBudgetPolicy"));
        preserved.set("codexMaxModelCalls", before.path("codexMaxModelCalls"));
        preserved.remove("codexBudgetUpgrade");
        assertThat(preserved).isEqualTo(before);
        ObjectNode upgraded = payload.deepCopy();
        assertThat(OutlineCodexBudgetPolicy.upgradeRuntimeBudget(payload)).isFalse();
        assertThat(payload).isEqualTo(upgraded);
    }

    @ParameterizedTest
    @ValueSource(strings = {"operator-fixed-v1", "custom", "stage-envelope-v2", ""})
    void runtimeUpgradeNeverReinterpretsFixedCustomOrCurrentPolicy(String policy) {
        ObjectNode payload = oldScaled(189).put("codexBudgetPolicy", policy), before = payload.deepCopy();
        assertThat(OutlineCodexBudgetPolicy.upgradeRuntimeBudget(payload)).isFalse();
        assertThat(payload).isEqualTo(before);
    }

    @Test
    void oldAutoMarkerAloneCannotAuthorizeRaisingAnAlteredLimit() {
        for (ObjectNode payload : new ObjectNode[]{oldScaled(189).put("codexBudgetEpisodeCount", 188),
                oldScaled(189).put("codexBudgetSeconds", 86000), oldScaled(189).put("codexMaxModelCalls", 499),
                oldScaled(189).put("codexBudgetEpisodeCount", "189"),
                oldScaled(189).put("codexMaxModelCalls", 4294967796L),
                oldScaled(189).put("codexBudgetSeconds", "86400")}) {
            ObjectNode before = payload.deepCopy();
            assertThatThrownBy(() -> OutlineCodexBudgetPolicy.upgradeRuntimeBudget(payload))
                    .hasMessageContaining("未自动增加");
            assertThat(payload).isEqualTo(before);
        }
        ObjectNode duplicate = oldScaled(189);
        duplicate.withArray("expectedEpisodes").set(1, mapper.getNodeFactory().numberNode(1));
        assertThatThrownBy(() -> OutlineCodexBudgetPolicy.upgradeRuntimeBudget(duplicate))
                .hasMessageContaining("未自动增加");
    }

    @ParameterizedTest
    @CsvSource({"1,120", "20,704", "21,736", "65,2144", "92,3008", "189,6112", "500,16064"})
    void allValidLegacyDefaultCeilingsMigrateToManifestCapacity(int episodes, int calls) {
        ObjectNode payload = oldScaled(episodes);
        assertThat(OutlineCodexBudgetPolicy.upgradeRuntimeBudget(payload)).isTrue();
        assertThat(payload.path("codexMaxModelCalls").asInt()).isEqualTo(calls);
    }

    @Test
    void onlyTheLatestBoundMigrationProducesATopLevelProofWithoutChangingInputOrHistory() {
        ObjectNode payload = proofPayload(), request = proofRequest(payload);
        ObjectNode before = payload.deepCopy();
        JsonNode input = request.path("input").deepCopy();
        OutlineCodexBudgetPolicy.copyRuntimeUpgradeProof(payload, request);
        assertThat(payload).isEqualTo(before);
        assertThat(request.path("input")).isEqualTo(input);
        assertThat(request.path("modelCallBudgetUpgrade").size()).isEqualTo(14);
        assertThat(request.path("modelCallBudgetUpgrade").path("sourceModelCalls").asInt()).isEqualTo(500);
        assertThat(request.path("modelCallBudgetUpgrade").path("targetMaxModelCalls").asInt()).isEqualTo(6112);
        assertThat(request.path("modelCallBudgetUpgrade").path("sourceRunId").asText()).isEqualTo("a".repeat(32));
        assertThat(request.path("input").has("modelCallBudgetUpgrade")).isFalse();
    }

    @Test
    void staleMigrationAndLaterNonBudgetUpgradeCannotReplayAnEarlierProof() {
        ObjectNode payload = proofPayload(), request = proofRequest(payload).put("revision", 3);
        request.putObject("modelCallBudgetUpgrade").put("stale", true);
        OutlineCodexBudgetPolicy.copyRuntimeUpgradeProof(payload, request);
        assertThat(request.has("modelCallBudgetUpgrade")).isFalse();
        payload.withArray("codexRuntimeUpgrades").addObject().put("nextRevision", 3);
        OutlineCodexBudgetPolicy.copyRuntimeUpgradeProof(payload, request);
        assertThat(request.has("modelCallBudgetUpgrade")).isFalse();
    }

    @ParameterizedTest
    @ValueSource(strings = {"predecessor", "input-hash", "target-runtime", "source-runtime", "source-count",
            "source-limit", "time", "revision", "fixed", "source-request", "extra-receipt", "episode-count"})
    void aMatchingButInconsistentMigrationCannotProduceAProof(String mutation) {
        ObjectNode payload = proofPayload(), request = proofRequest(payload);
        ObjectNode record = (ObjectNode) payload.path("codexRuntimeUpgrades").get(0);
        ObjectNode source = (ObjectNode) record.path("priorExecution").path("request");
        ObjectNode state = (ObjectNode) record.path("quiescentProof");
        switch (mutation) {
            case "predecessor" -> ((ObjectNode) request.path("input")).put("resumeFromRunId", "b".repeat(32));
            case "input-hash" -> ((ObjectNode) request.path("input")).put("previousInputFingerprint", "e".repeat(64));
            case "target-runtime" -> request.put("expectedRuntimeFingerprint", "e".repeat(64));
            case "source-runtime" -> state.put("runtimeFingerprint", "e".repeat(64));
            case "source-count" -> state.put("modelCalls", 499);
            case "source-limit" -> source.put("maxModelCalls", 499);
            case "time" -> request.put("budgetSeconds", 86399);
            case "revision" -> record.put("priorRevision", 0);
            case "fixed" -> payload.put("codexBudgetPolicy", OutlineCodexBudgetPolicy.FIXED);
            case "source-request" -> source.put("inputFingerprint", "e".repeat(64));
            case "extra-receipt" -> ((ObjectNode) record.path("modelCallBudgetUpgrade")).put("unverified", true);
            case "episode-count" -> payload.put("codexBudgetEpisodeCount", 188);
        }
        ObjectNode before = payload.deepCopy();
        assertThatThrownBy(() -> OutlineCodexBudgetPolicy.copyRuntimeUpgradeProof(payload, request))
                .hasMessageContaining("升级证明");
        assertThat(payload).isEqualTo(before);
        assertThat(request.has("modelCallBudgetUpgrade")).isFalse();
    }

    private ObjectNode proofPayload() {
        ObjectNode payload = oldScaled(189);
        OutlineCodexBudgetPolicy.upgradeRuntimeBudget(payload);
        payload.put("codexRevision", 2);
        payload.putObject("codexNativeVideoProfile").put("runtimeFingerprint", "d".repeat(64));
        ObjectNode record = payload.putArray("codexRuntimeUpgrades").addObject()
                .put("priorRevision", 1).put("nextRevision", 2).put("priorRunId", "a".repeat(32))
                .put("priorInputFingerprint", "b".repeat(64))
                .put("fromRuntimeFingerprint", "c".repeat(64)).put("toRuntimeFingerprint", "d".repeat(64));
        record.putObject("modelCallBudgetUpgrade").put("fromPolicy", OutlineCodexBudgetPolicy.LEGACY_SCALED)
                .put("toPolicy", OutlineCodexBudgetPolicy.SCALED).put("priorLimit", 500)
                .put("priorModelCalls", 500).put("nextLimit", 6112);
        record.putObject("priorExecution").putObject("request").put("jobId", "fixture")
                .put("revision", 1).put("inputFingerprint", "b".repeat(64))
                .put("expectedRuntimeFingerprint", "c".repeat(64)).put("maxModelCalls", 500)
                .put("budgetSeconds", 86400);
        record.putObject("quiescentProof").put("runId", "a".repeat(32)).put("revision", 1)
                .put("inputFingerprint", "b".repeat(64)).put("runtimeFingerprint", "c".repeat(64))
                .put("maxModelCalls", 500).put("modelCalls", 500).put("budgetSeconds", 86400);
        return payload;
    }

    private ObjectNode proofRequest(ObjectNode payload) {
        ObjectNode request = mapper.createObjectNode().put("jobId", "fixture").put("revision", 2)
                .put("expectedRuntimeFingerprint", "d".repeat(64)).put("maxModelCalls", 6112)
                .put("budgetSeconds", 86400);
        request.putObject("input").put("resumeFromRunId", "a".repeat(32))
                .put("previousInputFingerprint", "b".repeat(64))
                .set("expectedEpisodes", payload.path("expectedEpisodes").deepCopy());
        return request;
    }

    private ObjectNode oldScaled(int episodes) {
        ObjectNode payload = legacy().put("codexBudgetPolicy", OutlineCodexBudgetPolicy.LEGACY_SCALED)
                .put("codexBudgetEpisodeCount", episodes)
                .put("codexBudgetSeconds", episodes <= 20 ? 3600 : Math.min(86400, episodes * 900))
                .put("codexMaxModelCalls", episodes <= 20 ? 120 : Math.min(500, Math.max(120, episodes * 5 + 40)));
        payload.set("expectedEpisodes", mapper.valueToTree(IntStream.rangeClosed(1, episodes).boxed().toList()));
        return payload;
    }

    private ObjectNode legacy() {
        ObjectNode payload = mapper.createObjectNode().put("executionEngine", "codex-v1")
                .put("codexBudgetSeconds", 3600).put("codexMaxModelCalls", 120)
                .put("codexRevision", 0).put("codexEffort", "high");
        payload.set("expectedEpisodes", mapper.valueToTree(IntStream.rangeClosed(1, 65).boxed().toList()));
        payload.putObject("videos").putObject("1").put("path", "job/retained.mp4");
        return payload;
    }

    private OutlineJob job(String status, ObjectNode payload) {
        return new OutlineJob("job", 11, 7, "original", status, "", null, null, 3L,
                payload, null, null, null, null, LocalDateTime.now());
    }
}
