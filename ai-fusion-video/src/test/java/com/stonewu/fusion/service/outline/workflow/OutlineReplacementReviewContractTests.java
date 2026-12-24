package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class OutlineReplacementReviewContractTests {
    private final ObjectNode draft = OutlineReplacementQualityTests.draft(490);
    private final ObjectNode context = OutlineReplacementQualityTests.context();
    private final OutlineWorkflowDocuments documents = new OutlineWorkflowDocuments();

    @Test
    void rejectsMissingFieldOrRuleInventedReferenceAndFalsePass() {
        ObjectNode missingField = passing(); ((ArrayNode) missingField.path("checks")).remove(0); rejected(missingField);
        ObjectNode missingRule = passing(); missingRule.putArray("ruleChecks"); rejected(missingRule);
        ObjectNode forged = passing(); ((ObjectNode) forged.at("/checks/0/references/0")).put("quote", "自编证据"); rejected(forged);
        ObjectNode wrongRow = passing(); ((ObjectNode) wrongRow.at("/ruleChecks/0")).put("rowNumber", 999); rejected(wrongRow);
        ObjectNode falsePass = passing(); falsePass.put("passed", false); rejected(falsePass);
    }

    @Test
    void issueMustBeLinkedByItsOwnFieldNotOnlyByRule() {
        ObjectNode review = passing();
        OutlineReplacementReviewFixtures.problem(review, draft, context, "/episodes/0/content", "fact_changed");
        for (JsonNode check : review.path("checks")) if (check.path("field").asText().equals("/episodes/0/content"))
            ((ObjectNode) check).put("status", "supported").putArray("issueIndexes");
        ((ObjectNode) review.at("/ruleChecks/0")).put("status", "needs_revision").putArray("issueIndexes").add(0);
        rejected(review);
    }

    @Test
    void wrongIssueIndexIsRejectedWithoutGuessingOrRewritingTheReview() {
        ObjectNode review = passing();
        OutlineReplacementReviewFixtures.problem(review, draft, context, "/episodes/0/content", "fact_changed");
        OutlineReplacementReviewFixtures.problem(review, draft, context, "/episodes/0/summary", "fact_changed");
        OutlineReplacementReviewContract.validate(review, draft, context, List.of(1), 10, false);
        for (JsonNode check : review.path("checks")) {
            if (check.path("field").asText().equals("/episodes/0/content")) {
                ((ObjectNode) check).putArray("issueIndexes").add(1);
            }
        }
        ObjectNode original = review.deepCopy();
        assertThatThrownBy(() -> OutlineReplacementReviewContract.validate(review, draft, context, List.of(1), 10, false))
                .isInstanceOf(BusinessException.class).hasMessageContaining("其他字段");
        assertThat(review).isEqualTo(original);
    }

    @Test
    void referencesMustBelongToCurrentDraftFieldAndRealInputTextLeaf() {
        ObjectNode review = passing();
        OutlineReplacementReviewFixtures.problem(review, draft, context, "/episodes/0/content", "fact_changed");
        ((ObjectNode) review.at("/issues/0")).put("draftQuote", draft.at("/episodes/0/summary").asText()); rejected(review);
        ObjectNode nonText = passing(); ((ObjectNode) nonText.at("/checks/0/references/0")).put("path", "/episodes/0"); rejected(nonText);
        ObjectNode badPath = passing(); ((ObjectNode) badPath.at("/checks/0/references/0")).put("path", "episodes/0/content"); rejected(badPath);
    }

    @Test
    void actualCountsOverrideModelPassAndExcludePunctuation() {
        ObjectNode shortDraft = draft.deepCopy(); ((ObjectNode) shortDraft.at("/episodes/0")).put("content", "文".repeat(449) + "，。！".repeat(100));
        JsonNode reviewed = OutlineReplacementReviewContract.validate(passing(), shortDraft, context, List.of(1), 10, false);
        assertThat(reviewed.path("passed").asBoolean()).isFalse();
        assertThat(reviewed.at("/issues/0/code").asText()).isEqualTo("length");
        assertThat(reviewed.at("/issues/0/detail").asText()).contains("449", "450–550");
    }

    @Test
    void targetedRepairCannotChangeOtherFieldsNotesOrEpisodeIdentity() {
        ObjectNode review = passing();
        OutlineReplacementReviewFixtures.problem(review, draft, context, "/episodes/0/content", "fact_changed");
        JsonNode repaired = OutlineReplacementReviewContract.merge(OutlineReplacementQualityTests.patch("/episodes/0/content", "新".repeat(490)),
                draft, review, List.of(1), documents);
        assertThat(repaired.at("/episodes/0/summary")).isEqualTo(draft.at("/episodes/0/summary"));
        assertThat(repaired.path("notes")).isEqualTo(draft.path("notes"));
        assertThatThrownBy(() -> OutlineReplacementReviewContract.merge(
                OutlineReplacementQualityTests.patch("/episodes/0/summary", "新".repeat(48)), draft, review, List.of(1), documents))
                .isInstanceOf(BusinessException.class);
        ObjectNode checkpoint = repaired.deepCopy(); checkpoint.putArray("notes");
        assertThatThrownBy(() -> OutlineReplacementReviewContract.validateRepairCheckpoint(checkpoint, draft, review, List.of(1), documents))
                .isInstanceOf(BusinessException.class);
        ObjectNode wrongEpisode = repaired.deepCopy(); ((ObjectNode) wrongEpisode.at("/episodes/0")).put("episode", 2);
        assertThatThrownBy(() -> OutlineReplacementReviewContract.validateRepairCheckpoint(wrongEpisode, draft, review, List.of(1), documents))
                .isInstanceOf(BusinessException.class);
    }

    @Test
    void coreReviewCannotAuthorizeBodyPatches() {
        ObjectNode coreContext = context.deepCopy(); coreContext.set("approvedEpisodes", draft.path("episodes"));
        ObjectNode review = OutlineReplacementReviewFixtures.passing(draft, coreContext, true);
        review.putArray("issues").addObject().put("field", "/episodes/0/content").put("code", "fact_changed")
                .put("draftQuote", draft.at("/episodes/0/content").asText()).put("detail", "正文不可改").putArray("references");
        assertThatThrownBy(() -> OutlineReplacementReviewContract.validate(review, draft, coreContext, List.of(1), 10, true))
                .isInstanceOf(BusinessException.class);
    }

    @Test
    void perEpisodeContextRetainsDependenciesWithoutSendingOtherEpisodeBodies() {
        ObjectNode source = context.path("source").deepCopy();
        source.withArray("episodes").addObject().put("episode", 2).put("summary", "第二集摘要")
                .put("synopsis", "第二集梗概").put("content", "不应重复发送的第二集正文");
        source.withArray("characters").addObject().put("id", 1).put("name", "前集确定的别名")
                .put("identity", "身份线索").put("traits", "性格").put("arc", "跨集小传").put("outcome", "后续结果");
        source.withArray("events").addObject().put("id", 1).put("episodes", "第1至2集").put("description", "跨集相关事件");
        source.withArray("events").addObject().put("id", 2).put("episodes", "第2集").put("description", "无关第二集事件");
        source.putArray("importedEventReferenceLabels").addObject().put("eventId", 1).put("originalReference", "第1集（回忆）");
        JsonNode original = source.deepCopy();
        OutlineReplacementWorkflow workflow = new OutlineReplacementWorkflow(null, null, documents, null, null, null);
        JsonNode scoped = workflow.scopedSource(source, List.of(1));
        assertThat(scoped.path("episodes")).hasSize(1);
        assertThat(scoped.toString()).doesNotContain("不应重复发送的第二集正文", "无关第二集事件");
        assertThat(scoped.toString()).contains("前集确定的别名", "跨集相关事件", "导入备注", "第1集（回忆）");
        assertThat(source).isEqualTo(original);
    }

    private ObjectNode passing() { return OutlineReplacementReviewFixtures.passing(draft, context, false); }
    private void rejected(JsonNode review) {
        assertThatThrownBy(() -> OutlineReplacementReviewContract.validate(review, draft, context, List.of(1), 10, false))
                .isInstanceOf(BusinessException.class);
    }
}
