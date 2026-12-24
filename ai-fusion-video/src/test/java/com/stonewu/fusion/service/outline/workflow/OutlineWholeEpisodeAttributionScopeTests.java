package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

class OutlineWholeEpisodeAttributionScopeTests {
    private static final JsonNodeFactory J = JsonNodeFactory.instance;

    @Test void retainedActionCanProceedWithoutFalselyResolvingAnIrrelevantSpeaker() {
        ObjectNode initial = initial(), patch = patch(initial);
        ObjectNode result = OutlineWholeEpisodeAttributionSupplementTests.response(patch, initial);
        assertDoesNotThrow(() -> OutlineWholeEpisodeAttributionEvidence.requireResolved(result));
        assertEquals(initial.path("units").get(1), result.path("attributionScopeDecisions").get(0).path("originalUnit"));
        assertEquals("uncertain", result.path("attributionScopeDecisions").get(0).path("originalUnit").path("status").asText());
        assertFalse(result.path("attributionScopeDecisions").get(0).path("originalIssues").isEmpty());
        assertEquals(result, OutlineWholeEpisodeAttributionSupplementTests.checkpoint(result, initial));
    }

    @Test void clearingScopeDecisionsCannotDisguiseOmissionAsResolvedAttribution() {
        ObjectNode initial = initial(), patch = patch(initial);
        patch.withArray("scopeDecisions").removeAll();
        reject(patch, initial);
    }

    @Test void priorUncertainAssertionsStayAvailableEvenWhenSupplementClaimsTheyAreResolved() {
        ObjectNode initial = initial(), patch = patch(initial);
        patch.withArray("scopeDecisions").removeAll();
        ((ObjectNode) patch.path("unitReplacements").get(0)).put("voiceKind", "dialogue").put("speaker", 1);
        ObjectNode result = OutlineWholeEpisodeAttributionSupplementTests.response(patch, initial);
        assertEquals(initial.path("units").get(1), result.path("attributionOriginalUnits").get(0).path("unit"));
        JsonNode projection = OutlineWholeEpisodeAttributionScope.reviewProjection(result);
        assertEquals(initial.path("units").get(1).path("development"), projection.path("attributionOriginalUnits").get(0).path("unit").path("development"));
        assertFalse(projection.path("attributionOriginalUnits").get(0).path("unit").has("evidence"));
    }

    static ObjectNode scopedUnderstanding() {
        ObjectNode initial = initial();
        ObjectNode result = OutlineWholeEpisodeAttributionSupplementTests.response(patch(initial), initial);
        result.put("protocol", OutlineWholeEpisodeUnderstanding.VERSION);
        return result;
    }

    @Test void cannotOmitCriticalAttributionOrReplaceKnownFactsWithGenericStatements() {
        for (String field : List.of("identity", "agency", "negation", "decision", "relationship", "causality", "ending")) {
            ObjectNode initial = initial(), patch = patch(initial);
            ((ObjectNode) decision(patch).path("criticalImpact")).put(field, true);
            reject(patch, initial);
        }
        ObjectNode initial = initial(), patch = patch(initial);
        decision(patch).put("retainedDevelopment", "未在单元中实际保留的所谓事实");
        reject(patch, initial);
    }

    @Test void cannotDiscardFlashbacksReportedSourcesOrInnerVoiceOwnership() {
        for (String kind : List.of("narration", "reported", "inner", "none")) {
            ObjectNode initial = initial(); ((ObjectNode) initial.path("units").get(1)).put("voiceKind", kind);
            reject(patch(initial), initial);
        }
        for (String timeline : List.of("flashback", "recounted", "uncertain")) {
            ObjectNode initial = initial(); ((ObjectNode) initial.path("units").get(1)).put("timeline", timeline);
            reject(patch(initial), initial);
        }
    }

    @Test void cannotUseOmittedUtteranceAsCausalEvidenceOrPromoteItToNarration() {
        ObjectNode initial = initial(), patch = patch(initial);
        patch.withArray("causalLinks").addObject().put("fromUnit", 2).put("toUnit", 4)
                .put("relation", "cause").put("evidence", "未经确认的命令不能解释后续行动");
        reject(patch, initial);
        patch = patch(initial); ((ObjectNode) patch.path("unitReplacements").get(0)).put("voiceKind", "narration");
        reject(patch, initial);
    }

    @Test void cannotDeleteOrChangeTheSavedOriginalDoubtAfterWriting() {
        ObjectNode initial = initial(), saved = OutlineWholeEpisodeAttributionSupplementTests.response(patch(initial), initial);
        ((ObjectNode) saved.path("attributionScopeDecisions").get(0)).remove("originalUnit");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionSupplementTests.checkpoint(saved, initial));
    }

    @Test void independentReviewerDoesNotReceivePriorConfidenceOrInventedImageEvidence() {
        ObjectNode initial = initial(), result = OutlineWholeEpisodeAttributionSupplementTests.response(patch(initial), initial);
        String raw = result.toString();
        assertTrue(raw.contains("原口型猜测"));
        ObjectNode context = J.objectNode(); context.set("episodeUnderstanding", result);
        JsonNode view = OutlineWholeEpisodePrompts.reviewContext(context).path("episodeUnderstanding");
        assertFalse(view.toString().contains("原口型猜测"));
        assertFalse(view.path("units").get(0).has("status"));
        assertFalse(view.path("causalLinks").get(0).has("evidence"));
        assertTrue(view.path("attributionScopeDecisions").get(0).has("originalIssues"));
        assertEquals(raw, result.toString());
        assertTrue(OutlineWholeEpisodePrompts.modelContext(context).toString().contains("原口型猜测"));
    }

    @Test void finalReviewRequiresIndependentOmissionAndRetainedFactChecks() {
        ObjectNode initial = initial(), result = OutlineWholeEpisodeAttributionSupplementTests.response(patch(initial), initial);
        ObjectNode review = review(result);
        assertDoesNotThrow(() -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, result));
        ObjectNode check = (ObjectNode) review.path("understandingChecks").get(1);
        check.remove("scopeCheck");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, result));
        for (String field : List.of("omissionIsNonessential", "retainedFactsSupported")) {
            ObjectNode invalid = review(result);
            ((ObjectNode) invalid.path("understandingChecks").get(1).path("scopeCheck")).put(field, false);
            assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(invalid, result));
        }
    }

    @Test void independentReviewerMayRejectTheOmissionWithoutLosingTheActualIssue() {
        ObjectNode initial = initial(), result = OutlineWholeEpisodeAttributionSupplementTests.response(patch(initial), initial);
        ObjectNode review = review(result); review.put("passed", false);
        ObjectNode check = (ObjectNode) review.path("understandingChecks").get(1);
        check.put("status", "needs_revision").put("issueIndex", 0);
        ((ObjectNode) check.path("scopeCheck")).put("omissionIsNonessential", false);
        review.withArray("issues").addObject().put("code", "fact");
        assertDoesNotThrow(() -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, result));
    }

    private static ObjectNode initial() {
        ObjectNode initial = OutlineWholeEpisodeAttributionSupplementTests.initial();
        ((ObjectNode) initial.path("units").get(1)).put("voiceKind", "dialogue").putNull("speaker")
                .put("development", "孩子走向水盆，画外人说了日常提醒，发话人未知")
                .put("evidence", "原口型猜测；此测试不含真实剧目答案");
        return initial;
    }

    private static ObjectNode patch(ObjectNode initial) {
        ObjectNode patch = OutlineWholeEpisodeAttributionSupplementTests.patch(initial);
        ((ObjectNode) patch.path("unitReplacements").get(0)).put("voiceKind", "none").putNull("speaker")
                .put("development", "孩子走向水盆并伸手够盆");
        ObjectNode decision = patch.withArray("scopeDecisions").addObject().put("unitId", 2)
                .put("omittedUtterance", "画外日常提醒的说话人不明，不转述该句")
                .put("retainedDevelopment", "孩子走向水盆并伸手够盆")
                .put("reason", "保留直接可见的活动，不由画外提醒推断行动原因");
        ObjectNode impacts = decision.putObject("criticalImpact");
        for (String field : List.of("identity", "agency", "negation", "decision", "relationship", "causality", "ending")) impacts.put(field, false);
        return patch;
    }

    private static ObjectNode review(JsonNode understanding) {
        ObjectNode review = J.objectNode().put("passed", true); review.putArray("issues");
        for (JsonNode unit : understanding.path("units")) {
            ObjectNode check = review.withArray("understandingChecks").addObject().put("unitId", unit.path("id").asInt())
                    .put("status", "supported").put("evidence", "本测试的独立复核依据").put("issueIndex", -1);
            if (unit.path("id").asInt() == 2) check.putObject("scopeCheck").put("omissionIsNonessential", true)
                    .put("retainedFactsSupported", true).put("evidence", "独立核对可见行动完整保留，省略提醒未损失关键变化");
        }
        return review;
    }

    private static ObjectNode decision(ObjectNode patch) { return (ObjectNode) patch.path("scopeDecisions").get(0); }
    private static void reject(ObjectNode patch, ObjectNode initial) {
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionSupplementTests.response(patch, initial));
    }
}
