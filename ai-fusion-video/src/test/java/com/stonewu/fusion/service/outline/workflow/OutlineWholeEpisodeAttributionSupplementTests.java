package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Prepared;
import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.Test;

import java.io.InputStream;
import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

@Disabled("Public release excludes private regression fixtures")
class OutlineWholeEpisodeAttributionSupplementTests {
    private static final JsonNodeFactory J = JsonNodeFactory.instance;
    private static final String TITLE = "合成定向补证";

    @Test void onlyAffectedUnitsChangeAndTheInitialResultIsNeverMutated() {
        ObjectNode initial = initial(), before = initial.deepCopy(), patch = patch(initial);
        replacement(patch, 0).put("development", "合成补证中确认的目标行动");
        ObjectNode result = response(patch, initial);
        assertEquals(before, initial);
        assertEquals(initial.path("units").get(0), result.path("units").get(0));
        assertEquals(initial.path("units").get(2), result.path("units").get(2));
        assertEquals(initial.path("characters"), result.path("characters"));
        assertEquals(initial.path("identityCandidates"), result.path("identityCandidates"));
        assertEquals("合成补证中确认的目标行动", result.path("units").get(1).path("development").asText());
        assertDoesNotThrow(() -> OutlineWholeEpisodeAttributionEvidence.requireResolved(result));
    }

    @Test void globalWindowIncludesThePreviouslySupportedEndingUnit() {
        ObjectNode initial = initial(), patch = patch(initial);
        replacement(patch, 1).put("development", "原全局问题的末尾窗口补证揭示的新信息");
        assertEquals("原全局问题的末尾窗口补证揭示的新信息", response(patch, initial).path("units").get(3).path("development").asText());
    }

    @Test void rejectedWholeEpisodeRewriteCannotRenumberOrDeleteTheOriginalUnits() {
        ObjectNode initial = initial();
        assertThrows(BusinessException.class, () -> response(initial, initial));
        ObjectNode missing = patch(initial); missing.withArray("unitReplacements").remove(0); reject(missing, initial);
        ObjectNode extra = patch(initial); extra.withArray("unitReplacements").add(initial.path("units").get(0)); reject(extra, initial);
        ObjectNode duplicate = patch(initial); duplicate.withArray("unitReplacements").add(duplicate.path("unitReplacements").get(0)); reject(duplicate, initial);
        ObjectNode other = patch(initial); replacement(other, 0).put("id", 3); reject(other, initial);
        ObjectNode reorder = patch(initial);
        reorder.putArray("unitReplacements").add(patch(initial).path("unitReplacements").get(1)).add(patch(initial).path("unitReplacements").get(0));
        reject(reorder, initial);
    }

    @Test void replacementKeepsExactNumericTimeButAcceptsEquivalentJsonNumberTypes() {
        ObjectNode initial = initial(), patch = patch(initial);
        replacement(patch, 0).put("startSeconds", 10.0).put("endSeconds", 15.8);
        assertDoesNotThrow(() -> response(patch, initial));
        replacement(patch, 0).put("endSeconds", 15.800001); reject(patch, initial);
        ObjectNode missing = patch(initial); replacement(missing, 0).remove("endSeconds"); reject(missing, initial);
    }

    @Test void patchCannotReplaceCharactersOrIdentityEvidence() {
        ObjectNode initial = initial();
        for (String field : List.of("characters", "identityCandidates", "passed", "units")) {
            ObjectNode patch = patch(initial); patch.set(field, J.arrayNode()); reject(patch, initial);
        }
    }

    @Test void allOriginalGlobalIssuesNeedAnExplicitUniqueEvidenceBearingAnswer() {
        ObjectNode initial = initial();
        ObjectNode absent = patch(initial); absent.withArray("globalChecks").removeAll(); reject(absent, initial);
        ObjectNode duplicate = patch(initial); duplicate.withArray("globalChecks").add(duplicate.path("globalChecks").get(0)); reject(duplicate, initial);
        for (String field : List.of("status", "evidence")) {
            ObjectNode empty = patch(initial); ((ObjectNode) empty.path("globalChecks").get(0)).put(field, ""); reject(empty, initial);
        }
        ObjectNode wrong = patch(initial); ((ObjectNode) wrong.path("globalChecks").get(0)).put("issueId", 2); reject(wrong, initial);
    }

    @Test void unresolvedGlobalQuestionIsAutomaticallyPreservedAndCannotBecomePassed() {
        ObjectNode initial = initial(), patch = patch(initial);
        ((ObjectNode) patch.path("globalChecks").get(0)).put("status", "uncertain");
        patch.withArray("evidenceRequests").add(initial.path("evidenceRequests").get(1));
        JsonNode result = response(patch, initial);
        assertEquals(initial.path("issues").get(1), result.path("issues").get(0));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.requireResolved(result));
        patch.withArray("evidenceRequests").removeAll(); reject(patch, initial);
    }

    @Test void unresolvedUnitKeepsItsOriginalQuestionsAndNeedsAnActualRemainingRequest() {
        ObjectNode initial = initial(), patch = patch(initial);
        replacement(patch, 0).put("status", "uncertain");
        patch.withArray("evidenceRequests").add(initial.path("evidenceRequests").get(0));
        JsonNode result = response(patch, initial);
        assertTrue(result.path("issues").toString().contains("初次未确定的行动主体"));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.requireResolved(result));
        patch.withArray("evidenceRequests").removeAll(); reject(patch, initial);
    }

    @Test void newOffTargetUncertaintyMayBlockGloballyButCannotRewriteTheFrozenUnit() {
        ObjectNode initial = initial(), patch = patch(initial);
        patch.withArray("issues").addObject().putNull("unitId").put("question", "发现非目标时段的新疑点，保持问题待核");
        patch.withArray("evidenceRequests").addObject().putNull("unitId").put("kind", "frames")
                .put("startSeconds", 0).put("endSeconds", 5).put("question", "原非目标时段的新疑点");
        JsonNode result = response(patch, initial);
        assertEquals(initial.path("units").get(0), result.path("units").get(0));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.requireResolved(result));
        ((ObjectNode) patch.path("issues").get(0)).put("unitId", 1); reject(patch, initial);
    }

    @Test void unaffectedCausalLinksRemainInOrderAndTouchedLinksMustBeRebuiltExplicitly() {
        ObjectNode initial = initial(), patch = patch(initial);
        JsonNode result = response(patch, initial);
        assertEquals(1, result.path("causalLinks").size());
        assertEquals(initial.path("causalLinks").get(0), result.path("causalLinks").get(0));
        patch.withArray("causalLinks").addObject().put("fromUnit", 2).put("toUnit", 4).put("relation", "response").put("evidence", "合成的明确回应依据");
        result = response(patch, initial);
        assertEquals(2, result.path("causalLinks").size());
        assertEquals(initial.path("causalLinks").get(0), result.path("causalLinks").get(0));
        patch.withArray("causalLinks").add(initial.path("causalLinks").get(0)); reject(patch, initial);
    }

    @Test void fullOriginalUnderstandingValidationStillRejectsFalseAttributionAndCausality() {
        ObjectNode initial = initial();
        ObjectNode unknown = patch(initial); replacement(unknown, 0).put("speaker", 99); reject(unknown, initial);
        ObjectNode inner = patch(initial); replacement(inner, 0).put("voiceKind", "inner").put("speaker", 1).put("originOwner", 2); reject(inner, initial);
        ObjectNode link = patch(initial); link.withArray("causalLinks").addObject().put("fromUnit", 2).put("toUnit", 4).put("relation", "next").put("evidence", "仅先后不是因果"); reject(link, initial);
    }

    @Test void actualSupplementReceiptsAreRequiredBeforeThePromptOrPatchIsAccepted() {
        ObjectNode initial = initial(); Prepared material = material(initial);
        ((ObjectNode) material.context()).remove("targetedReviewWindows");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionSupplement.prompt(TITLE, 1, material.context(), J.objectNode(), initial));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionSupplement.response(patch(initial), TITLE, 1, material, J.objectNode(), initial));
    }

    @Test void transcriptRequestDoesNotAuthorizeRewritingTheWholeVideo() {
        ObjectNode initial = initial();
        ((ObjectNode) initial.path("evidenceRequests").get(0)).put("kind", "transcript");
        Prepared material = material(initial);
        ((ObjectNode) material.context()).putObject("audioSupplement").put("version", "whole-audio-v1");
        ((ObjectNode) material.context()).putArray("segments");
        ObjectNode patch = patch(initial);
        assertDoesNotThrow(() -> OutlineWholeEpisodeAttributionSupplement.response(patch, TITLE, 1, material, J.objectNode(), initial));
        patch.withArray("unitReplacements").add(initial.path("units").get(0));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionSupplement.response(patch, TITLE, 1, material, J.objectNode(), initial));
    }

    @Test void savedReceiptRoundTripsWithoutTreatingMergedUnderstandingAsANewPatch() {
        ObjectNode initial = initial(), saved = response(patch(initial), initial);
        assertEquals(saved, checkpoint(saved, initial));
        assertThrows(BusinessException.class, () -> response(saved, initial));
        assertThrows(BusinessException.class, () -> checkpoint(patch(initial), initial));
    }

    @Test void checkpointRejectsChangedFrozenUnitsCharactersCandidatesOrGlobalChecks() {
        ObjectNode initial = initial();
        for (String field : List.of("characters", "identityCandidates", "units")) {
            ObjectNode value = response(patch(initial), initial);
            ((ObjectNode) value.path(field).get(0)).put(field.equals("units") ? "development" : "name", "篡改冻结数据");
            assertThrows(BusinessException.class, () -> checkpoint(value, initial));
        }
        ObjectNode value = response(patch(initial), initial);
        ((ObjectNode) value.path("attributionSupplementReceipt").path("patch")).withArray("globalChecks").removeAll();
        assertThrows(BusinessException.class, () -> checkpoint(value, initial));
    }

    @Test void checkpointRejectsDifferentInitialUnderstandingOrSourceVideo() {
        ObjectNode initial = initial(), saved = response(patch(initial), initial);
        ObjectNode changed = initial.deepCopy(); ((ObjectNode) changed.path("units").get(0)).put("evidence", "另一次初稿");
        assertThrows(BusinessException.class, () -> checkpoint(saved, changed));
        Prepared material = material(initial);
        Prepared otherSource = new Prepared(material.key(), material.context(), material.inputs(), "b".repeat(64), false);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionSupplement.validateCheckpoint(saved, TITLE, 1, otherSource, J.objectNode(), initial));
    }

    @Test void promptContainsTargetScopeGlobalChecksAndNoLongIdentityCredentials() {
        ObjectNode initial = initial();
        String prompt = OutlineWholeEpisodeAttributionSupplement.prompt(TITLE, 1, material(initial).context(), J.objectNode(), initial);
        assertTrue(prompt.contains("待修订单元ID：[2,4]"));
        assertTrue(prompt.contains("\"issueId\":1"));
        assertTrue(prompt.contains("非必要过渡或重复闲聊"));
        assertFalse(prompt.contains("priorEvidenceId"));
    }

    @Test void realStepElevenScopeFreezesTheUnrequestedFifteenSecondAttribution() throws Exception {
        JsonNode fixture;
        try (InputStream input = getClass().getResourceAsStream("/outline-attribution-supplement/real-step11-step12-scope.json")) {
            assertNotNull(input); fixture = new ObjectMapper().readTree(input);
        }
        ObjectNode initial = initial(); initial.put("episode", 5);
        for (String field : List.of("units", "causalLinks", "issues", "evidenceRequests")) initial.set(field, fixture.path("initial").path(field).deepCopy());
        Prepared material = material(initial);
        String prompt = OutlineWholeEpisodeAttributionSupplement.prompt(TITLE, 5, material.context(), J.objectNode(), initial);
        assertTrue(prompt.contains("待修订单元ID：[5,7]"));
        ObjectNode patch = J.objectNode().put("kind", "attribution_supplement").put("episode", 5).put("title", TITLE);
        patch.putArray("unitReplacements").add(initial.path("units").get(4).deepCopy()).add(initial.path("units").get(6).deepCopy());
        patch.putArray("globalChecks").addObject().put("issueId", 1).put("status", "uncertain").put("evidence", "此测试只检验结构，不声称已核对原片结尾");
        patch.putArray("scopeDecisions");
        ObjectNode blocking = patch.putArray("blockingDecisions").addObject().put("unitId", 5)
                .put("reason", "本测试不裁定原片答案；投撒行为尚未核定，省略该疑点会将动作主体与水中碎屑来源写成确定因果。");
        ObjectNode impacts = blocking.putObject("criticalImpact");
        for (String field : List.of("identity", "agency", "negation", "decision", "relationship", "causality", "ending"))
            impacts.put(field, field.equals("agency"));
        patch.putArray("causalLinks"); patch.set("issues", initial.path("issues").deepCopy()); patch.set("evidenceRequests", initial.path("evidenceRequests").deepCopy());
        JsonNode result = OutlineWholeEpisodeAttributionSupplement.response(patch, TITLE, 5, material, J.objectNode(), initial);
        assertEquals(initial.path("units").get(2), result.path("units").get(2));
        assertEquals(3, result.path("units").get(2).path("speaker").asInt());
        assertEquals(15, result.path("units").get(2).path("startSeconds").asInt());
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.requireResolved(result));
        patch.withArray("unitReplacements").add(fixture.path("regressedUnrequestedUnit"));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionSupplement.response(patch, TITLE, 5, material, J.objectNode(), initial));
    }

    static ObjectNode response(JsonNode patch, JsonNode initial) {
        return OutlineWholeEpisodeAttributionSupplement.response(patch, TITLE, 1, material(initial), J.objectNode(), initial);
    }
    static ObjectNode checkpoint(JsonNode value, JsonNode initial) {
        return OutlineWholeEpisodeAttributionSupplement.validateCheckpoint(value, TITLE, 1, material(initial), J.objectNode(), initial);
    }
    private static void reject(JsonNode patch, JsonNode initial) { assertThrows(BusinessException.class, () -> response(patch, initial)); }
    private static ObjectNode replacement(ObjectNode patch, int index) { return (ObjectNode) patch.path("unitReplacements").get(index); }

    static ObjectNode patch(ObjectNode initial) {
        ObjectNode value = J.objectNode().put("kind", "attribution_supplement").put("episode", 1).put("title", TITLE);
        ArrayNode units = value.putArray("unitReplacements");
        for (int index : List.of(1, 3)) {
            ObjectNode unit = initial.path("units").get(index).deepCopy(); unit.put("status", "supported"); units.add(unit);
        }
        value.putArray("globalChecks").addObject().put("issueId", 1).put("status", "resolved").put("evidence", "合成补看窗口已直接覆盖原末尾疑点");
        for (String field : List.of("causalLinks", "issues", "evidenceRequests", "scopeDecisions", "blockingDecisions")) value.putArray(field);
        return value;
    }

    static ObjectNode initial() {
        ObjectNode value = J.objectNode().put("kind", "episode_understanding").put("episode", 1).put("title", TITLE);
        ArrayNode characters = value.putArray("characters"), candidates = value.putArray("identityCandidates");
        List<String> roles = List.of("父亲", "小女孩", "青年");
        for (int id = 1; id <= roles.size(); id++) {
            characters.addObject().put("id", id).put("name", roles.get(id - 1)).put("identity", "合成身份").put("traits", "").put("arc", "").put("outcome", "");
            candidates.addObject().put("characterId", id).put("name", roles.get(id - 1)).put("sourceType", "role")
                    .putNull("timestampSeconds").put("roleName", roles.get(id - 1)).put("priorEvidenceId", "");
        }
        ArrayNode units = value.putArray("units");
        for (int id = 1; id <= 4; id++) {
            ObjectNode unit = units.addObject().put("id", id).put("startSeconds", (id - 1) * 10)
                    .put("endSeconds", (id - 1) * 10 + 5.8).putNull("speaker").put("voiceKind", "none")
                    .put("timeline", "present").putNull("originOwner").put("status", id == 2 ? "uncertain" : "supported")
                    .put("development", "合成行动" + id).put("evidence", "合成原画面及该时段动作依据" + id);
            unit.putArray("subjects").add(1);
        }
        ArrayNode links = value.putArray("causalLinks");
        links.addObject().put("fromUnit", 1).put("toUnit", 3).put("relation", "response").put("evidence", "不受补证影响的合成回应");
        links.addObject().put("fromUnit", 3).put("toUnit", 4).put("relation", "response").put("evidence", "涉及末尾的旧边必须重核");
        value.putArray("issues").addObject().put("unitId", 2).put("question", "初次未确定的行动主体");
        value.withArray("issues").addObject().putNull("unitId").put("question", "原片最后是否出现新的可见结果");
        value.putArray("evidenceRequests").addObject().put("unitId", 2).put("kind", "frames").put("startSeconds", 10).put("endSeconds", 15.8).put("question", "核对初次未确定动作");
        value.withArray("evidenceRequests").addObject().putNull("unitId").put("kind", "frames").put("startSeconds", 30).put("endSeconds", 35.8).put("question", "核对末尾实际结果");
        return value;
    }

    static Prepared material(JsonNode initial) {
        ObjectNode context = J.objectNode().put("durationSeconds", 100).put("videoEndSeconds", 100).put("episode", initial.path("episode").asInt());
        ArrayNode windows = context.putArray("targetedReviewWindows");
        for (JsonNode request : initial.path("evidenceRequests")) if (request.path("kind").asText().equals("frames")) {
            ObjectNode window = windows.addObject().put("actualFrameCount", 12);
            window.set("startSeconds", request.path("startSeconds")); window.set("endSeconds", request.path("endSeconds"));
        }
        return new Prepared("synthetic-supplement", context, List.of(), "a".repeat(64), false);
    }
}
