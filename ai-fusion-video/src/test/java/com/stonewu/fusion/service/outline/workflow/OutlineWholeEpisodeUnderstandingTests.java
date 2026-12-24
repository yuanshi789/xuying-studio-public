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

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

@Disabled("Public release excludes private regression fixtures")
class OutlineWholeEpisodeUnderstandingTests {
    private static final JsonNodeFactory J = JsonNodeFactory.instance;
    private static final String TITLE = "合成归属测试";

    @Test void acceptsCurrentSpeechFlashbackAndNarrationWithoutRewritingTheSource() {
        ObjectNode value = understanding(), before = value.deepCopy();
        ObjectNode first = validate(value);
        assertEquals(before, value);
        assertEquals(first, validate(first));
        assertEquals("flashback", first.path("units").path(1).path("timeline").asText());
        assertTrue(first.path("units").path(2).path("speaker").isNull());
        assertFalse(first.has("episodes"));
    }

    @Test void existingIdentityGateCanUseCharactersWithoutInventedProse() {
        ObjectNode plan = understanding();
        ObjectNode draft = OutlineWholeEpisodeUnderstanding.identityDraft(plan);
        OutlineWholeEpisodeIdentities.validateCandidates(plan.path("identityCandidates"), draft, J.objectNode(), material());
        assertEquals(plan.path("characters"), draft.path("characters"));
        assertTrue(draft.path("episodes").isEmpty());
        assertTrue(draft.path("events").isEmpty());
    }

    @Test void rejectsChangedEpisodeTitleAndRootContract() {
        ObjectNode wrongEpisode = understanding(); wrongEpisode.put("episode", 2);
        reject(wrongEpisode);
        ObjectNode wrongTitle = understanding(); wrongTitle.put("title", "别的剧");
        reject(wrongTitle);
        ObjectNode missing = understanding(); missing.remove("issues");
        assertTrue(assertThrows(BusinessException.class, () -> validate(missing)).getMessage().contains("issues"));
        ObjectNode fabricatedPass = understanding(); fabricatedPass.put("passed", true);
        reject(fabricatedPass);
    }

    @Test void rejectsUnregisteredSpeakersSubjectsAndMemoryOwners() {
        for (String field : List.of("speaker", "originOwner")) {
            ObjectNode value = understanding(); unit(value, 0).put(field, 3);
            reject(value);
        }
        ObjectNode value = understanding(); unit(value, 0).withArray("subjects").add(3);
        reject(value);
        ObjectNode duplicate = understanding(); unit(duplicate, 0).withArray("subjects").add(1);
        reject(duplicate);
    }

    @Test void rejectsNoncontinuousCharacterAndUnitIds() {
        ObjectNode character = understanding(); ((ObjectNode) character.path("characters").get(0)).put("id", 3);
        reject(character);
        ObjectNode unit = understanding(); unit(unit, 1).put("id", 4);
        reject(unit);
    }

    @Test void nameCandidatesStillNeedRealFrameOrPriorEvidence() {
        ObjectNode value = understanding();
        ((ObjectNode) value.path("identityCandidates").get(0)).put("sourceType", "subtitle").put("timestampSeconds", 99);
        reject(value);
        ObjectNode prior = understanding();
        ((ObjectNode) prior.path("identityCandidates").get(0)).put("sourceType", "verified-prior").put("priorEvidenceId", "not-verified");
        reject(prior);
    }

    @Test void rejectsOutOfEpisodeTimesReverseRangesAndNonfiniteValues() {
        ObjectNode pastEnd = understanding(); unit(pastEnd, 2).put("endSeconds", 101);
        reject(pastEnd);
        ObjectNode negative = understanding(); unit(negative, 0).put("startSeconds", -1);
        reject(negative);
        ObjectNode reversed = understanding(); unit(reversed, 1).put("endSeconds", 9);
        reject(reversed);
        ObjectNode invalid = understanding(); unit(invalid, 1).put("endSeconds", Double.NaN);
        reject(invalid);
        ObjectNode unordered = understanding(); unit(unordered, 1).put("startSeconds", 0);
        unit(unordered, 0).put("startSeconds", 1);
        reject(unordered);
    }

    @Test void dialogueWhoseSpeakerIsUnknownCannotBeMarkedSupported() {
        ObjectNode value = understanding(); unit(value, 0).putNull("speaker");
        reject(value);
        unit(value, 0).put("status", "uncertain");
        reject(value);
        value.withArray("causalLinks").removeAll();
        question(value, 1);
        assertEquals(1, OutlineWholeEpisodeUnderstanding.unresolvedQuestions(validate(value)).size());
    }

    @Test void flashbackOwnerMustRemainExplicitOrUnresolved() {
        ObjectNode value = understanding(); unit(value, 1).putNull("originOwner");
        reject(value);
        unit(value, 1).put("status", "uncertain");
        question(value, 2);
        value.withArray("causalLinks").removeAll();
        assertTrue(validate(value).path("units").path(1).path("originOwner").isNull());
    }

    @Test void recountedEventsDoNotLoseTheirHistoricalOwner() {
        ObjectNode value = understanding();
        unit(value, 1).put("voiceKind", "reported").put("timeline", "recounted").put("speaker", 2).put("originOwner", 1);
        assertEquals("recounted", validate(value).path("units").path(1).path("timeline").asText());
        unit(value, 1).putNull("originOwner");
        reject(value);
    }

    @Test void innerSpeechCannotBelongToTheReactionShotCharacter() {
        ObjectNode value = understanding();
        unit(value, 0).put("voiceKind", "inner").put("speaker", 1).put("originOwner", 2);
        reject(value);
        unit(value, 0).put("originOwner", 1);
        assertDoesNotThrow(() -> validate(value));
    }

    @Test void pureVisualActionCannotHaveAnInventedSpeaker() {
        ObjectNode value = understanding(); unit(value, 1).put("speaker", 1);
        reject(value);
    }

    @Test void unknownTimelineNeedsItsOwnQuestionRatherThanAGlobalDisclaimer() {
        ObjectNode value = understanding(); unit(value, 0).put("timeline", "uncertain");
        reject(value);
        unit(value, 0).put("status", "uncertain");
        value.withArray("causalLinks").removeAll();
        value.withArray("issues").addObject().putNull("unitId").put("question", "材料存在全局疑点");
        reject(value);
        question(value, 1);
        request(value, 0).putNull("unitId");
        assertDoesNotThrow(() -> validate(value));
    }

    @Test void questionsCannotReferToMissingOrSupposedlySupportedUnits() {
        ObjectNode missing = understanding(); question(missing, 9);
        reject(missing);
        ObjectNode supported = understanding(); question(supported, 1);
        reject(supported);
    }

    @Test void causalityCannotUseUncertainMissingOrDuplicateUnits() {
        ObjectNode unknown = understanding(); unit(unknown, 1).put("status", "uncertain"); question(unknown, 2);
        reject(unknown);
        ObjectNode missing = understanding(); ((ObjectNode) missing.path("causalLinks").get(0)).put("fromUnit", 4);
        reject(missing);
        ObjectNode self = understanding(); ((ObjectNode) self.path("causalLinks").get(0)).put("fromUnit", 1);
        reject(self);
        ObjectNode duplicate = understanding(); duplicate.withArray("causalLinks").add(duplicate.path("causalLinks").get(0).deepCopy());
        reject(duplicate);
        ObjectNode sequence = understanding(); ((ObjectNode) sequence.path("causalLinks").get(0)).put("relation", "next");
        reject(sequence);
    }

    @Test void historicalRevelationCanExplainAnEarlierScreenSceneWithoutReorderingUnits() {
        ObjectNode result = validate(understanding());
        assertEquals(2, result.path("causalLinks").path(0).path("fromUnit").asInt());
        assertEquals(1, result.path("causalLinks").path(0).path("toUnit").asInt());
        assertEquals("revelation", result.path("causalLinks").path(0).path("relation").asText());
    }

    @Test void veryShortVideoDoesNotNeedFabricatedDevelopmentsToReachThree() {
        ObjectNode shortPlan = understanding(); shortPlan.withArray("units").remove(2);
        assertDoesNotThrow(() -> validate(shortPlan));
        shortPlan.withArray("units").remove(1);
        shortPlan.withArray("causalLinks").removeAll();
        assertDoesNotThrow(() -> validate(shortPlan));
        shortPlan.withArray("units").removeAll();
        reject(shortPlan);
    }

    @Test void refusesShotByShotExpansionAndEmptyEvidence() {
        ObjectNode longPlan = understanding();
        for (int i = 4; i <= 13; i++) longPlan.withArray("units").add(unit(longPlan, 2).deepCopy().put("id", i));
        reject(longPlan);
        ObjectNode emptyEvidence = understanding(); unit(emptyEvidence, 0).put("evidence", " ");
        reject(emptyEvidence);
    }

    @Test void canonicalNamesDoNotRewriteRawEvidenceOrGrantSemanticApproval() {
        ObjectNode plan = understanding(), receipt = receipt(plan), before = plan.deepCopy();
        ((ObjectNode) receipt.path("decisions").get(0)).put("canonicalName", "已核姓名");
        ObjectNode view = OutlineWholeEpisodeUnderstanding.writingContext(plan, receipt);
        assertEquals("已核姓名", view.path("characters").path(0).path("name").asText());
        assertEquals(before.path("units"), view.path("units"));
        assertEquals(before, plan);
        assertFalse(view.path("independentlyReviewed").asBoolean());
        assertFalse(view.has("identityCandidates"));
        assertEquals("已核姓名", view.path("verifiedNames").path(0).path("canonicalName").asText());
    }

    @Test void blockedNameCorrectionIsPreservedAndCannotPretendItWasApplied() {
        ObjectNode plan = understanding(), receipt = receipt(plan);
        receipt.put("correctionBlocked", true);
        ((ObjectNode) receipt.path("decisions").get(0)).put("canonicalName", "女孩");
        ObjectNode view = OutlineWholeEpisodeUnderstanding.writingContext(plan, receipt);
        assertTrue(view.path("identityCorrectionBlocked").asBoolean());
        assertEquals(plan.path("characters"), view.path("characters"));
    }

    @Test void rejectsNameReceiptForOtherCharactersAndDuplicateIds() {
        ObjectNode plan = understanding(), wrong = receipt(plan);
        ((ObjectNode) wrong.path("decisions").get(0)).put("candidateName", "另一个人");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.writingContext(plan, wrong));
        ObjectNode duplicate = receipt(plan);
        ((ObjectNode) duplicate.path("decisions").get(1)).put("characterId", 1);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.writingContext(plan, duplicate));
    }

    @Test void stageIdentityChangesForMaterialConfigurationAndPromptAndUsesWholeImageRoute() {
        String first = OutlineWholeEpisodeUnderstanding.stageKey(1, "a".repeat(64), "config", "prompt");
        assertEquals(first, OutlineWholeEpisodeUnderstanding.stageKey(1, "a".repeat(64), "config", "prompt"));
        assertNotEquals(first, OutlineWholeEpisodeUnderstanding.stageKey(1, "b".repeat(64), "config", "prompt"));
        assertNotEquals(first, OutlineWholeEpisodeUnderstanding.stageKey(1, "a".repeat(64), "changed", "prompt"));
        assertNotEquals(first, OutlineWholeEpisodeUnderstanding.stageKey(1, "a".repeat(64), "config", "changed"));
        assertTrue(first.matches("whole-original-1-understanding-[a-f0-9]{40}"));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.stageKey(1, "bad", "config", "prompt"));
    }

    @Test void attributionReviewMustCoverEveryUnitWithoutRepeatingOrInventingIds() {
        ObjectNode plan = understanding(), missing = attributionReview();
        missing.withArray("understandingChecks").remove(2);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(missing, plan));
        ObjectNode repeated = attributionReview(); check(repeated, 2).put("unitId", 1);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(repeated, plan));
        ObjectNode invented = attributionReview(); check(invented, 2).put("unitId", 4);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(invented, plan));
    }

    @Test void originalUncertaintyCanBeResolvedByIndependentRawMaterialReview() {
        ObjectNode plan = understanding(); unit(plan, 1).put("status", "uncertain").putNull("originOwner");
        plan.withArray("causalLinks").removeAll(); question(plan, 2);
        validate(plan);
        ObjectNode review = attributionReview();
        check(review, 1).put("evidence", "补看连续画面确认女孩进入自己的回忆，当前稿保留过去时点");
        ObjectNode checked = OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, plan);
        assertTrue(checked.path("passed").asBoolean());
        assertFalse(checked.has("understandingChecks"));
        assertTrue(review.has("understandingChecks"));
    }

    @Test void attributionNeedsRevisionRequiresARealCurrentIssueAndRejectsFalsePass() {
        ObjectNode plan = understanding(), review = attributionReview();
        check(review, 0).put("status", "needs_revision").put("issueIndex", 0);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, plan));
        review.put("passed", false);
        review.withArray("issues").addObject().put("code", "length");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, plan));
        ((ObjectNode) review.path("issues").get(0)).put("code", "identity");
        assertDoesNotThrow(() -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, plan));
        review.put("passed", true);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, plan));
    }

    @Test void realAttributionReadabilityFindingEntersRepairWithoutFormatRetry() throws Exception {
        try (var input = getClass().getResourceAsStream("/outline-attribution-clarity/real-ep3-readability-review.json")) {
            assertNotNull(input);
            JsonNode fixture = new ObjectMapper().readTree(input);
            ObjectNode review = fixture.path("review").deepCopy();
            JsonNode plan = fixture.path("understanding");
            JsonNode checked = OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, plan);
            assertFalse(checked.path("passed").asBoolean());
            assertEquals("readability", checked.path("issues").path(3).path("code").asText());
            assertEquals(review.path("issues"), checked.path("issues"));
            review.put("passed", true);
            assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, plan));
            review.put("passed", false);
            ((ObjectNode) review.path("issues").path(3)).put("code", "length");
            assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, plan));
        }
    }

    @Test void attributionReviewEvidenceAndStatusCannotBeEmptyOrPointOutsideCurrentIssues() {
        ObjectNode plan = understanding();
        for (String field : List.of("evidence", "status")) {
            ObjectNode review = attributionReview(); check(review, 0).put(field, "");
            assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, plan));
        }
        ObjectNode supported = attributionReview(); check(supported, 0).put("issueIndex", 0);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(supported, plan));
        ObjectNode invalidIndex = attributionReview(); invalidIndex.put("passed", false);
        check(invalidIndex, 0).put("status", "needs_revision").put("issueIndex", 7);
        invalidIndex.withArray("issues").addObject().put("code", "timeline");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validateReviewChecks(invalidIndex, plan));
    }

    @Test void reviewWrapperPreservesAttributionChecksAcrossResponseAndCheckpointValidation() {
        ObjectNode draft = J.objectNode().put("kind", "original").put("title", TITLE);
        draft.putArray("episodes").addObject().put("episode", 1).put("summary", "简".repeat(50))
                .put("synopsis", "梗".repeat(200)).put("content", "文".repeat(500));
        for (String field : List.of("events", "characters", "notes")) draft.putArray(field);
        ObjectNode identities = J.objectNode(); identities.putArray("decisions");
        ObjectNode review = attributionReview();
        review.put("kind", "raw_quality_review").put("episode", 1).put("needsAudio", false);
        for (String field : List.of("lookbacks", "readabilityIssues", "noteChecks", "previousIssueChecks",
                "dialogueAttributionChecks", "identityChecks", "nameInventory")) review.putArray(field);
        for (String field : List.of("summary", "synopsis", "content")) review.withArray("narrativeChecks").addObject()
                .put("field", field).put("status", "supported").put("mainDevelopment", "合成材料主线")
                .put("draftQuote", draft.path("episodes").path(0).path(field).asText().substring(0, 1))
                .put("sourceStartSeconds", 0).put("sourceEndSeconds", 1).put("evidence", "合成材料取舍依据").put("issueIndex", -1);
        JsonNode saved = OutlineWholeEpisodeUnderstanding.review(review, 1, draft, 10, 100, 100,
                J.arrayNode(), identities, understanding(), false);
        assertEquals(review.path("understandingChecks"), saved.path("understandingChecks"));
        assertEquals(saved, OutlineWholeEpisodeUnderstanding.review(saved, 1, draft, 10, 100, 100,
                J.arrayNode(), identities, understanding(), true));
        ((ObjectNode) saved.path("understandingChecks").get(0)).put("unitId", 9);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.review(saved, 1, draft, 10, 100, 100,
                J.arrayNode(), identities, understanding(), true));
    }

    @Test void resolvedUnderstandingNeedsNoEvidenceAndProjectionDoesNotChangeIt() {
        ObjectNode plan = validate(understanding()), before = plan.deepCopy();
        assertFalse(OutlineWholeEpisodeAttributionEvidence.hasRequests(plan));
        assertFalse(OutlineWholeEpisodeAttributionEvidence.needsAudio(plan));
        assertTrue(OutlineWholeEpisodeAttributionEvidence.windows(plan).isEmpty());
        assertDoesNotThrow(() -> OutlineWholeEpisodeAttributionEvidence.requireResolved(plan));
        assertEquals(before, plan);
        assertEquals("whole-understanding-v6", OutlineWholeEpisodeUnderstanding.VERSION);
    }

    @Test void everyUncertainUnitNeedsALocatedRequestEvenWhenItAlreadyHasAQuestion() {
        ObjectNode plan = uncertain(1, 2);
        plan.withArray("evidenceRequests").remove(1);
        reject(plan);
        plan.withArray("evidenceRequests").removeAll();
        reject(plan);
    }

    @Test void transcriptOnlyRequestIsValidWithoutAnyFrameWindow() {
        ObjectNode plan = uncertain(1);
        request(plan, 0).put("kind", "transcript").put("endSeconds", 30).put("question", "核对角色互答的实际用词");
        validate(plan);
        assertTrue(OutlineWholeEpisodeAttributionEvidence.hasRequests(plan));
        assertTrue(OutlineWholeEpisodeAttributionEvidence.needsAudio(plan));
        assertTrue(OutlineWholeEpisodeAttributionEvidence.windows(plan).isEmpty());
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.requireResolved(plan));
    }

    @Test void twoFrameWindowsAndOneTranscriptHaveIndependentBudgets() {
        ObjectNode plan = uncertain(1, 2, 3);
        request(plan, 2).put("kind", "transcript");
        ObjectNode before = plan.deepCopy();
        validate(plan);
        var windows = OutlineWholeEpisodeAttributionEvidence.windows(plan);
        assertEquals(2, windows.size());
        assertEquals(10, windows.get(1).startSeconds());
        assertEquals(16, windows.get(1).endSeconds());
        assertEquals(request(plan, 1).path("question").asText(), windows.get(1).question());
        assertTrue(OutlineWholeEpisodeAttributionEvidence.needsAudio(plan));
        assertThrows(UnsupportedOperationException.class, () -> windows.add(windows.getFirst()));
        assertEquals(before, plan);
    }

    @Test void globalTranscriptCanCoverSeveralLocatedUncertainUnits() {
        ObjectNode plan = uncertain(1, 2, 3);
        plan.withArray("evidenceRequests").removeAll();
        addRequest(plan, null, "transcript", 0, 29);
        assertDoesNotThrow(() -> validate(plan));
        request(plan, 0).put("endSeconds", 19);
        reject(plan);
    }

    @Test void merelyTouchingAnAdjacentUnitDoesNotCoverItsUncertainty() {
        ObjectNode plan = uncertain(1);
        request(plan, 0).putNull("unitId").put("startSeconds", 9).put("endSeconds", 10);
        reject(plan);
        request(plan, 0).put("startSeconds", 8);
        assertDoesNotThrow(() -> validate(plan));
    }

    @Test void aPointUnitCanBeLocatedByAContainingEvidenceWindow() {
        ObjectNode plan = uncertain(2);
        unit(plan, 1).put("endSeconds", 10);
        request(plan, 0).put("startSeconds", 9).put("endSeconds", 11);
        assertDoesNotThrow(() -> validate(plan));
    }

    @Test void evidenceDoesNotInferAnAudioOperationFromQuestionKeywords() {
        ObjectNode plan = uncertain(1);
        request(plan, 0).put("question", "画面可否确定谁说话，必要时考虑补听");
        validate(plan);
        assertFalse(OutlineWholeEpisodeAttributionEvidence.needsAudio(plan));
        assertEquals(1, OutlineWholeEpisodeAttributionEvidence.windows(plan).size());
        request(plan, 0).put("kind", "transcript").put("question", "核对该段实际用词");
        validate(plan);
        assertTrue(OutlineWholeEpisodeAttributionEvidence.needsAudio(plan));
    }

    @Test void evidenceRejectsMissingUnexpectedAndInvalidFieldTypes() {
        ObjectNode absent = understanding(); absent.remove("evidenceRequests"); reject(absent);
        ObjectNode scalar = understanding(); scalar.put("evidenceRequests", "none"); reject(scalar);
        for (String field : List.of("unitId", "kind", "startSeconds", "endSeconds", "question")) {
            ObjectNode plan = uncertain(1); request(plan, 0).remove(field); reject(plan);
        }
        ObjectNode extra = uncertain(1); request(extra, 0).put("passed", true); reject(extra);
        ObjectNode kind = uncertain(1); request(kind, 0).put("kind", "audio"); reject(kind);
        ObjectNode id = uncertain(1); request(id, 0).put("unitId", "1"); reject(id);
        ObjectNode fraction = uncertain(1); request(fraction, 0).put("unitId", 1.5); reject(fraction);
        ObjectNode textTime = uncertain(1); request(textTime, 0).put("startSeconds", "0"); reject(textTime);
        ObjectNode empty = uncertain(1); request(empty, 0).put("question", " "); reject(empty);
        ObjectNode longQuestion = uncertain(1); request(longQuestion, 0).put("question", "疑".repeat(1001)); reject(longQuestion);
    }

    @Test void evidenceRejectsInvalidTimesAndOversizedFrameWindows() {
        for (double end : new double[] {0, -1, 6.1, 101, Double.NaN, Double.POSITIVE_INFINITY}) {
            ObjectNode plan = uncertain(1); request(plan, 0).put("endSeconds", end); reject(plan);
        }
        for (double start : new double[] {-1, 6, 7, Double.NaN, Double.NEGATIVE_INFINITY}) {
            ObjectNode plan = uncertain(1); request(plan, 0).put("startSeconds", start); reject(plan);
        }
        ObjectNode transcript = uncertain(1);
        request(transcript, 0).put("kind", "transcript").put("endSeconds", 100);
        assertDoesNotThrow(() -> validate(transcript));
        request(transcript, 0).put("endSeconds", 101); reject(transcript);
    }

    @Test void evidenceRejectsMissingSupportedOrUnrelatedTargetUnits() {
        ObjectNode unknown = uncertain(1); request(unknown, 0).put("unitId", 9); reject(unknown);
        ObjectNode supported = uncertain(1); request(supported, 0).put("unitId", 2); reject(supported);
        ObjectNode unrelated = uncertain(1, 2); request(unrelated, 0).put("startSeconds", 10).put("endSeconds", 16);
        reject(unrelated);
        ObjectNode irrelevantGlobal = understanding(); addRequest(irrelevantGlobal, null, "frames", 0, 6);
        reject(irrelevantGlobal);
    }

    @Test void frameRequestsCannotExtendIntoAnAudioOnlyTailButTranscriptMay() {
        ObjectNode plan = uncertain(3);
        request(plan, 0).put("startSeconds", 20).put("endSeconds", 26);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.validate(plan, 100, 25.98));
        request(plan, 0).put("endSeconds", 25.98);
        assertDoesNotThrow(() -> OutlineWholeEpisodeAttributionEvidence.validate(plan, 100, 25.98));
        request(plan, 0).put("endSeconds", 26).put("kind", "transcript");
        assertDoesNotThrow(() -> OutlineWholeEpisodeAttributionEvidence.validate(plan, 100, 25.98));
    }

    @Test void understandingRequiresActualVideoEndInsteadOfAssumingContainerDuration() {
        Prepared material = material();
        ((ObjectNode) material.context()).remove("videoEndSeconds");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validate(
                understanding(), TITLE, 1, material, J.objectNode()));
        for (double end : new double[] {0, -1, 101, Double.NaN, Double.POSITIVE_INFINITY})
            assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.validate(understanding(), 100, end));
    }

    @Test void evidenceRejectsTooManyFramesTranscriptsAndDuplicateWindows() {
        reject(uncertain(1, 2, 3));
        ObjectNode audio = uncertain(1, 2);
        request(audio, 0).put("kind", "transcript"); request(audio, 1).put("kind", "transcript"); reject(audio);
        ObjectNode duplicate = uncertain(1);
        duplicate.withArray("evidenceRequests").add(request(duplicate, 0).deepCopy().put("question", "不同措辞仍是同一个请求"));
        reject(duplicate);
        ObjectNode tooMany = uncertain(1, 2, 3); addRequest(tooMany, 1, "transcript", 0, 6); reject(tooMany);
    }

    @Test void globalIssueMayRequestEvidenceWithoutInventingAnUncertainUnit() {
        ObjectNode plan = understanding();
        plan.withArray("issues").addObject().putNull("unitId").put("question", "片头交代的关系与当前角色是否一致");
        addRequest(plan, null, "frames", 0, 6);
        assertDoesNotThrow(() -> validate(plan));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.requireResolved(plan));
        plan.withArray("evidenceRequests").removeAll();
        reject(plan);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeAttributionEvidence.requireResolved(plan));
        plan.withArray("issues").removeAll();
        assertDoesNotThrow(() -> OutlineWholeEpisodeAttributionEvidence.requireResolved(plan));
    }

    @Test void unitEvidenceCannotSubstituteForAnUnlocatedGlobalIssue() {
        ObjectNode plan = uncertain(1);
        plan.withArray("issues").addObject().putNull("unitId").put("question", "全片交代的人物关系仍有矛盾");
        reject(plan);
        request(plan, 0).putNull("unitId");
        assertDoesNotThrow(() -> validate(plan));
    }

    @Test void unresolvedGateRejectsUncertaintyEvenWhenARequestWasRemoved() {
        ObjectNode plan = uncertain(1);
        plan.withArray("evidenceRequests").removeAll(); plan.withArray("issues").removeAll();
        BusinessException failure = assertThrows(BusinessException.class,
                () -> OutlineWholeEpisodeAttributionEvidence.requireResolved(plan));
        assertTrue(failure.getMessage().contains("归属补证后仍未确定"));
        unit(plan, 0).put("status", "supported");
        assertDoesNotThrow(() -> OutlineWholeEpisodeAttributionEvidence.requireResolved(plan));
    }

    @Test void attributionPromptPreservesDialogueDirectionAndExistingStateBoundaries() {
        String prompt = OutlineWholeEpisodeUnderstanding.prompt(TITLE, 1, material().context(), J.objectNode());
        assertTrue(prompt.contains("谁对谁说什么"));
        assertTrue(prompt.contains("倒置比较方向"));
        assertTrue(prompt.contains("本集新发生的起因"));
        assertTrue(prompt.contains("转写文本未提供说话人分离"));
        assertTrue(prompt.contains("evidenceRequests"));
        assertTrue(prompt.contains("只有转写需求时可以仅请求transcript"));
    }

    private static ObjectNode uncertain(int... ids) {
        ObjectNode plan = understanding(); plan.withArray("causalLinks").removeAll();
        for (int id : ids) { unit(plan, id - 1).put("status", "uncertain"); question(plan, id); }
        return plan;
    }

    private static ObjectNode request(ObjectNode plan, int index) {
        return (ObjectNode) plan.path("evidenceRequests").get(index);
    }

    private static void addRequest(ObjectNode plan, Integer id, String kind, double start, double end) {
        ObjectNode request = plan.withArray("evidenceRequests").addObject().put("kind", kind)
                .put("startSeconds", start).put("endSeconds", end).put("question", "核对该时段的言语来源与人物归属");
        if (id == null) request.putNull("unitId"); else request.put("unitId", id);
    }

    private static ObjectNode check(ObjectNode review, int index) {
        return (ObjectNode) review.path("understandingChecks").get(index);
    }

    private static ObjectNode attributionReview() {
        ObjectNode value = J.objectNode().put("passed", true);
        value.putArray("issues");
        for (int id = 1; id <= 3; id++) value.withArray("understandingChecks").addObject()
                .put("unitId", id).put("status", "supported").put("evidence", "已对照本轮原片核对人物及时间来源")
                .put("issueIndex", -1);
        return value;
    }

    private static ObjectNode validate(JsonNode value) {
        return OutlineWholeEpisodeUnderstanding.validate(value, TITLE, 1, material(), J.objectNode());
    }

    private static void reject(JsonNode value) { assertThrows(BusinessException.class, () -> validate(value)); }

    private static Prepared material() {
        ObjectNode context = J.objectNode().put("episode", 1).put("durationSeconds", 100).put("videoEndSeconds", 100);
        context.putArray("images");
        return new Prepared("test-media", context, List.of(), "a".repeat(64), false);
    }

    private static ObjectNode unit(ObjectNode value, int index) { return (ObjectNode) value.path("units").get(index); }

    private static void question(ObjectNode value, int id) {
        value.withArray("issues").addObject().put("unitId", id).put("question", "需核对该段话或回忆的实际归属");
        if (id >= 1 && id <= value.path("units").size()) {
            double start = unit(value, id - 1).path("startSeconds").asDouble();
            addRequest(value, id, "frames", start, start + 6);
        }
    }

    private static ObjectNode receipt(JsonNode plan) {
        ObjectNode result = J.objectNode().put("version", OutlineWholeEpisodeIdentities.VERSION).put("correctionBlocked", false);
        ArrayNode decisions = result.putArray("decisions");
        for (JsonNode character : plan.path("characters")) decisions.addObject().put("characterId", character.path("id").asInt())
                .put("candidateName", character.path("name").asText()).put("canonicalName", character.path("name").asText())
                .put("status", "role-only");
        return result;
    }

    private static ObjectNode understanding() {
        ObjectNode result = J.objectNode().put("kind", "episode_understanding").put("episode", 1).put("title", TITLE);
        ArrayNode characters = result.putArray("characters"), candidates = result.putArray("identityCandidates");
        List<String> names = List.of("母亲", "女孩");
        for (int index = 0; index < names.size(); index++) {
            String name = names.get(index);
            characters.addObject().put("id", index + 1).put("name", name).put("identity", "本集实际关系")
                    .put("traits", "").put("arc", "").put("outcome", "");
            candidates.addObject().put("characterId", index + 1).put("name", name).put("sourceType", "role")
                    .putNull("timestampSeconds").put("roleName", name).put("priorEvidenceId", "");
        }
        ArrayNode units = result.putArray("units");
        ObjectNode dialogue = units.addObject().put("id", 1).put("startSeconds", 0).put("endSeconds", 9)
                .put("speaker", 1).putNull("originOwner").put("voiceKind", "dialogue").put("timeline", "present")
                .put("status", "supported").put("development", "母亲询问女孩为什么离开")
                .put("evidence", "母亲连续开口问话，女孩听后回应，不能将反应镜头当发话人");
        dialogue.putArray("subjects").add(1).add(2);
        ObjectNode memory = units.addObject().put("id", 2).put("startSeconds", 10).put("endSeconds", 19)
                .putNull("speaker").put("originOwner", 2).put("voiceKind", "none").put("timeline", "flashback")
                .put("status", "supported").put("development", "女孩回忆离开前受阻的经过")
                .put("evidence", "女孩回想的过渡和前后回应将这段旧行动归于女孩，而非当前新发生");
        memory.putArray("subjects").add(2);
        ObjectNode narration = units.addObject().put("id", 3).put("startSeconds", 20).put("endSeconds", 29)
                .putNull("speaker").putNull("originOwner").put("voiceKind", "narration").put("timeline", "present")
                .put("status", "supported").put("development", "旁白交代两人仍未解决争执")
                .put("evidence", "本段明确是画外叙述，现场两人未开口，无角色旁白不造成人物");
        narration.putArray("subjects").add(1).add(2);
        result.putArray("causalLinks").addObject().put("fromUnit", 2).put("toUnit", 1).put("relation", "revelation")
                .put("evidence", "旧事解释当前问答中的离开原因，不把回忆行动写成当前新行动");
        result.putArray("issues");
        result.putArray("evidenceRequests");
        return result;
    }
}
