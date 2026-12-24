package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.Test;

import java.io.InputStream;
import java.util.List;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.*;

@Disabled("Public release excludes private regression fixtures")
class OutlineWholeEpisodeAttributionBlockingTests {
    private static final JsonNodeFactory J = JsonNodeFactory.instance;
    private static final List<String> IMPACTS = List.of("identity", "agency", "negation", "decision", "relationship", "causality", "ending");

    @Test void realStepNineteenCannotBlockAgainWithoutAssessingMainDevelopmentImpact() throws Exception {
        JsonNode fixture;
        try (InputStream input = getClass().getResourceAsStream("/outline-attribution-supplement/real-step19-unassessed-blocking.json")) {
            assertNotNull(input); fixture = new ObjectMapper().readTree(input);
        }
        ObjectNode patch = fixture.path("response").deepCopy(), before = patch.deepCopy();
        ObjectNode merged = J.objectNode(); merged.set("units", patch.path("unitReplacements").deepCopy());
        assertEquals("uncertain", merged.path("units").get(1).path("status").asText());
        assertTrue(patch.path("scopeDecisions").isEmpty());
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionScope.validateBlocking(patch, merged, Set.of(3, 4)));
        assertEquals(before, patch);
        patch.putArray("blockingDecisions");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionScope.validateBlocking(patch, merged, Set.of(3, 4)));
    }

    @Test void anExplicitCriticalDecisionPreservesTheDoubtAndStillBlocksWriting() {
        ObjectNode initial = initial(), before = initial.deepCopy(), patch = patch(initial);
        ObjectNode result = OutlineWholeEpisodeAttributionSupplementTests.response(patch, initial);
        assertEquals(before, initial);
        assertEquals(patch.path("blockingDecisions"), result.path("attributionBlockingDecisions"));
        assertEquals(result, OutlineWholeEpisodeAttributionSupplementTests.checkpoint(result, initial));
        assertEquals("uncertain", result.path("units").get(1).path("status").asText());
        assertTrue(result.path("issues").toString().contains("初次未确定的行动主体"));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.requireResolved(result));
        ((ObjectNode) result.path("attributionBlockingDecisions").get(0)).put("reason", "改变了已保存的判断");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionSupplementTests.checkpoint(result, initial));
    }

    @Test void cannotSkipDuplicateOrMisbindResidualDialogueAssessment() {
        ObjectNode initial = initial();
        ObjectNode absent = patch(initial); absent.remove("blockingDecisions"); reject(absent, initial);
        ObjectNode empty = patch(initial); empty.withArray("blockingDecisions").removeAll(); reject(empty, initial);
        ObjectNode duplicate = patch(initial); duplicate.withArray("blockingDecisions").add(duplicate.path("blockingDecisions").get(0)); reject(duplicate, initial);
        for (int id : List.of(1, 4, 99)) {
            ObjectNode wrong = patch(initial); decision(wrong).put("unitId", id); reject(wrong, initial);
        }
        ObjectNode fractional = patch(initial); decision(fractional).put("unitId", 2.5); reject(fractional, initial);
        ObjectNode textId = patch(initial); decision(textId).put("unitId", "2"); reject(textId, initial);
    }

    @Test void blockingRequiresRealBooleanImpactAndNonemptyReason() {
        ObjectNode initial = initial(), noImpact = patch(initial);
        ((ObjectNode) decision(noImpact).path("criticalImpact")).put("agency", false); reject(noImpact, initial);
        for (String impact : IMPACTS) {
            ObjectNode wrongType = patch(initial); ((ObjectNode) decision(wrongType).path("criticalImpact")).put(impact, "true"); reject(wrongType, initial);
            ObjectNode missing = patch(initial); ((ObjectNode) decision(missing).path("criticalImpact")).remove(impact); reject(missing, initial);
        }
        ObjectNode blank = patch(initial); decision(blank).put("reason", ""); reject(blank, initial);
        ObjectNode extra = patch(initial); decision(extra).put("passed", true); reject(extra, initial);
    }

    @Test void omissionAndBlockingCannotOverlapOrPretendSupportedFactsAreUnresolved() {
        ObjectNode initial = initial(), patch = patch(initial);
        patch.withArray("scopeDecisions").addObject().put("unitId", 2);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionScope.validateBlocking(patch,
                initial, Set.of(2, 4)));
        ObjectNode supported = patch(initial);
        ((ObjectNode) supported.path("unitReplacements").get(0)).put("status", "supported").put("speaker", 1);
        reject(supported, initial);
    }

    @Test void rememberedReportedOrInnerSpeechStillCannotBeDiscardedByImportanceAssessment() {
        for (String voice : List.of("reported", "inner")) {
            ObjectNode initial = initial(); ((ObjectNode) initial.path("units").get(1)).put("voiceKind", voice);
            ObjectNode patch = patch(initial); patch.withArray("blockingDecisions").removeAll();
            ObjectNode result = OutlineWholeEpisodeAttributionSupplementTests.response(patch, initial);
            assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.requireResolved(result));
        }
        ObjectNode initial = initial(); ((ObjectNode) initial.path("units").get(1)).put("timeline", "flashback");
        ObjectNode patch = patch(initial); patch.withArray("blockingDecisions").removeAll();
        ObjectNode result = OutlineWholeEpisodeAttributionSupplementTests.response(patch, initial);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.requireResolved(result));
    }

    @Test void supplementSeesClaimsAndQuestionsButNotPreviousConfidenceEvidence() {
        ObjectNode initial = initial();
        ((ObjectNode) initial.path("units").get(1)).put("evidence", "旧模型自称该句绝不能省略的唯一串");
        ((ObjectNode) initial.path("causalLinks").get(0)).put("evidence", "旧模型自称因果已经通过的唯一串");
        ((ObjectNode) initial.path("characters").get(0)).put("arc", "旧人物总结裁定责任的唯一串");
        ObjectNode before = initial.deepCopy();
        String prompt = OutlineWholeEpisodeAttributionSupplement.prompt("合成定向补证", 1,
                OutlineWholeEpisodeAttributionSupplementTests.material(initial).context(), J.objectNode(), initial);
        assertFalse(prompt.contains("旧模型自称该句绝不能省略的唯一串"));
        assertFalse(prompt.contains("旧模型自称因果已经通过的唯一串"));
        assertFalse(prompt.contains("旧人物总结裁定责任的唯一串"));
        assertTrue(prompt.contains(initial.path("units").get(1).path("development").asText()));
        assertTrue(prompt.contains(initial.path("issues").get(0).path("question").asText()));
        assertEquals(before, initial);
    }

    private static ObjectNode initial() {
        ObjectNode initial = OutlineWholeEpisodeAttributionSupplementTests.initial();
        ((ObjectNode) initial.path("units").get(1)).put("voiceKind", "dialogue").putNull("speaker")
                .put("development", "有一人下令扣留同行人，另一人提出抗议，命令的发出者尚待核实");
        return initial;
    }

    private static ObjectNode patch(ObjectNode initial) {
        ObjectNode patch = OutlineWholeEpisodeAttributionSupplementTests.patch(initial);
        ((ObjectNode) patch.path("unitReplacements").get(0)).put("status", "uncertain");
        patch.withArray("evidenceRequests").add(initial.path("evidenceRequests").get(0).deepCopy());
        ObjectNode decision = patch.withArray("blockingDecisions").addObject().put("unitId", 2)
                .put("reason", "省略扣留命令会改变后续追查的责任主体；本轮原画面呈现同行人被扣留与随后的抗议，命令发出者必须核实。");
        ObjectNode impacts = decision.putObject("criticalImpact");
        for (String field : IMPACTS) impacts.put(field, field.equals("agency"));
        return patch;
    }

    private static ObjectNode decision(ObjectNode patch) { return (ObjectNode) patch.path("blockingDecisions").get(0); }
    private static void reject(ObjectNode patch, ObjectNode initial) {
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionSupplementTests.response(patch, initial));
    }
}
