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
import org.junit.jupiter.api.io.TempDir;

import javax.imageio.ImageIO;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.function.UnaryOperator;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Exact regression for a new OCR reading overriding a certified name; all model calls are local mocks. */
@Disabled("Public release excludes private regression fixtures")
class OutlineWholeEpisodeIdentityConflictTests {
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private static final ObjectMapper MAPPER = new ObjectMapper();
    @TempDir Path temp;

    @Test void mismatchingNativeReadingNeedsIndependentEvidence() {
        assertTrue(OutlineWholeEpisodeIdentityConflict.requiresReview(candidate(), read("identity-native-1", "沈明悦"), prior()));
        assertFalse(OutlineWholeEpisodeIdentityConflict.requiresReview(candidate(), read("identity-native-1", "沈明月"), prior()));
        assertFalse(OutlineWholeEpisodeIdentityConflict.requiresReview(candidate(), read("identity-native-1", "沈明悦"), JSON.objectNode()));
    }

    @Test void doesNotMatchBySimilarSpellingRoleOrUnverifiedHistory() {
        ObjectNode continuity = continuity();
        ((ObjectNode) continuity.path("knownCharacters").get(0)).put("name", "沈明悦");
        assertNull(OutlineWholeEpisodeIdentityConflict.matchingPrior(candidate(), continuity));
        ((ObjectNode) continuity.path("knownCharacters").get(0)).put("name", "沈明月");
        ((ObjectNode) continuity.path("knownCharacters").get(0).path("identityEvidence")).put("status", "role-only");
        assertNull(OutlineWholeEpisodeIdentityConflict.matchingPrior(candidate(), continuity));
        ObjectNode roleCandidate = candidate().put("name", "女子");
        assertFalse(OutlineWholeEpisodeIdentityConflict.requiresReview(roleCandidate, read("identity-native-1", "沈明悦"), prior().put("name", "女子")));
    }

    @Test void duplicatePriorNamesAreNotAutomaticallyOnePerson() {
        ObjectNode continuity = continuity(); continuity.withArray("knownCharacters").add(continuity.path("knownCharacters").get(0).deepCopy());
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeIdentityConflict.matchingPrior(candidate(), continuity));
    }

    @Test void samePersonCanRecoverAfterBothImagesIndependentlyAgree() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "supported"));
        ObjectNode receipt = run(setup);
        assertEquals("沈明悦", receipt.path("reading").path("readings").get(0).path("names").get(0).asText());
        assertEquals("沈明月", receipt.path("decisions").get(0).path("canonicalName").asText());
        assertEquals(2, setup.prompts.size());
        assertFalse(setup.prompts.get(1).contains("沈明月")); assertFalse(setup.prompts.get(1).contains("沈明悦"));
        assertTrue(setup.prompts.get(1).contains("samePerson"));
        assertTrue(OutlineWholeEpisodeIdentities.certified(certified(setup.draft, receipt)));
    }

    @Test void distinctPeopleDoNotInheritTheHistoricalName() throws Exception {
        Setup setup = setup(response("沈明悦", "沈明月", "different"));
        ObjectNode receipt = run(setup);
        assertEquals("沈明悦", receipt.path("decisions").get(0).path("canonicalName").asText());
        JsonNode changed = OutlineWholeEpisodeIdentities.applyVerifiedNames(setup.draft, receipt);
        assertTrue(OutlineWholeEpisodeIdentities.certified(certified(changed, receipt)));
    }

    @Test void samePersonWithDifferentReadableCharactersCannotBeResolvedByPriorName() throws Exception {
        Setup setup = setup(response("沈明悦", "沈明月", "supported"));
        assertThrows(BusinessException.class, () -> run(setup)); assertEquals(2, setup.prompts.size());
    }

    @Test void namesAgreeButUncertainPersonRelationStillBlocksWriting() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "uncertain"));
        assertThrows(BusinessException.class, () -> run(setup)); assertEquals(2, setup.prompts.size());
    }

    @Test void matchingFacesAndNamesDoNotProveThatTheSubtitleNamesThoseFaces() throws Exception {
        for (int index : List.of(0, 1)) {
            ObjectNode answer = response("沈明月", "沈明月", "supported");
            ((ObjectNode) answer.path("referentChecks").get(index)).put("status", "uncertain")
                    .put("evidence", "镜头中的女子与另一张相同，但这句可能在提及画外人");
            Setup setup = setup(answer); assertThrows(BusinessException.class, () -> run(setup));
        }
    }

    @Test void bothReferentsMustBeIndependentlyChecked() throws Exception {
        ObjectNode answer = response("沈明月", "沈明月", "supported");
        ((ArrayNode) answer.path("referentChecks")).remove(1);
        Setup setup = setup(answer); assertThrows(BusinessException.class, () -> run(setup));
        answer = response("沈明月", "沈明月", "supported");
        ((ObjectNode) answer.path("referentChecks").get(1)).put("inputId", "identity-native-1");
        Setup duplicate = setup(answer); assertThrows(BusinessException.class, () -> run(duplicate));
    }

    @Test void priorRegisteredNeighboringFramesAreAttachedAndBound() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "supported"));
        ObjectNode oldFrame = (ObjectNode) setup.continuity.path("knownCharacters").get(0).path("identityEvidence").path("nativeAnchor").path("frame");
        byte[] bytes = Files.readAllBytes(setup.files.path("job/whole-episode-media/prior.jpg"));
        Files.write(setup.files.path("job/whole-episode-media/prior-before.jpg"), bytes);
        oldFrame.putArray("contextFrames").add(frame("prior-context", "job/whole-episode-media/prior-before.jpg", digest(bytes), 33));
        ObjectNode receipt = run(setup); JsonNode proof = receipt.path("decisions").get(0).path("conflictReview");
        assertEquals(1, proof.path("priorContextFrames").size());
        assertTrue(setup.prompts.get(1).contains("identity-prior-context-1-0"));
        assertTrue(OutlineWholeEpisodeIdentities.certified(certified(setup.draft, receipt)));
        ((ObjectNode) proof.path("priorContextFrames").get(0)).put("timestampSeconds", 32); resign(receipt);
        assertFalse(OutlineWholeEpisodeIdentities.certified(certified(setup.draft, receipt)));
    }

    @Test void restoredProofCannotTurnUncertainReferentIntoAValidName() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "supported")); ObjectNode receipt = run(setup);
        ObjectNode proof = (ObjectNode) receipt.path("decisions").get(0).path("conflictReview");
        ((ObjectNode) proof.path("response").path("referentChecks").get(1)).put("status", "uncertain");
        proof.put("responseSha256", hash(proof.path("response"))); resign(receipt);
        assertFalse(OutlineWholeEpisodeIdentities.certified(certified(setup.draft, receipt)));
    }

    @Test void contradictoryPriorImageDoesNotMakeTheOldNameGroundTruth() throws Exception {
        Setup setup = setup(response("沈明悦", "沈明悦", "supported"));
        assertThrows(BusinessException.class, () -> run(setup));
    }

    @Test void distinctSameNamedPeopleCannotBeMergedByName() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "different"));
        assertThrows(BusinessException.class, () -> run(setup));
    }

    @Test void unreadableIndependentImageDoesNotAdoptEitherSpelling() throws Exception {
        ObjectNode answer = response("沈明月", "沈明月", "supported");
        ObjectNode current = (ObjectNode) answer.path("readings").get(0); current.put("status", "unreadable"); current.putArray("names");
        Setup setup = setup(answer); assertThrows(BusinessException.class, () -> run(setup));
    }

    @Test void multipleNamesCannotBeSelectedByNarrativePreference() throws Exception {
        ObjectNode answer = response("沈明月", "沈明月", "supported");
        ((ObjectNode) answer.path("readings").get(0)).put("identityText", "沈明月与沈明悦").withArray("names").add("沈明悦");
        Setup setup = setup(answer); assertThrows(BusinessException.class, () -> run(setup));
    }

    @Test void missingPriorImageDoesNotFallBackToHistoryText() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "supported"));
        ((ObjectNode) setup.continuity.path("knownCharacters").get(0).path("identityEvidence")).remove("nativeAnchor");
        assertThrows(BusinessException.class, () -> run(setup)); assertEquals(1, setup.prompts.size());
    }

    @Test void changedPriorImageBytesFailBeforeIndependentRequest() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "supported"));
        Files.write(setup.files.path("job/whole-episode-media/prior.jpg"), new byte[]{1, 2, 3});
        assertThrows(BusinessException.class, () -> run(setup)); assertEquals(1, setup.prompts.size());
    }

    @Test void malformedResponseCannotSkipPersonCheck() throws Exception {
        ObjectNode answer = response("沈明月", "沈明月", "supported"); answer.remove("samePerson");
        Setup setup = setup(answer); assertThrows(BusinessException.class, () -> run(setup));
    }

    @Test void restoreRejectsRemovedConflictProofEvenWithUpdatedDecisionHashes() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "supported")); ObjectNode receipt = run(setup);
        ((ObjectNode) receipt.path("decisions").get(0)).remove("conflictReview"); resign(receipt);
        assertFalse(OutlineWholeEpisodeIdentities.certified(certified(setup.draft, receipt)));
    }

    @Test void restoreRejectsAlteredPersonDecisionEvenWithUpdatedResponseAndDecisionHashes() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "supported")); ObjectNode receipt = run(setup);
        ObjectNode conflict = (ObjectNode) receipt.path("decisions").get(0).path("conflictReview");
        ((ObjectNode) conflict.path("response")).put("samePerson", "uncertain"); conflict.put("responseSha256", hash(conflict.path("response")));
        resign(receipt); assertFalse(OutlineWholeEpisodeIdentities.certified(certified(setup.draft, receipt)));
    }

    @Test void restoreRejectsChangedPriorBindingEvenWithUpdatedDecisionHashes() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "supported")); ObjectNode receipt = run(setup);
        ((ObjectNode) receipt.path("decisions").get(0).path("matchedPriorEvidence")).put("evidenceId", "f".repeat(64));
        resign(receipt); assertFalse(OutlineWholeEpisodeIdentities.certified(certified(setup.draft, receipt)));
    }

    @Test void restoreRejectsDifferentSourceConfigurationAndCandidateBinding() throws Exception {
        for (String field : List.of("sourceSha256", "configuration", "candidateSha256", "initialReadingSha256", "currentFrameSha256")) {
            Setup setup = setup(response("沈明月", "沈明月", "supported")); ObjectNode receipt = run(setup);
            ((ObjectNode) receipt.path("decisions").get(0).path("conflictReview")).put(field, "f".repeat(64));
            resign(receipt); assertFalse(OutlineWholeEpisodeIdentities.certified(certified(setup.draft, receipt)), field);
        }
    }

    @Test void restoreRejectsReplacedNativeFrameAndForeignStage() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "supported")); ObjectNode receipt = run(setup);
        ((ObjectNode) receipt.path("decisions").get(0).path("conflictReview").path("nativeFrames").get(1)).put("sourceSha256", "f".repeat(64));
        resign(receipt); assertFalse(OutlineWholeEpisodeIdentities.certified(certified(setup.draft, receipt)));
        receipt = run(setup); ((ObjectNode) receipt.path("decisions").get(0).path("conflictReview")).put("stageKey", "whole-review-5-identity-conflict-" + "a".repeat(40));
        resign(receipt); assertFalse(OutlineWholeEpisodeIdentities.certified(certified(setup.draft, receipt)));
    }

    @Test void nativeImageAnchorSurvivesVerifiedPriorInheritance() throws Exception {
        Setup setup = setup(response("沈明月", "沈明月", "supported")); ObjectNode receipt = run(setup);
        JsonNode decision = receipt.path("decisions").get(0);
        ObjectNode evidence = OutlineWholeEpisodeIdentities.continuityEvidence(receipt, decision);
        assertEquals(4, evidence.path("nativeAnchor").path("episode").asInt());
        assertEquals(receipt.path("frames").get(0), evidence.path("nativeAnchor").path("frame"));
        ObjectNode inherited = JSON.objectNode().put("status", "prior-confirmed").put("sourceType", "verified-prior")
                .put("canonicalName", "沈明月").put("evidenceId", "b".repeat(64)).put("rootEvidenceId", decision.path("evidenceId").asText());
        inherited.set("nativeAnchor", evidence.path("nativeAnchor"));
        assertEquals(evidence.path("nativeAnchor"), OutlineWholeEpisodeIdentities.continuityEvidence(receipt, inherited).path("nativeAnchor"));
    }

    @Test void realEpisodeFourWrongReadingTriggersConflictAgainstCertifiedEpisodeOne() throws Exception {
        try (var input = getClass().getResourceAsStream("/outline-identity-conflict/real-ep4-step22.json")) {
            assertNotNull(input); JsonNode real = MAPPER.readTree(input);
            assertTrue(OutlineWholeEpisodeIdentityConflict.requiresReview(real.path("candidate"), real.path("initialReading"), real.path("priorEvidence")));
            assertEquals("3db85dc449a11584e8ec5e533a32754b2489ef5d8503595f15a91a94c05cd26d", real.path("currentFrameSha256").asText());
            assertEquals("67eb78773da73206f827562d8cfd639a1d8d01303b9306bf5a6403460cb7ca2a", real.path("priorEvidence").path("nativeAnchor").path("frame").path("sourceSha256").asText());
        }
    }

    private Setup setup(JsonNode response) throws Exception {
        OutlineWorkflowFiles files = new OutlineWorkflowFiles(MAPPER, temp.toString());
        Files.createDirectories(files.path("job/whole-episode-media")); Files.write(files.path("job/source.mp4"), new byte[]{1, 2, 3, 4});
        byte[] jpeg; try (ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            ImageIO.write(new BufferedImage(8, 8, BufferedImage.TYPE_INT_RGB), "jpg", output); jpeg = output.toByteArray();
        }
        Files.write(files.path("job/whole-episode-media/current.jpg"), jpeg); Files.write(files.path("job/whole-episode-media/prior.jpg"), jpeg);
        ObjectNode current = frame("identity-native-1", "job/whole-episode-media/current.jpg", digest(jpeg), 27);
        ObjectNode previous = frame("identity-native-1", "job/whole-episode-media/prior.jpg", digest(jpeg), 34);
        ObjectNode continuity = continuity();
        ObjectNode anchor = ((ObjectNode) continuity.path("knownCharacters").get(0).path("identityEvidence")).putObject("nativeAnchor")
                .put("episode", 1).put("videoSha256", "b".repeat(64)).put("sourceType", "subtitle"); anchor.set("frame", previous);
        ObjectNode context = JSON.objectNode().put("videoEndSeconds", 40); context.putArray("images").addObject().putArray("frames").add(current);
        ObjectNode payload = JSON.objectNode(); payload.putObject("videos").putObject("4").put("path", "job/source.mp4");
        OutlineJob job = new OutlineJob("job", 1, 1, "original", "running", "", "", null, 1L, payload, null, null, null, "worker", null);
        OutlineWorkflowStore store = mock(OutlineWorkflowStore.class); OutlineWorkflowModelRunner models = mock(OutlineWorkflowModelRunner.class);
        List<String> prompts = new ArrayList<>();
        when(models.run(any(), anyString(), anyString(), anyList(), any())).thenAnswer(call -> {
            prompts.add(call.getArgument(2)); UnaryOperator<JsonNode> validate = call.getArgument(4);
            ObjectNode initial = JSON.objectNode().put("kind", "identity_reading"); initial.putArray("readings").add(read("identity-native-1", "沈明悦"));
            return validate.apply(call.<String>getArgument(1).contains("-identity-conflict-") ? response : initial);
        });
        ObjectNode draft = JSON.objectNode().put("kind", "original").put("title", "合成剧目");
        draft.putArray("characters").addObject().put("id", 1).put("name", "沈明月").put("identity", "沈明月是与男子交谈的女子")
                .put("traits", "").put("arc", "").put("outcome", "");
        draft.putArray("episodes").addObject().put("episode", 4).put("content", "沈明月离开").put("summary", "沈明月离开").put("synopsis", "沈明月离开");
        draft.putArray("events"); draft.putArray("notes");
        return new Setup(files, new OutlineWholeEpisodeIdentities(files, store, models), job,
                new Prepared("synthetic", context, List.of(), digest(new byte[]{1, 2, 3, 4}), false), draft, continuity, prompts);
    }
    private ObjectNode run(Setup setup) throws Exception {
        return setup.identities.verify(setup.job, 4, setup.material, setup.draft, JSON.arrayNode().add(candidate()), setup.continuity, "synthetic-config").receipt();
    }
    private static ObjectNode certified(JsonNode draft, JsonNode receipt) {
        ObjectNode result = draft.deepCopy(); ObjectNode outer = result.putObject("wholeReviewReceipt").put("sourceSha256", receipt.path("sourceSha256").asText());
        outer.set("identities", OutlineWholeEpisodeIdentities.certifiedReceipt(draft, receipt)); return result;
    }
    private static void resign(ObjectNode receipt) {
        for (JsonNode row : receipt.path("decisions")) { ObjectNode decision = (ObjectNode) row; decision.remove("evidenceId"); decision.put("evidenceId", hash(decision)); }
        receipt.put("decisionsSha256", hash(receipt.path("decisions")));
    }
    private static ObjectNode candidate() {
        return JSON.objectNode().put("characterId", 1).put("name", "沈明月").put("sourceType", "subtitle")
                .put("timestampSeconds", 27).put("roleName", "女子").put("priorEvidenceId", "");
    }
    private static ObjectNode prior() {
        return JSON.objectNode().put("name", "沈明月").put("status", "subtitle-confirmed").put("evidenceId", "a".repeat(64)).put("rootEvidenceId", "a".repeat(64));
    }
    private static ObjectNode continuity() {
        ObjectNode value = JSON.objectNode(), evidence = prior(); evidence.remove("name");
        value.putArray("knownCharacters").addObject().put("name", "沈明月").set("identityEvidence", evidence); return value;
    }
    private static ObjectNode read(String id, String name) {
        ObjectNode value = JSON.objectNode().put("inputId", id).put("status", "readable").put("identityText", name + "请过来").put("evidence", "原图字幕原字");
        value.putArray("names").add(name); return value;
    }
    private static ObjectNode response(String current, String prior, String relation) {
        ObjectNode value = JSON.objectNode().put("kind", "identity_conflict_review").put("characterId", 1).put("samePerson", relation)
                .put("evidence", "依据两张原图中的衣着与当前连续镜头的称呼回应核对主体");
        value.putArray("readings").add(read("identity-native-1", current)).add(read("identity-prior-1", prior));
        ArrayNode checks = value.putArray("referentChecks");
        checks.addObject().put("inputId", "identity-native-1").put("status", "supported").put("evidence", "本集当面呼叫后该女子转身回应，明确所指");
        checks.addObject().put("inputId", "identity-prior-1").put("status", "supported").put("evidence", "前集姓名自述及邻帧相应指认明确所指");
        return value;
    }
    private static ObjectNode frame(String id, String ref, String sha, double time) {
        return JSON.objectNode().put("inputId", id).put("characterId", 1).put("sourceRef", ref).put("sourceSha256", sha)
                .put("timestampSeconds", time).put("width", 8).put("height", 8).put("nativeResolution", true);
    }
    private static String hash(JsonNode value) { return OutlineWorkflowCheckpoints.fingerprint(value.toString()); }
    private static String digest(byte[] value) throws Exception { return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(value)); }
    private record Setup(OutlineWorkflowFiles files, OutlineWholeEpisodeIdentities identities, OutlineJob job, Prepared material,
            ObjectNode draft, ObjectNode continuity, List<String> prompts) { }
}
