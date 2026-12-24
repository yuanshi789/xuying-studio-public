package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;
import org.mockito.Spy;
import org.springframework.test.util.ReflectionTestUtils;

import java.time.LocalDateTime;
import java.util.List;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.AdditionalAnswers.returnsArgAt;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineWholeEpisodeDeliveryGateTests {
    @Spy private ObjectMapper mapper = new ObjectMapper();
    @Spy private OutlineWorkflowDocuments documents = new OutlineWorkflowDocuments();
    @Mock private OutlineWorkflowStore store;
    @Mock private OutlineWorkflowFiles files;
    @Mock private OutlineWorkflowModelRunner models;
    @Mock private OutlineWorkflowQuality quality;
    @Mock private OutlineWorkbookProcessor workbooks;
    @Mock private MediaStorageService storage;
    @Mock private ProjectService projects;
    @Mock private OutlineWholeEpisodeWorkflow whole;
    @InjectMocks private OutlineWorkflowWorker worker;
    private AutoCloseable mocks;

    @BeforeEach
    void setup() {
        mocks = MockitoAnnotations.openMocks(this);
        ReflectionTestUtils.setField(worker, "wholeEpisodes", whole);
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        when(models.configurationFingerprint(any())).thenReturn("configuration");
        when(quality.reviewCore(any(), anyString(), any(), any())).thenAnswer(returnsArgAt(2));
    }

    @AfterEach
    void close() throws Exception { worker.close(); mocks.close(); }

    @Test
    void insufficientSingleEpisodeStaysVisibleAndDoesNotGenerateCoreOrExport() throws Exception {
        OutlineJob job = job(List.of(1), "/old-result.xlsx");
        ObjectNode part = part(1);
        ((ObjectNode) part.path("episodes").get(0)).put("content", "文".repeat(359));
        part.withArray("qualityWarnings").add("人物归属待核");
        ((ObjectNode) part.path("wholeReviewReceipt")).put("passed", false);
        JsonNode before = part.deepCopy();
        prepare(job, List.of(part));

        worker.execute(job);

        JsonNode result = pending(job);
        assertThat(result.path("episodes")).isEqualTo(before.path("episodes"));
        assertThat(result.path("events")).isEmpty();
        assertThat(result.path("characters")).isEmpty();
        assertThat(result.path("wholeEpisodeReceipts").path("1")).isEqualTo(before.path("wholeReviewReceipt"));
        assertThat(result.path("wholeEpisodeDeliveryChecks").path("1").path("passed").asBoolean()).isFalse();
        assertThat(result.path("qualityWarnings").toString()).contains("第1集", "359字", "450–550字", "人物归属待核");
        assertThat(result.path("previousFileUrls").get(0).asText()).isEqualTo("/old-result.xlsx");
        assertThat(part).isEqualTo(before);
        verifyNoInteractions(workbooks, storage, quality, files);
        verify(models, never()).run(any(), anyString(), anyString(), anyList(), any(), any());
        verify(models).releaseConfiguration(job, "configuration");
    }

    @Test
    void oneFailedEpisodeBlocksAllCoreConsolidationButKeepsEveryEpisodeAndItsCheck() throws Exception {
        OutlineJob job = job(List.of(1, 2), null);
        ObjectNode first = part(1), second = part(2);
        second.withArray("qualityWarnings").add("回忆被写成当前发生");
        prepare(job, List.of(first, second));

        worker.execute(job);

        JsonNode result = pending(job);
        assertThat(result.path("episodes")).hasSize(2);
        assertThat(result.path("wholeEpisodeReceipts").size()).isEqualTo(2);
        assertThat(result.path("wholeEpisodeDeliveryChecks").path("1").path("passed").asBoolean()).isTrue();
        assertThat(result.path("wholeEpisodeDeliveryChecks").path("2").path("passed").asBoolean()).isFalse();
        assertThat(result.path("qualityWarnings").toString()).contains("第2集", "回忆被写成当前发生");
        verifyNoInteractions(workbooks, storage, quality, files);
        verify(models, never()).run(any(), anyString(), anyString(), anyList(), any(), any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"short", "changed-draft", "configuration", "review-not-passed", "no-independent-review",
            "identity-hash", "identity-draft-hash", "last-review-not-passed", "last-review-hash", "narrative-missing",
            "narrative-rejected", "narrative-wrong-quote", "length-receipt", "warnings-missing"})
    void aBooleanPassedCannotBypassActualLengthOrCertificateChecks(String corruption) {
        ObjectNode part = part(3);
        ObjectNode receipt = (ObjectNode) part.path("wholeReviewReceipt");
        switch (corruption) {
            case "short" -> ((ObjectNode) part.path("episodes").get(0)).put("content", "文".repeat(359));
            case "changed-draft" -> ((ObjectNode) part.path("episodes").get(0)).put("synopsis", "改".repeat(200));
            case "configuration" -> receipt.put("configuration", "other");
            case "review-not-passed" -> receipt.put("passed", false);
            case "no-independent-review" -> receipt.put("independentRawMaterialReview", false);
            case "identity-hash" -> ((ObjectNode) receipt.path("identities")).put("decisionsSha256", "a".repeat(64));
            case "identity-draft-hash" -> ((ObjectNode) receipt.path("identities")).put("draftSha256", "a".repeat(64));
            case "last-review-not-passed" -> ((ObjectNode) receipt.path("stages").get(0)).put("passed", false);
            case "last-review-hash" -> ((ObjectNode) receipt.path("stages").get(0)).put("reviewSha256", "a".repeat(64));
            case "narrative-missing" -> receipt.remove("narrativeChecks");
            case "narrative-rejected" -> ((ObjectNode) receipt.path("narrativeChecks").get(0)).put("status", "needs_revision");
            case "narrative-wrong-quote" -> ((ObjectNode) receipt.path("narrativeChecks").get(0)).put("draftQuote", "非当前稿原句");
            case "length-receipt" -> ((ObjectNode) receipt.path("lengthChecks").path("content")).put("count", 499);
            case "warnings-missing" -> part.remove("qualityWarnings");
            default -> throw new AssertionError(corruption);
        }
        var assessment = OutlineWholeEpisodeDeliveryGate.inspect(List.of(part), List.of(3), 10, "configuration");
        assertThat(assessment.passed()).isFalse();
        assertThat(assessment.warnings()).allMatch(warning -> warning.startsWith("第3集"));
    }

    @Test
    void missingAndDuplicateEpisodeCannotReachConsolidation() {
        var missing = OutlineWholeEpisodeDeliveryGate.inspect(List.of(part(1)), List.of(1, 2), 10, "configuration");
        assertThat(missing.warnings()).contains("第2集尚无可核对的完整分集稿");
        var duplicate = OutlineWholeEpisodeDeliveryGate.inspect(List.of(part(1), part(1)), List.of(1), 10, "configuration");
        assertThat(duplicate.passed()).isFalse();
        assertThat(duplicate.warnings()).anyMatch(value -> value.contains("重复"));
    }

    @Test
    void matchingPersistedReceiptsAndConfiguredToleranceAreAccepted() throws Exception {
        ObjectNode part = part(1);
        JsonNode persisted = mapper.readTree(part.toString());
        assertThat(OutlineWholeEpisodeDeliveryGate.inspect(List.of(persisted), List.of(1), 10, "configuration").passed()).isTrue();
        assertThat(OutlineWholeEpisodeDeliveryGate.inspect(List.of(persisted), List.of(1), 5, "configuration").passed()).isFalse();
    }

    @Test
    void fullyCoveredAttributionChecksAreAcceptedAndPersistWithoutLosingBinding() throws Exception {
        ObjectNode part = withUnderstanding(part(1));
        assertThat(OutlineWholeEpisodeDeliveryGate.inspect(List.of(part), List.of(1), 10, "configuration").passed()).isTrue();
        assertThat(OutlineWholeEpisodeDeliveryGate.inspect(List.of(mapper.readTree(part.toString())),
                List.of(1), 10, "configuration").passed()).isTrue();
    }

    @ParameterizedTest
    @ValueSource(strings = {"valid", "missing-check", "false-omission", "false-facts", "missing-original", "changed-critical-impact"})
    void persistedScopedAttributionIsCheckedEvenWhenAllHashesAreRecomputed(String corruption) {
        ObjectNode part = withUnderstanding(part(1));
        ObjectNode receipt = (ObjectNode) part.path("wholeReviewReceipt");
        ObjectNode understanding = OutlineWholeEpisodeAttributionScopeTests.scopedUnderstanding();
        receipt.set("understanding", understanding);
        ArrayNode checks = receipt.putArray("understandingChecks");
        for (JsonNode unit : understanding.path("units")) {
            ObjectNode check = checks.addObject().put("unitId", unit.path("id").asInt()).put("status", "supported")
                    .put("evidence", "独立原片复审依据").put("issueIndex", -1);
            if (unit.path("id").asInt() == 2) check.putObject("scopeCheck").put("omissionIsNonessential", true)
                    .put("retainedFactsSupported", true).put("evidence", "原片支持取舍后的全部必要发展");
        }
        ObjectNode scoped = (ObjectNode) checks.get(1);
        switch (corruption) {
            case "missing-check" -> scoped.remove("scopeCheck");
            case "false-omission" -> ((ObjectNode) scoped.path("scopeCheck")).put("omissionIsNonessential", false);
            case "false-facts" -> ((ObjectNode) scoped.path("scopeCheck")).put("retainedFactsSupported", false);
            case "missing-original" -> ((ObjectNode) understanding.path("attributionScopeDecisions").get(0)).remove("originalUnit");
            case "changed-critical-impact" -> ((ObjectNode) understanding.path("attributionScopeDecisions").get(0).path("criticalImpact")).put("causality", true);
            default -> { }
        }
        receipt.put("understandingSha256", hash(understanding)).put("understandingChecksSha256", hash(checks));
        ((ObjectNode) receipt.path("stages").get(0)).put("understandingSha256", hash(understanding)).put("understandingChecksSha256", hash(checks));
        assertThat(OutlineWholeEpisodeDeliveryGate.inspect(List.of(part), List.of(1), 10, "configuration").passed()).isEqualTo(corruption.equals("valid"));
    }

    @ParameterizedTest
    @ValueSource(strings = {"evidence-request", "uncertain-unit", "missing-requests"})
    void unresolvedPrewritingAttributionCannotBeCertifiedByUpdatingHashes(String corruption) {
        ObjectNode part = withUnderstanding(part(1));
        ObjectNode receipt = (ObjectNode) part.path("wholeReviewReceipt");
        ObjectNode understanding = (ObjectNode) receipt.path("understanding");
        if (corruption.equals("evidence-request")) understanding.withArray("evidenceRequests").addObject()
                .put("unitId", 1).put("kind", "frames").put("startSeconds", 0).put("endSeconds", 1).put("question", "确认谁拒绝谁");
        else if (corruption.equals("uncertain-unit")) ((ObjectNode) understanding.path("units").get(0)).put("status", "uncertain");
        else understanding.remove("evidenceRequests");
        receipt.put("understandingSha256", hash(understanding));
        ((ObjectNode) receipt.path("stages").get(0)).put("understandingSha256", hash(understanding));
        assertThat(OutlineWholeEpisodeDeliveryGate.inspect(List.of(part), List.of(1), 10, "configuration").passed()).isFalse();
    }

    @ParameterizedTest
    @ValueSource(strings = {"missing-check", "duplicate-check", "wrong-unit", "needs-revision", "issue-index",
            "empty-evidence", "changed-development", "changed-check-evidence", "missing-understanding",
            "missing-checks", "wrong-protocol", "wrong-episode", "missing-stage-hash", "changed-stage-hash",
            "changed-draft", "policy-only"})
    void newAttributionProtocolCannotPassWithOmissionsUnresolvedUnitsOrStaleHashes(String corruption) {
        ObjectNode part = withUnderstanding(part(1));
        ObjectNode receipt = (ObjectNode) part.path("wholeReviewReceipt");
        ArrayNode checks = (ArrayNode) receipt.path("understandingChecks");
        ObjectNode first = (ObjectNode) checks.get(0);
        switch (corruption) {
            case "missing-check" -> checks.remove(1);
            case "duplicate-check" -> ((ObjectNode) checks.get(1)).put("unitId", 1);
            case "wrong-unit" -> first.put("unitId", 3);
            case "needs-revision" -> first.put("status", "needs_revision").put("issueIndex", 0);
            case "issue-index" -> first.put("issueIndex", 0);
            case "empty-evidence" -> first.put("evidence", "");
            case "changed-development" -> ((ObjectNode) receipt.path("understanding").path("units").get(0)).put("development", "回忆被篡改为当前行动");
            case "changed-check-evidence" -> first.put("evidence", "已不是独审原句");
            case "missing-understanding" -> receipt.remove("understanding");
            case "missing-checks" -> receipt.remove("understandingChecks");
            case "wrong-protocol" -> ((ObjectNode) receipt.path("understanding")).put("protocol", "unknown");
            case "wrong-episode" -> ((ObjectNode) receipt.path("understanding")).put("episode", 2);
            case "missing-stage-hash" -> ((ObjectNode) receipt.path("stages").get(0)).remove("understandingSha256");
            case "changed-stage-hash" -> ((ObjectNode) receipt.path("stages").get(0)).put("understandingChecksSha256", "e".repeat(64));
            case "changed-draft" -> ((ObjectNode) part.path("episodes").get(0)).put("content", "改".repeat(500));
            case "policy-only" -> receipt.remove(List.of("understanding", "understandingChecks", "understandingSha256", "understandingChecksSha256"));
            default -> throw new AssertionError(corruption);
        }
        var assessment = OutlineWholeEpisodeDeliveryGate.inspect(List.of(part), List.of(1), 10, "configuration");
        assertThat(assessment.passed()).isFalse();
        if (!corruption.equals("changed-draft")) assertThat(assessment.warnings()).anyMatch(value -> value.contains("旁白和回忆归属"));
    }

    @Test
    void fullyVerifiedSingleEpisodeExportsNormally() throws Exception {
        OutlineJob job = job(List.of(1), null);
        prepare(job, List.of(part(1)));
        when(files.read("template.xlsx")).thenReturn(new byte[] {1});
        when(workbooks.export(any(), any())).thenReturn(new byte[] {2});
        when(storage.storeBytes(any(), anyString(), eq("xlsx"))).thenReturn("/new.xlsx");

        worker.execute(job);

        ArgumentCaptor<JsonNode> saved = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).finish(eq(job), eq("completed"), isNull(), saved.capture(), isNull(), eq("/new.xlsx"));
        assertThat(saved.getValue().path("events")).hasSize(1);
        assertThat(saved.getValue().path("wholeEpisodeDeliveryChecks").path("1").path("passed").asBoolean()).isTrue();
        verify(workbooks).export(any(), any());
        verify(models, never()).run(any(), anyString(), anyString(), anyList(), any(), any());
    }

    @Test
    void fullyVerifiedEpisodesConsolidateBeforeExport() throws Exception {
        OutlineJob job = job(List.of(1, 2), null);
        prepare(job, List.of(part(1), part(2)));
        stubCore();
        when(files.read("template.xlsx")).thenReturn(new byte[] {1});
        when(workbooks.export(any(), any())).thenReturn(new byte[] {2});
        when(storage.storeBytes(any(), anyString(), eq("xlsx"))).thenReturn("/new.xlsx");

        worker.execute(job);

        verify(models).run(eq(job), anyString(), anyString(), anyList(), any(), any());
        verify(quality).reviewCore(eq(job), anyString(), any(), any());
        verify(store).finish(eq(job), eq("completed"), isNull(), any(), isNull(), eq("/new.xlsx"));
    }

    @Test
    void aNewCoreReviewIssueAlsoBlocksExcelDeliveryWithoutRewritingAcceptedEpisodes() throws Exception {
        OutlineJob job = job(List.of(1, 2), null);
        List<JsonNode> parts = List.of(part(1), part(2));
        prepare(job, parts);
        stubCore();
        when(quality.reviewCore(any(), anyString(), any(), any())).thenAnswer(invocation -> {
            ObjectNode result = invocation.getArgument(2, JsonNode.class).deepCopy();
            result.withArray("qualityWarnings").add("人物小传把回忆误作结局");
            return result;
        });

        worker.execute(job);

        JsonNode result = pending(job);
        assertThat(result.path("deliveryStage").asText()).isEqualTo("core-review");
        assertThat(result.path("episodes").get(1)).isEqualTo(parts.get(1).path("episodes").get(0));
        assertThat(result.path("wholeEpisodeDeliveryChecks").path("2").path("passed").asBoolean()).isTrue();
        verifyNoInteractions(workbooks, storage, files);
    }

    private void stubCore() {
        when(models.run(any(), anyString(), anyString(), anyList(), any(), any())).thenAnswer(invocation -> {
            ObjectNode response = part(1).put("kind", "consolidation");
            ((ObjectNode) response.path("events").get(0)).put("episodes", "第1集、第2集");
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            return validator.apply(response);
        });
    }

    private void prepare(OutlineJob job, List<JsonNode> parts) throws Exception {
        when(store.get(job.id())).thenReturn(job);
        when(whole.extract(eq(job), anyList(), eq(10), eq("configuration"))).thenReturn(parts);
    }

    private JsonNode pending(OutlineJob job) {
        ArgumentCaptor<JsonNode> saved = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).finish(eq(job), eq("needs_review"), anyString(), saved.capture(), isNull(), isNull());
        return saved.getValue();
    }

    private OutlineJob job(List<Integer> episodes, String previousFileUrl) {
        ObjectNode payload = mapper.createObjectNode().put("title", "合成测试剧").put("tolerancePercent", 10)
                .put("template", "template.xlsx").put("executionMode", "whole-episode-v1")
                .put("materialStrategy", "subtitle-first-native-v1");
        payload.set("expectedEpisodes", mapper.valueToTree(episodes));
        return new OutlineJob("job", 11, 7, "original", "running", "", null, null, 3L,
                payload, null, null, previousFileUrl, "lease", LocalDateTime.now());
    }

    private ObjectNode part(int episode) {
        ObjectNode part = mapper.createObjectNode().put("kind", "original").put("title", "合成测试剧");
        part.putArray("episodes").addObject().put("episode", episode).put("summary", "简".repeat(50))
                .put("synopsis", "梗".repeat(200)).put("content", "文".repeat(500));
        part.putArray("events").addObject().put("id", 1).put("event", "合成事件").put("episodes", "第" + episode + "集")
                .put("characters", "男子").put("description", "合成经过").put("result", "合成结果");
        part.putArray("characters").addObject().put("id", 1).put("name", "男子").put("identity", "合成角色")
                .put("traits", "合成特征").put("arc", "合成变化").put("outcome", "合成状态");
        part.putArray("notes");
        String draftHash = hash(part), sourceHash = "b".repeat(64);
        ObjectNode identity = mapper.createObjectNode().put("version", OutlineWholeEpisodeIdentities.VERSION).put("episode", episode)
                .put("sourceSha256", sourceHash).put("sourceDraftSha256", draftHash).put("candidateSha256", "c".repeat(64))
                .put("correctionBlocked", false);
        identity.putArray("frames");
        ObjectNode reading = identity.putObject("reading"); reading.putArray("readings");
        identity.put("readingSha256", hash(reading));
        ArrayNode decisions = identity.putArray("decisions");
        ObjectNode decision = decisions.addObject().put("characterId", 1).put("candidateName", "男子").put("sourceType", "role")
                .put("roleName", "男子").put("status", "role-only").put("canonicalName", "男子");
        decision.put("evidenceId", hash(decision)); identity.put("decisionsSha256", hash(decisions));
        ObjectNode certified = OutlineWholeEpisodeIdentities.certifiedReceipt(part, identity);
        part.putArray("qualityWarnings");
        ObjectNode receipt = part.putObject("wholeReviewReceipt").put("version", OutlineWholeEpisodeContract.VERSION)
                .put("episode", episode).put("sourceSha256", sourceHash).put("configuration", "configuration")
                .put("draftSha256", draftHash).put("reviewSha256", "d".repeat(64)).put("passed", true)
                .put("independentRawMaterialReview", true).put("narrativeProtocol", OutlineWholeEpisodeNarrativeReview.VERSION);
        receipt.set("identities", certified);
        receipt.set("lengthChecks", OutlineWholeEpisodeContract.lengths(part, 10));
        receipt.putArray("stages").addObject().put("passed", true).put("draftSha256", draftHash).put("reviewSha256", "d".repeat(64));
        ArrayNode checks = receipt.putArray("narrativeChecks");
        for (String field : List.of("summary", "synopsis", "content")) checks.addObject().put("field", field).put("status", "supported")
                .put("draftQuote", part.path("episodes").get(0).path(field).asText()).put("evidence", "合成原片支持该因果链");
        return part;
    }

    private ObjectNode withUnderstanding(ObjectNode part) {
        ObjectNode receipt = (ObjectNode) part.path("wholeReviewReceipt");
        receipt.put("understandingPolicy", OutlineWholeEpisodeUnderstanding.VERSION);
        ObjectNode understanding = receipt.putObject("understanding").put("protocol", OutlineWholeEpisodeUnderstanding.VERSION)
                .put("episode", part.path("episodes").get(0).path("episode").asInt());
        understanding.putArray("evidenceRequests");
        understanding.putArray("attributionScopeDecisions");
        ArrayNode units = understanding.putArray("units"), checks = receipt.putArray("understandingChecks");
        for (int id : List.of(1, 2)) {
            units.addObject().put("id", id).put("status", "supported").put("development", "合成剧情发展" + id);
            checks.addObject().put("unitId", id).put("status", "supported").put("evidence", "原片支持对应人物及言语时间归属").put("issueIndex", -1);
        }
        receipt.put("understandingSha256", hash(understanding)).put("understandingChecksSha256", hash(checks));
        ((ObjectNode) receipt.path("stages").get(0)).put("understandingSha256", hash(understanding)).put("understandingChecksSha256", hash(checks));
        return part;
    }

    private String hash(JsonNode value) { return OutlineWorkflowCheckpoints.fingerprint(value.toString()); }
}
