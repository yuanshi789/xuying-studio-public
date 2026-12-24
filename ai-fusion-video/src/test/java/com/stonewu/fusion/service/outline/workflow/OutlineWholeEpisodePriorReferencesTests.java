package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Prepared;
import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.Test;

import java.io.InputStream;
import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

@Disabled("Public release excludes private regression fixtures")
class OutlineWholeEpisodePriorReferencesTests {
    private static final ObjectMapper J = new ObjectMapper();
    private static final String NAME = "测试实名";
    private static final String SHA = "a".repeat(64);

    @Test void modelSelectsAShortReferenceAndCodeBindsTheExactUnchangedEvidence() {
        ObjectNode prior = continuity(), wire = candidate(NAME, "verified-prior", "P1", "女子");
        JsonNode priorBefore = prior.deepCopy(), wireBefore = wire.deepCopy();
        ObjectNode normalized = OutlineWholeEpisodePriorReferences.expandResponse(wire, prior);
        assertEquals(SHA, row(normalized).path("priorEvidenceId").asText());
        assertFalse(row(normalized).has("priorEvidenceRef"));
        validateCandidates(normalized, prior);
        assertEquals(priorBefore, prior);
        assertEquals(wireBefore, wire);
    }

    @Test void projectionHidesHashesAndOnlyAssignsReferencesToConfirmedRealNames() {
        ObjectNode prior = continuity();
        prior.withArray("knownCharacters").insert(0, known("女孩", "role-only", "b".repeat(64)));
        prior.withArray("knownCharacters").add(known("待核人", "uncertain", "c".repeat(64)));
        prior.withArray("knownCharacters").add(known("第二实名", "prior-confirmed", "d".repeat(64)));
        ObjectNode view = OutlineWholeEpisodePriorReferences.modelContinuity(prior);
        assertFalse(view.toString().contains(SHA));
        assertFalse(view.toString().contains("rootEvidenceId"));
        assertFalse(view.path("knownCharacters").get(0).path("identityEvidence").has("referenceId"));
        assertEquals("P1", view.path("knownCharacters").get(1).path("identityEvidence").path("referenceId").asText());
        assertFalse(view.path("knownCharacters").get(2).path("identityEvidence").has("referenceId"));
        assertEquals("P2", view.path("knownCharacters").get(3).path("identityEvidence").path("referenceId").asText());
        assertEquals(SHA, prior.path("knownCharacters").get(1).path("identityEvidence").path("evidenceId").asText());
    }

    @Test void unknownAliasesMistypedAliasesAndLongHashesAreRejectedRatherThanGuessed() {
        for (String ref : List.of("", "P2", "P01", "p1", " P1", SHA, SHA.substring(0, 63))) {
            ObjectNode wire = candidate(NAME, "verified-prior", ref, "女子");
            assertThrows(BusinessException.class, () -> OutlineWholeEpisodePriorReferences.expandResponse(wire, continuity()));
        }
    }

    @Test void aliasCannotChangeANameOrAccessANonconfirmedPerson() {
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodePriorReferences.expandResponse(
                candidate("其他姓名", "verified-prior", "P1", "女子"), continuity()));
        ObjectNode prior = continuity();
        ((ObjectNode) prior.path("knownCharacters").get(0).path("identityEvidence")).put("status", "role-only");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodePriorReferences.expandResponse(
                candidate(NAME, "verified-prior", "P1", "女子"), prior));
    }

    @Test void corruptedOrAmbiguousRegistriesDoNotProduceUsableAliases() {
        for (String hash : List.of("", SHA.substring(0, 63), "z".repeat(64))) {
            ObjectNode prior = continuity();
            ((ObjectNode) prior.path("knownCharacters").get(0).path("identityEvidence")).put("evidenceId", hash);
            assertThrows(BusinessException.class, () -> OutlineWholeEpisodePriorReferences.modelContinuity(prior));
        }
        ObjectNode sameName = continuity(); sameName.withArray("knownCharacters").add(known(NAME, "prior-confirmed", "b".repeat(64)));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodePriorReferences.modelContinuity(sameName));
        ObjectNode sameProof = continuity(); sameProof.withArray("knownCharacters").add(known("其他姓名", "prior-confirmed", SHA));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodePriorReferences.modelContinuity(sameProof));
    }

    @Test void aliasResolutionIsScopedToTheCurrentFrozenPrefix() {
        ObjectNode first = continuity(), second = continuity();
        ((ObjectNode) second.path("knownCharacters").get(0).path("identityEvidence")).put("evidenceId", "b".repeat(64));
        ObjectNode wire = candidate(NAME, "verified-prior", "P1", "女子");
        assertEquals(SHA, row(OutlineWholeEpisodePriorReferences.expandResponse(wire, first)).path("priorEvidenceId").asText());
        assertEquals("b".repeat(64), row(OutlineWholeEpisodePriorReferences.expandResponse(wire, second)).path("priorEvidenceId").asText());
        assertNotEquals(OutlineWorkflowCheckpoints.fingerprint(first.toString()), OutlineWorkflowCheckpoints.fingerprint(second.toString()));
    }

    @Test void nonPriorSourcesMustUseAnEmptyReferenceAndKeepTheirStrictSourceRules() {
        ObjectNode role = candidate("女孩", "role", "", "女孩");
        validateCandidates(OutlineWholeEpisodePriorReferences.expandResponse(role, continuity()), continuity());
        for (String type : List.of("role", "subtitle", "nameplate"))
            assertThrows(BusinessException.class, () -> OutlineWholeEpisodePriorReferences.expandResponse(
                    candidate(NAME, type, "P1", "女子"), continuity()));
        ObjectNode fabricatedName = candidate(NAME, "role", "", "女子");
        ObjectNode normalized = OutlineWholeEpisodePriorReferences.expandResponse(fabricatedName, continuity());
        assertThrows(BusinessException.class, () -> validateCandidates(normalized, continuity()));
    }

    @Test void wireContractRejectsInternalFieldsMixedFieldsMissingFieldsAndNontextReferences() {
        ObjectNode old = candidate(NAME, "verified-prior", "P1", "女子");
        row(old).remove("priorEvidenceRef"); row(old).put("priorEvidenceId", SHA);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodePriorReferences.expandResponse(old, continuity()));
        ObjectNode mixed = candidate(NAME, "verified-prior", "P1", "女子"); row(mixed).put("priorEvidenceId", SHA);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodePriorReferences.expandResponse(mixed, continuity()));
        ObjectNode missing = candidate(NAME, "verified-prior", "P1", "女子"); row(missing).remove("roleName");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodePriorReferences.expandResponse(missing, continuity()));
        ObjectNode numeric = candidate(NAME, "verified-prior", "P1", "女子"); row(numeric).put("priorEvidenceRef", 1);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodePriorReferences.expandResponse(numeric, continuity()));
    }

    @Test void understandingHasSeparateWireAndCanonicalCheckpointValidation() {
        ObjectNode wire = candidate(NAME, "verified-prior", "P1", "女子");
        wire.put("kind", "episode_understanding").put("episode", 2).put("title", "协议测试");
        ((ObjectNode) wire.path("characters").get(0)).put("identity", "").put("traits", "").put("arc", "").put("outcome", "");
        ObjectNode unit = wire.putArray("units").addObject().put("id", 1).put("startSeconds", 0).put("endSeconds", 2)
                .putNull("speaker").putNull("originOwner").put("voiceKind", "none").put("timeline", "present")
                .put("status", "supported").put("development", "人物完成有依据的行动").put("evidence", "当前连续画面");
        unit.putArray("subjects").add(1);
        for (String field : List.of("causalLinks", "issues", "evidenceRequests")) wire.putArray(field);
        JsonNode canonical = OutlineWholeEpisodeUnderstanding.response(wire, "协议测试", 2, material(), continuity());
        assertDoesNotThrow(() -> OutlineWholeEpisodeUnderstanding.validate(canonical, "协议测试", 2, material(), continuity()));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.validate(wire, "协议测试", 2, material(), continuity()));
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeUnderstanding.response(canonical, "协议测试", 2, material(), continuity()));
    }

    @Test void bothCandidatePromptsUseTheSameRoleRequirementAndShortReferenceContract() {
        String understanding = OutlineWholeEpisodeUnderstanding.prompt("协议测试", 2, material().context(), continuity());
        ObjectNode draft = J.createObjectNode();
        draft.putArray("episodes").addObject().put("episode", 2).put("summary", "简".repeat(50))
                .put("synopsis", "梗".repeat(200)).put("content", "文".repeat(500));
        String repair = OutlineWholeEpisodePrompts.identityRepair("协议测试", 2, 10, material().context(), continuity(),
                draft, J.createObjectNode(), J.createArrayNode());
        for (String prompt : List.of(understanding, repair)) {
            assertTrue(prompt.contains(OutlineWholeEpisodePriorReferences.instructions()));
            assertTrue(prompt.contains("所有sourceType的roleName"));
            assertTrue(prompt.contains("包括已有实名的verified-prior"));
            assertTrue(prompt.contains("\"referenceId\":\"P1\""));
            assertFalse(prompt.contains(SHA));
        }
    }

    @Test void preservedStepEightAndTenFailuresStillRejectEmptyRolesWithoutInventingOne() throws Exception {
        JsonNode fixture = realFixture(), prior = fixture.path("continuity");
        for (JsonNode item : fixture.path("cases")) if (!item.path("sourceStep").asText().equals("step-17")) {
            ObjectNode old = fromCandidates(item.path("identityCandidates"));
            assertThrows(BusinessException.class, () -> validateCandidates(old, prior));
            ObjectNode wire = selectedReferences(old, prior), normalized = OutlineWholeEpisodePriorReferences.expandResponse(wire, prior);
            assertTrue(normalized.path("identityCandidates").findValuesAsText("roleName").contains(""));
            assertThrows(BusinessException.class, () -> validateCandidates(normalized, prior));
            assertEquals(old.path("identityCandidates"), item.path("identityCandidates"));
        }
    }

    @Test void preservedStepSeventeenUsesTheSelectedReferenceWithoutCopyingATruncatedHash() throws Exception {
        JsonNode fixture = realFixture(), prior = fixture.path("continuity");
        JsonNode item = fixture.path("cases").get(2);
        assertEquals("step-17", item.path("sourceStep").asText());
        ObjectNode old = fromCandidates(item.path("identityCandidates"));
        assertEquals(63, row(old).path("priorEvidenceId").asText().length());
        assertThrows(BusinessException.class, () -> validateCandidates(old, prior));
        ObjectNode wire = selectedReferences(old, prior);
        ObjectNode normalized = OutlineWholeEpisodePriorReferences.expandResponse(wire, prior);
        validateCandidates(normalized, prior);
        assertEquals(64, row(normalized).path("priorEvidenceId").asText().length());
        assertEquals(63, row(old).path("priorEvidenceId").asText().length());
    }

    private static ObjectNode selectedReferences(JsonNode original, JsonNode prior) {
        ObjectNode wire = original.deepCopy();
        JsonNode visible = OutlineWholeEpisodePriorReferences.modelContinuity(prior);
        for (JsonNode candidate : wire.path("identityCandidates")) {
            ObjectNode row = (ObjectNode) candidate; row.remove("priorEvidenceId"); row.put("priorEvidenceRef", "");
            if (row.path("sourceType").asText().equals("verified-prior"))
                for (JsonNode known : visible.path("knownCharacters")) if (known.path("name").equals(row.path("name")))
                    row.put("priorEvidenceRef", known.path("identityEvidence").path("referenceId").asText());
        }
        return wire;
    }

    private static JsonNode realFixture() throws Exception {
        try (InputStream stream = OutlineWholeEpisodePriorReferencesTests.class.getResourceAsStream(
                "/outline-prior-references/real-format-failures.json")) {
            assertNotNull(stream, "Preserved real protocol fixture must be available");
            return J.readTree(stream);
        }
    }

    private static ObjectNode fromCandidates(JsonNode candidates) {
        ObjectNode value = J.createObjectNode(); value.set("identityCandidates", candidates.deepCopy());
        ArrayNode characters = value.putArray("characters");
        for (JsonNode candidate : candidates) characters.addObject().put("id", candidate.path("characterId").asInt())
                .put("name", candidate.path("name").asText());
        return value;
    }

    private static ObjectNode candidate(String name, String type, String ref, String role) {
        ArrayNode candidates = J.createArrayNode();
        candidates.addObject().put("characterId", 1).put("name", name).put("sourceType", type)
                .putNull("timestampSeconds").put("roleName", role).put("priorEvidenceRef", ref);
        return fromCandidates(candidates);
    }

    private static ObjectNode continuity() {
        ObjectNode prior = J.createObjectNode(); prior.putArray("knownCharacters").add(known(NAME, "subtitle-confirmed", SHA));
        return prior;
    }

    private static ObjectNode known(String name, String status, String evidence) {
        ObjectNode value = J.createObjectNode().put("name", name);
        value.putObject("identityEvidence").put("status", status).put("evidenceId", evidence).put("rootEvidenceId", evidence);
        return value;
    }

    private static ObjectNode row(ObjectNode value) { return (ObjectNode) value.path("identityCandidates").get(0); }

    private static Prepared material() {
        ObjectNode context = J.createObjectNode().put("episode", 2).put("durationSeconds", 100).put("videoEndSeconds", 100);
        context.putArray("images");
        return new Prepared("synthetic", context, List.of(), "f".repeat(64), false);
    }

    private static void validateCandidates(JsonNode value, JsonNode prior) {
        OutlineWholeEpisodeIdentities.validateCandidates(value.path("identityCandidates"), value, prior, material());
    }
}
