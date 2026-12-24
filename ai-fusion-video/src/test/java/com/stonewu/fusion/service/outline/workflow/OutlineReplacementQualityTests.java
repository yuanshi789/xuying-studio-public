package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;

import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineReplacementQualityTests {
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private final OutlineWorkflowModelRunner models = mock(OutlineWorkflowModelRunner.class);
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineWorkflowDocuments documents = new OutlineWorkflowDocuments();
    private final OutlineReplacementQuality quality = new OutlineReplacementQuality(models, documents, store);
    private final OutlineJob job = new OutlineJob("replacement-test", 11, 7, "replacement", "running", "", null,
            "source", 3L, JSON.objectNode().put("title", "测试剧").put("tolerancePercent", 10), null, null, null, "lease", LocalDateTime.now());

    @Test
    void validDraftNeedsOnlyOneIndependentReviewAndRetainsReceipt() {
        passingModel();
        JsonNode result = quality.review(job, draft(490), context(), List.of(1), false);
        assertThat(OutlineReplacementQuality.passed(result, false)).isTrue();
        assertThat(result.path("replacementReviewReceipt").path("repairRounds").asInt()).isZero();
        verify(models).run(eq(job), anyString(), anyString(), anyList(), any(), any());
        assertThat(result.path("episodes")).isEqualTo(draft(490).path("episodes"));
    }

    @Test
    void lengthAndSemanticProblemsAreRepairedTogetherThenIndependentlyRechecked() {
        AtomicInteger reviews = new AtomicInteger(), repairs = new AtomicInteger();
        when(models.run(eq(job), anyString(), anyString(), anyList(), any(), any())).thenAnswer(call -> {
            String key = call.getArgument(1), prompt = call.getArgument(2);
            JsonNode answer;
            if (key.startsWith("replacement-repair-")) {
                repairs.incrementAndGet();
                JsonNode review = OutlineReplacementReviewFixtures.promptValue(prompt, "review", null);
                assertThat(review.path("issues").findValuesAsText("code")).contains("fact_changed", "length");
                assertThat(OutlineReplacementReviewContract.repairFields(review)).containsExactly("/episodes/0/content");
                answer = patch("/episodes/0/content", "修".repeat(490));
            } else {
                ObjectNode review = OutlineReplacementReviewFixtures.fromPrompt(prompt);
                JsonNode current = OutlineReplacementReviewFixtures.promptValue(prompt, "currentDraft", "previousReview");
                JsonNode context = OutlineReplacementReviewFixtures.promptValue(prompt, "context", "currentDraft");
                if (reviews.getAndIncrement() == 0)
                    OutlineReplacementReviewFixtures.problem(review, current, context, "/episodes/0/content", "fact_changed");
                answer = review;
            }
            return call.getArgument(4, UnaryOperator.class).apply(answer);
        });
        JsonNode original = draft(448);
        JsonNode result = quality.review(job, original, context(), List.of(1), false);
        assertThat(reviews).hasValue(2); assertThat(repairs).hasValue(1);
        assertThat(OutlineReplacementQuality.passed(result, false)).isTrue();
        assertThat(result.at("/episodes/0/content").asText()).isEqualTo("修".repeat(490));
        assertThat(result.at("/episodes/0/summary")).isEqualTo(original.at("/episodes/0/summary"));
        assertThat(result.at("/episodes/0/synopsis")).isEqualTo(original.at("/episodes/0/synopsis"));
        assertThat(original.at("/episodes/0/content").asText()).hasSize(448);
    }

    @Test
    void unresolvedIssueStopsAfterTwoRepairsAndThreeReviews() {
        AtomicInteger reviews = new AtomicInteger(), repairs = new AtomicInteger();
        when(models.run(eq(job), anyString(), anyString(), anyList(), any(), any())).thenAnswer(call -> {
            String key = call.getArgument(1), prompt = call.getArgument(2);
            JsonNode answer;
            if (key.startsWith("replacement-repair-")) {
                repairs.incrementAndGet(); answer = patch("/episodes/0/content", "错".repeat(490));
            } else {
                reviews.incrementAndGet();
                ObjectNode review = OutlineReplacementReviewFixtures.fromPrompt(prompt);
                OutlineReplacementReviewFixtures.problem(review,
                        OutlineReplacementReviewFixtures.promptValue(prompt, "currentDraft", "previousReview"),
                        OutlineReplacementReviewFixtures.promptValue(prompt, "context", "currentDraft"), "/episodes/0/content", "fact_changed");
                answer = review;
            }
            return call.getArgument(4, UnaryOperator.class).apply(answer);
        });
        JsonNode result = quality.review(job, draft(490), context(), List.of(1), false);
        assertThat(reviews).hasValue(3); assertThat(repairs).hasValue(2);
        assertThat(OutlineReplacementQuality.passed(result, false)).isFalse();
        assertThat(result.path("qualityWarnings")).hasSize(1);
    }

    @Test
    void mappingConflictCannotBeHiddenByRewritingBody() {
        when(models.run(eq(job), anyString(), anyString(), anyList(), any(), any())).thenAnswer(call -> {
            String prompt = call.getArgument(2);
            ObjectNode review = OutlineReplacementReviewFixtures.fromPrompt(prompt);
            OutlineReplacementReviewFixtures.problem(review, draft(490), context(), "/mapping", "mapping_conflict");
            return call.getArgument(4, UnaryOperator.class).apply(review);
        });
        JsonNode result = quality.review(job, draft(490), context(), List.of(1), false);
        assertThat(OutlineReplacementQuality.passed(result, false)).isFalse();
        verify(models).run(eq(job), anyString(), anyString(), anyList(), any(), any());
    }

    @Test
    void finalReviewRequiresGenuineMatchingEpisodeReceiptsAndKeepsBodyLocked() {
        passingModel();
        JsonNode approved = quality.review(job, draft(490), context(), List.of(1), false);
        ObjectNode context = context(); context.putArray("approvedParts").add(approved);
        JsonNode result = quality.review(job, draft(490), context, List.of(1), true);
        assertThat(OutlineReplacementQuality.passed(result, true)).isTrue();
        ObjectNode changed = result.deepCopy(); ((ObjectNode) changed.at("/episodes/0")).put("content", "窜".repeat(490));
        assertThat(OutlineReplacementQuality.passed(changed, true)).isFalse();
        ObjectNode changedReceipt = result.deepCopy();
        ((ObjectNode) changedReceipt.at("/replacementEpisodeReceipts/0/receipt")).put("passed", false);
        assertThat(OutlineReplacementQuality.passed(changedReceipt, true)).isFalse();
        ObjectNode unreviewed = context(); unreviewed.putArray("approvedParts").add(draft(490));
        assertThatThrownBy(() -> quality.review(job, draft(490), unreviewed, List.of(1), true)).isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> quality.review(job, changed, context, List.of(1), true)).isInstanceOf(BusinessException.class);
    }

    @Test
    void cancellationStopsBeforeSubmittingReview() {
        doThrow(new CancellationException("stop")).when(store).requireRunning(job);
        assertThatThrownBy(() -> quality.review(job, draft(490), context(), List.of(1), false)).isInstanceOf(CancellationException.class);
        verifyNoInteractions(models);
    }

    @Test
    void cacheKeysBindSourceRulesMappingDraftSettingsAndIgnoreObjectFieldOrder() {
        ObjectNode a = context(), b = JSON.objectNode();
        b.set("mapping", a.path("mapping")); b.set("replacementRows", a.path("replacementRows")); b.set("source", a.path("source"));
        String baseline = OutlineReplacementQuality.key("review", a, draft(490));
        assertThat(OutlineReplacementQuality.key("review", b, draft(490))).isEqualTo(baseline);
        for (String field : List.of("source", "replacementRows", "mapping")) {
            ObjectNode changed = a.deepCopy(); changed.set(field, JSON.textNode("changed"));
            assertThat(OutlineReplacementQuality.key("review", changed, draft(490))).isNotEqualTo(baseline);
        }
        assertThat(OutlineReplacementQuality.key("review", a, draft(491))).isNotEqualTo(baseline);
        a.put("configuration", "new-model"); assertThat(OutlineReplacementQuality.key("review", a, draft(490))).isNotEqualTo(baseline);
        assertThat(baseline).hasSizeLessThan(100);
    }

    @Test
    void completedReviewCheckpointIsRevalidatedAgainstCurrentInputsAndActualLength() {
        when(models.run(eq(job), anyString(), anyString(), anyList(), any(), any())).thenAnswer(call -> {
            String prompt = call.getArgument(2);
            JsonNode validated = (JsonNode) call.getArgument(4, UnaryOperator.class).apply(OutlineReplacementReviewFixtures.fromPrompt(prompt));
            UnaryOperator<JsonNode> savedValidator = call.getArgument(5);
            assertThat(savedValidator.apply(validated)).isEqualTo(validated);
            ObjectNode forged = validated.deepCopy();
            ((ObjectNode) forged.at("/checks/0/references/0")).put("quote", "不存在的原文引用");
            assertThatThrownBy(() -> savedValidator.apply(forged)).isInstanceOf(BusinessException.class);
            return validated;
        });
        assertThat(OutlineReplacementQuality.passed(quality.review(job, draft(490), context(), List.of(1), false), false)).isTrue();
    }

    private void passingModel() {
        when(models.run(eq(job), anyString(), anyString(), anyList(), any(), any())).thenAnswer(call ->
                call.getArgument(4, UnaryOperator.class).apply(OutlineReplacementReviewFixtures.fromPrompt(call.getArgument(2))));
    }

    static ObjectNode draft(int contentLength) {
        ObjectNode draft = JSON.objectNode().put("kind", "replacement").put("title", "测试剧");
        draft.putArray("episodes").addObject().put("episode", 1).put("summary", "简".repeat(48))
                .put("synopsis", "梗".repeat(190)).put("content", "文".repeat(contentLength));
        draft.putArray("events"); draft.putArray("characters"); draft.putArray("notes").add("导入备注");
        return draft;
    }

    static ObjectNode context() {
        ObjectNode context = JSON.objectNode();
        ObjectNode source = draft(500).put("kind", "original"); context.set("source", source);
        context.putArray("replacementRows").addObject().put("sheetName", "替换表").put("rowNumber", 2)
                .putArray("cells").add("第1集").add("原姓名改为新姓名");
        context.putObject("mapping").putArray("rows").addObject().put("sheetName", "替换表").put("rowNumber", 2)
                .put("type", "rule").put("reason", "对应第1集").put("confidence", "clear").putArray("episodes").add(1);
        return context;
    }

    static ObjectNode patch(String field, String text) {
        ObjectNode response = JSON.objectNode().put("kind", "replacement_quality_repair");
        response.putArray("patches").addObject().put("field", field).put("value", text);
        return response;
    }
}
