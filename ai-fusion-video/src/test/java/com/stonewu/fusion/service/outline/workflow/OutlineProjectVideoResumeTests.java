package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.test.util.ReflectionTestUtils;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class OutlineProjectVideoResumeTests {
    private static final String INPUT = "project-video-extract-1-" + "a".repeat(32);
    private static final String CONFIG = "b".repeat(64);
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineWorkflowDocuments documents = new OutlineWorkflowDocuments();

    private ObjectNode draft() {
        var result = mapper.createObjectNode().put("kind", "original").put("title", "灯塔");
        result.putArray("episodes").addObject().put("episode", 1)
                .put("summary", "灯塔熄灭" + "雨".repeat(46))
                .put("synopsis", "海".repeat(200)).put("content", "夜".repeat(500));
        result.putArray("events");
        result.putArray("characters");
        result.putArray("notes").add("分集备注");
        return result;
    }

    private ObjectNode receipt() {
        var repair = mapper.createObjectNode().put("kind", "quality_repair").put("episode", 1);
        repair.putArray("notes");
        repair.putObject("fields").putArray("summary").addObject().putArray("edits").addObject()
                .put("op", "replace").put("issue", 0).put("old", "熄灭").put("text", "亮起");
        var review = mapper.createObjectNode().put("kind", "quality_review").put("episode", 1);
        review.putArray("issues").addObject().put("field", "summary").put("code", "contradiction")
                .put("draftQuote", "灯塔熄灭").put("detail", "状态写反").put("evidence", "灯塔亮起");
        return (ObjectNode) OutlineQualityTextEdits.checkpoint(repair, 1, draft(), review, Set.of("summary"), 10);
    }

    private OutlineJob rejected(JsonNode after) {
        ObjectNode part = (ObjectNode) documents.validateResult(after, List.of(1), "original");
        part.putArray("qualityWarnings").add("第1集仍有疑问");
        part.putArray("qualityIssues").addObject().put("episode", 1).put("field", "content")
                .put("warningText", "第1集仍有疑问");
        ObjectNode result = part.deepCopy().put("rejectedReviewRevision", 2)
                .put("projectVideoEngine", OutlineProjectVideoExtraction.ENGINE).put("reviewConfiguration", CONFIG)
                .put("qualityRules", OutlineWorkflowQuality.REVIEW_RULES_VERSION)
                .put("rulesVersion", OutlineWorkflowCheckpoints.ORIGINAL_RULES_VERSION).put("wordTolerancePercent", 10);
        result.putObject("originalCheckpoints").put("1", OutlineCodexHashes.json(part));
        result.withArray("qualityIssues").addObject().put("episode", 2).put("warningText", "第2集仍有疑问");
        result.withArray("qualityWarnings").add("第2集仍有疑问");
        result.withArray("events").addObject().put("event", "全剧事件");
        result.withArray("characters").addObject().put("name", "其他集人物");
        var payload = mapper.createObjectNode().put("executionEngine", OutlineProjectVideoExtraction.ENGINE)
                .put("projectVideoVersion", OutlineProjectVideoExtraction.FRAME_VERSION)
                .put("lengthRevision", 3).put("title", "灯塔").put("tolerancePercent", 10);
        when(store.step("job", INPUT)).thenReturn(new OutlineWorkflowStore.Step("original", "completed", draft()));
        return new OutlineJob("job", 11, 7, "original", "running", "", null, null, 3L,
                payload, result, null, null, "lease", LocalDateTime.now());
    }

    private ObjectNode restore(OutlineJob job) {
        return OutlineProjectVideoResume.restore(job, 1, INPUT, CONFIG, store, documents);
    }

    @Test
    void unchangedEpisodeRestoresOnlyItsOwnWarningsAndNeverImportsSeasonEntities() {
        var job = rejected(draft());
        JsonNode before = job.result().deepCopy();
        ObjectNode restored = restore(job);
        assertThat(restored.at("/episodes/0/summary").asText()).startsWith("灯塔熄灭");
        assertThat(restored.path("events")).isEmpty();
        assertThat(restored.path("characters")).isEmpty();
        assertThat(restored.path("qualityIssues")).hasSize(1);
        assertThat(restored.path("qualityWarnings")).hasSize(1);
        assertThat(restored.at("/qualityWarnings/0").asText()).isEqualTo("第1集仍有疑问");
        assertThat(job.result()).isEqualTo(before);
        verify(store, never()).completedEpisodeEdits(anyString(), anyInt());
    }

    @Test
    void restoresOnlyTheVerifiedEditEvenWhenOtherRevisionsArePresent() {
        var saved = receipt();
        var job = rejected(saved.path("draft"));
        var other = saved.deepCopy();
        ((ObjectNode) other.at("/draft/episodes/0")).put("summary", "错误修订");
        when(store.completedEpisodeEdits("job", 1)).thenReturn(List.of(other, saved));
        var restored = restore(job);
        assertThat(restored.at("/episodes/0/summary").asText()).startsWith("灯塔亮起");
        assertThat(OutlineCodexHashes.json(restored)).isEqualTo(job.result().at("/originalCheckpoints/1").asText());
        assertThat(saved.path("draft").has("qualityIssues")).isFalse();
    }

    @ParameterizedTest
    @ValueSource(strings = {"draft", "version", "kind", "foreignEpisode", "foreignRow", "fingerprint", "savedRow", "warning"})
    void alteredOrForeignEditCannotSupplyAnUnverifiedRevision(String mutation) {
        var saved = receipt();
        var job = rejected(saved.path("draft"));
        switch (mutation) {
            case "draft" -> ((ObjectNode) saved.at("/draft/episodes/0")).put("content", "改".repeat(500));
            case "version" -> saved.put("version", "other");
            case "kind" -> saved.put("kind", "quality_repair");
            case "foreignEpisode" -> ((ObjectNode) saved.path("response")).put("episode", 2);
            case "foreignRow" -> ((ObjectNode) saved.at("/draft/episodes/0")).put("episode", 2);
            case "fingerprint" -> ((ObjectNode) job.result().path("originalCheckpoints")).put("1", "0".repeat(64));
            case "savedRow" -> ((ObjectNode) job.result().at("/episodes/0")).put("content", "改".repeat(500));
            case "warning" -> ((ObjectNode) job.result().at("/qualityIssues/0")).put("warningText", "另一意见");
            default -> throw new AssertionError(mutation);
        }
        when(store.completedEpisodeEdits("job", 1)).thenReturn(List.of(saved));
        assertThatThrownBy(() -> restore(job)).isInstanceOf(BusinessException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"responseKind", "fractionalEpisode", "stringEpisode", "changedText", "existingText",
            "wrongAnchor", "unknownOp", "wrongNotes", "extraField", "wrongIssueType"})
    void originalEditResponseMustReproduceTheSavedDraft(String mutation) {
        ObjectNode saved = receipt();
        var job = rejected(saved.path("draft"));
        var response = (ObjectNode) saved.path("response");
        var edit = (ObjectNode) response.at("/fields/summary/0/edits/0");
        switch (mutation) {
            case "responseKind" -> response.put("kind", "other");
            case "fractionalEpisode" -> response.put("episode", 1.8);
            case "stringEpisode" -> response.put("episode", "1");
            case "changedText" -> edit.put("text", "未改");
            case "existingText" -> edit.put("text", "灯塔");
            case "wrongAnchor" -> edit.put("old", "灯塔");
            case "unknownOp" -> edit.put("op", "append");
            case "wrongNotes" -> response.withArray("notes").add("未保存的备注");
            case "extraField" -> response.put("unauthorized", true);
            case "wrongIssueType" -> edit.put("issue", "0");
            default -> throw new AssertionError(mutation);
        }
        var before = saved.deepCopy();
        when(store.completedEpisodeEdits("job", 1)).thenReturn(List.of(saved));
        assertThatThrownBy(() -> restore(job)).isInstanceOf(BusinessException.class).extracting("code").isEqualTo(409);
        assertThat(saved).isEqualTo(before);
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void followsMultipleCompletedEditsFromTheSameWriterRegardlessOfTimestampTies(boolean newestFirst) {
        ObjectNode first = receipt();
        ObjectNode second = first.deepCopy();
        ((ObjectNode) second.at("/response/fields/summary/0/edits/0")).put("old", "亮起").put("text", "闪烁");
        ((ObjectNode) second.at("/draft/episodes/0")).put("summary", "灯塔闪烁" + "雨".repeat(46));
        var job = rejected(second.path("draft"));
        var original = job.result().deepCopy();
        when(store.completedEpisodeEdits("job", 1)).thenReturn(newestFirst ? List.of(second, first) : List.of(first, second));
        assertThat(restore(job).at("/episodes/0/summary").asText()).startsWith("灯塔闪烁");
        assertThat(job.result()).isEqualTo(original);

        ((ObjectNode) first.at("/response/fields/summary/0/edits/0")).put("text", "熄灭");
        assertThatThrownBy(() -> restore(job)).isInstanceOf(BusinessException.class).extracting("code").isEqualTo(409);
    }

    @Test
    void verifiesFirstPassingLengthCandidateAndAppliedInsertPosition() {
        ObjectNode initial = draft();
        ((ObjectNode) initial.at("/episodes/0")).put("summary", "灯塔熄灭" + "雨".repeat(36));
        var response = mapper.createObjectNode().put("kind", "quality_repair").put("episode", 1);
        response.putArray("notes").add("已补笔记");
        var candidates = response.putObject("fields").putArray("summary");
        for (String insert : List.of("风", "河面雾起船只缓缓靠岸")) {
            candidates.addObject().putArray("edits").addObject().put("op", "insert_after")
                    .put("issue", -1).put("old", "熄灭").put("text", insert);
        }
        var review = mapper.createObjectNode().put("kind", "quality_review").put("episode", 1);
        review.putArray("issues");
        ObjectNode saved = (ObjectNode) OutlineQualityTextEdits.checkpoint(response, 1, initial, review, Set.of("summary"), 10);
        var job = rejected(saved.path("draft"));
        when(store.step("job", INPUT)).thenReturn(new OutlineWorkflowStore.Step("writer", "completed", initial));
        when(store.completedEpisodeEdits("job", 1)).thenReturn(List.of(saved));
        assertThat(restore(job).at("/episodes/0/summary").asText()).startsWith("灯塔熄灭河面雾起船只缓缓靠岸");
        ((ObjectNode) saved.at("/response/fields/summary/0/edits/0")).put("text", "另一通过的方案");
        assertThatThrownBy(() -> restore(job)).isInstanceOf(BusinessException.class).extracting("code").isEqualTo(409);
    }

    @ParameterizedTest
    @ValueSource(strings = {"noRevision", "sameRevision", "skippedRevision", "engine", "rules", "quality", "tolerance", "configuration"})
    void rejectsIncompatibleReviewBeforeConsultingEpisodeHistory(String mutation) {
        var job = rejected(draft());
        ObjectNode payload = (ObjectNode) job.payload(), result = (ObjectNode) job.result();
        switch (mutation) {
            case "noRevision" -> payload.remove("lengthRevision");
            case "sameRevision" -> payload.put("lengthRevision", 2);
            case "skippedRevision" -> payload.put("lengthRevision", 4);
            case "engine" -> result.put("projectVideoEngine", "other");
            case "rules" -> result.put("rulesVersion", "changed");
            case "quality" -> result.put("qualityRules", "changed");
            case "tolerance" -> payload.put("tolerancePercent", 15);
            case "configuration" -> result.put("reviewConfiguration", "changed");
            default -> throw new AssertionError(mutation);
        }
        assertThatThrownBy(() -> restore(job)).isInstanceOf(BusinessException.class).extracting("code").isEqualTo(409);
        verifyNoInteractions(store);
    }

    @ParameterizedTest
    @ValueSource(strings = {"changedInput", "failed", "running", "missingResult"})
    void newInputKeyOrUnfinishedWriterNeverUsesOldReceipts(String condition) {
        var job = rejected(draft());
        String key = condition.equals("changedInput") ? "project-video-extract-1-changed" : INPUT;
        if (!condition.equals("changedInput")) {
            var step = condition.equals("missingResult") ? new OutlineWorkflowStore.Step("writer", "completed", null)
                    : new OutlineWorkflowStore.Step("writer", condition, draft());
            when(store.step("job", INPUT)).thenReturn(step);
        }
        assertThatThrownBy(() -> OutlineProjectVideoResume.restore(job, 1, key, CONFIG, store, documents))
                .isInstanceOf(BusinessException.class).extracting("code").isEqualTo(409);
        verify(store, never()).completedEpisodeEdits(anyString(), anyInt());
    }

    @ParameterizedTest
    @ValueSource(strings = {"quality", "length", "missingReview"})
    void rejectedDraftIsRetryableButCanNeverBeExportedOrAccepted(String reason) throws Exception {
        var job = rejected(draft());
        var extraction = mock(OutlineProjectVideoExtraction.class);
        var projects = mock(ProjectService.class);
        var storage = mock(MediaStorageService.class);
        var files = mock(OutlineWorkflowFiles.class);
        var workbooks = mock(OutlineWorkbookProcessor.class);
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        ObjectNode result = job.result().deepCopy();
        result.remove("rejectedReviewRevision");
        if (!reason.equals("quality")) {
            result.putArray("qualityIssues");
            result.putArray("qualityWarnings");
        }
        if (reason.equals("length")) ((ObjectNode) result.at("/episodes/0")).put("content", "明显不足");
        if (reason.equals("missingReview")) result.remove("qualityWarnings");
        when(extraction.extract(job)).thenReturn(result);
        var worker = new OutlineWorkflowWorker(store, files, documents, null, null, null, null, workbooks,
                storage, projects, mapper, null, null, null, null, null, null, null);
        ReflectionTestUtils.setField(worker, "projectVideoExtraction", extraction);
        try {
            if (reason.equals("missingReview")) {
                assertThatThrownBy(() -> worker.execute(job)).isInstanceOf(BusinessException.class)
                        .hasMessageContaining("缺少质量检查结果");
            } else {
                worker.execute(job);
                verify(store).finish(eq(job), eq("failed"), contains("第1集"), same(result), isNull(), isNull());
                assertThat(result.path("rejectedReviewRevision").asInt()).isEqualTo(3);
                assertThat(job.result().path("rejectedReviewRevision").asInt()).isEqualTo(2);
                assertThat(result.path("originalCheckpoints")).isEqualTo(job.result().path("originalCheckpoints"));
            }
            verify(store, never()).finish(any(), eq("completed"), any(), any(), any(), any());
            verify(store, never()).finish(any(), eq("needs_review"), any(), any(), any(), any());
            verifyNoInteractions(files, storage, workbooks);
        } finally {
            worker.close();
        }
    }
}
