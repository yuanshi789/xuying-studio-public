package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Supplier;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;

class OutlineEpisodeReviewCheckpointsTests {
    @TempDir Path directory;
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private OutlineWorkflowFiles files;
    private OutlineEpisodeReviewCheckpoints checkpoints;

    @BeforeEach
    void setup() {
        files = new OutlineWorkflowFiles(mapper, directory.toString());
        checkpoints = new OutlineEpisodeReviewCheckpoints(files, store, new OutlineWorkflowDocuments());
        doAnswer(call -> { call.getArgument(1, Runnable.class).run(); return null; })
                .when(store).saveMediaCheckpoint(any(), any());
    }

    @Test
    void sameSeedEvidenceKeyAndRevisionRestoreActualOutcomeWithoutOpeningAnotherReview() {
        ObjectNode seed = draft(), material = material();
        ObjectNode reviewed = seed.deepCopy();
        ((ObjectNode) reviewed.path("episodes").get(0)).put("content", "已修正" + "文".repeat(497));
        ObjectNode factual = factual().put("reviewMarker", "实际审过修正后正文");
        AtomicInteger calls = new AtomicInteger();
        Supplier<OutlineWorkflowQuality.ReviewOutcome> operation = () -> {
            calls.incrementAndGet();
            return new OutlineWorkflowQuality.ReviewOutcome(reviewed, factual);
        };

        var initial = checkpoints.review(job(0), "original-18", seed, material, operation);
        ((ObjectNode) initial.draft()).put("title", "调用方修改");
        var restored = checkpoints.review(job(0), "original-18", seed, material, operation);

        assertThat(calls).hasValue(1);
        assertThat(restored.draft()).isEqualTo(reviewed);
        assertThat(restored.factualReview()).isEqualTo(factual);
        assertThat(restored.factualReview().path("reviewMarker").asText()).isEqualTo("实际审过修正后正文");
        assertThat(seed.path("episodes").get(0).path("content").asText()).isEqualTo("文".repeat(500));
    }

    @Test
    void changedSeedEvidenceReviewKeyOrUserRevisionCannotReuseAnUnrelatedReview() {
        ObjectNode seed = draft(), material = material();
        AtomicInteger calls = new AtomicInteger();
        Supplier<OutlineWorkflowQuality.ReviewOutcome> operation = () -> {
            calls.incrementAndGet();
            return new OutlineWorkflowQuality.ReviewOutcome(seed, factual());
        };
        checkpoints.review(job(0), "key", seed, material, operation);
        ObjectNode differentSeed = seed.deepCopy();
        ((ObjectNode) differentSeed.path("episodes").get(0)).put("content", "不同稿" + "文".repeat(497));
        checkpoints.review(job(0), "key", differentSeed, material, operation);
        ObjectNode differentMaterial = material.deepCopy();
        differentMaterial.withArray("subtitles").addObject().put("text", "补充字幕原文");
        checkpoints.review(job(0), "key", seed, differentMaterial, operation);
        checkpoints.review(job(0), "context-changed-key", seed, material, operation);
        checkpoints.review(job(1), "key", seed, material, operation);
        checkpoints.review(job(0), "key", seed, material, operation);

        assertThat(calls).hasValue(5);
    }

    @ParameterizedTest
    @ValueSource(strings = {"identity", "material", "integrity", "draft", "factualReview"})
    void tamperedCheckpointIsRejectedAndRetainedWithoutCallingTheReviewerAgain(String field) throws Exception {
        ObjectNode seed = draft(), material = material();
        AtomicInteger calls = new AtomicInteger();
        Supplier<OutlineWorkflowQuality.ReviewOutcome> operation = () -> {
            calls.incrementAndGet();
            return new OutlineWorkflowQuality.ReviewOutcome(seed, factual());
        };
        checkpoints.review(job(0), "key", seed, material, operation);
        Path path;
        try (var paths = Files.list(directory.resolve("job"))) { path = paths.findFirst().orElseThrow(); }
        ObjectNode saved = (ObjectNode) mapper.readTree(path.toFile());
        ObjectNode receipt = (ObjectNode) saved.path("receipt");
        switch (field) {
            case "identity" -> ((ObjectNode) saved.path("identity")).put("seed", "其他稿件");
            case "material" -> receipt.put("material", "其他集材料");
            case "integrity" -> receipt.put("integrity", "损坏");
            case "draft" -> ((ObjectNode) receipt.path("draft").path("episodes").get(0)).put("content", "篡改正文");
            case "factualReview" -> ((ObjectNode) receipt.path("factualReview")).put("episode", 19);
            default -> throw new AssertionError(field);
        }
        mapper.writeValue(path.toFile(), saved);
        byte[] before = Files.readAllBytes(path);

        assertThatThrownBy(() -> checkpoints.review(job(0), "key", seed, material, operation))
                .isInstanceOf(BusinessException.class).hasMessageContaining("凭据");

        assertThat(calls).hasValue(1);
        assertThat(Files.readAllBytes(path)).isEqualTo(before);
    }

    @Test
    void restoringCompletedDraftBindsAllBodyAndWarningsToEvidenceButAllowsWriterMetadata() {
        ObjectNode seed = draft(), material = material();
        ObjectNode receipt = OutlineEpisodeReviewCheckpoints.receipt(new OutlineWorkflowQuality.ReviewOutcome(seed, factual()), material);
        ObjectNode completed = seed.deepCopy().put("originalCheckpoint", "written-key")
                .put("dependencyFingerprint", "written-dependencies").put("generationCheckpoint", "generation-key")
                .put("verifiedStateFingerprint", "verified-state");

        assertThat(checkpoints.restored(receipt, completed, material).draft()).isEqualTo(completed);

        ObjectNode changedBody = completed.deepCopy();
        ((ObjectNode) changedBody.path("episodes").get(0)).put("summary", "正文已变");
        assertThatThrownBy(() -> checkpoints.restored(receipt, changedBody, material)).isInstanceOf(BusinessException.class);
        ObjectNode changedWarnings = completed.deepCopy();
        changedWarnings.withArray("qualityWarnings").add("新告警");
        assertThatThrownBy(() -> checkpoints.restored(receipt, changedWarnings, material)).isInstanceOf(BusinessException.class);
        ObjectNode changedMaterial = material.deepCopy();
        changedMaterial.putObject("previousContext").put("beforeEpisode", 18).putArray("recentSummaries")
                .addObject().put("sourceEpisode", 17).put("summary", "新核实前情");
        assertThatThrownBy(() -> checkpoints.restored(receipt, completed, changedMaterial)).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"episode", "grounding"})
    void structurallyInvalidOrUngroundedActualReviewCannotCreateAReceipt(String defect) {
        ObjectNode review = factual();
        if (defect.equals("episode")) review.put("episode", 19);
        else review.withArray("issues").addObject().put("field", "content").put("code", "contradiction")
                .put("draftQuote", "这句话不在当前稿件里").put("detail", "必须定位当前原句").put("evidence", "当前字幕");

        assertThatThrownBy(() -> checkpoints.review(job(0), "key", draft(), material(),
                () -> new OutlineWorkflowQuality.ReviewOutcome(draft(), review))).isInstanceOf(BusinessException.class);

        assertThat(Files.exists(directory.resolve("job"))).isFalse();
    }

    @Test
    void failedReviewerDoesNotCreateASuccessReceiptAndCanResumeTheSameInput() {
        BusinessException failure = new BusinessException(502, "模型暂时不可用");
        assertThatThrownBy(() -> checkpoints.review(job(0), "key", draft(), material(), () -> { throw failure; }))
                .isSameAs(failure);
        assertThat(Files.exists(directory.resolve("job"))).isFalse();

        var recovered = checkpoints.review(job(0), "key", draft(), material(),
                () -> new OutlineWorkflowQuality.ReviewOutcome(draft(), factual()));

        assertThat(recovered.factualReview()).isEqualTo(factual());
    }

    private ObjectNode draft() {
        ObjectNode value = OutlineEpisodeResultsTests.draft(18, "当前集", false);
        value.remove("originalCheckpoint");
        return value;
    }

    private ObjectNode material() {
        ObjectNode value = mapper.createObjectNode().put("episode", 18);
        value.putArray("subtitles");
        ObjectNode evidence = value.putArray("evidence").addObject().put("kind", "evidence").put("episode", 18).put("chunkIndex", 1);
        evidence.putArray("facts").addObject().put("timestampSeconds", 0).put("type", "action").put("description", "当前集行动");
        evidence.putArray("identities"); evidence.putArray("notes");
        value.set("previousContext", OutlineWorkflowContinuity.context(List.of(), 18));
        return value;
    }

    private ObjectNode factual() {
        ObjectNode value = mapper.createObjectNode().put("kind", "quality_review").put("episode", 18);
        value.putArray("issues");
        return value;
    }

    private OutlineJob job(int revision) {
        ObjectNode payload = mapper.createObjectNode().put("lengthRevision", revision);
        return new OutlineJob("job", 11, 7, "original", "running", "", null, null, 3L,
                payload, null, null, null, "lease", LocalDateTime.now());
    }
}
