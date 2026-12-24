package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiMultimodalInputVO;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Prepared;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Window;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.mockito.invocation.InvocationOnMock;

import javax.imageio.ImageIO;
import java.awt.image.BufferedImage;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.UnaryOperator;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Synthetic workflow contracts; no provider, database or real-video claims. */
class OutlineWholeEpisodeOrderedWorkflowTests {
    private static final ObjectMapper J = new ObjectMapper();
    @TempDir Path directory;

    @Test void understandingThenIndependentNameReadingThenWritingThenCompleteReview() throws Exception {
        Fixture fixture = new Fixture(directory, "valid");
        JsonNode result = fixture.run();
        assertEquals(List.of("understanding", "identity", "original", "review"), fixture.generated);
        assertTrue(fixture.writerPrompt.contains("张明"));
        assertTrue(fixture.writerPrompt.contains("episodeUnderstanding"));
        assertTrue(fixture.reviewPrompt.contains("understandingChecks"));
        assertTrue(result.path("wholeReviewReceipt").path("passed").asBoolean());
        assertEquals(1, result.path("wholeReviewReceipt").path("understandingChecks").size());
        assertEquals("张明", result.path("characters").path(0).path("name").asText());
        assertFalse(result.path("wholeReviewReceipt").path("understanding").path("independentlyReviewed").asBoolean());
    }

    @Test void changedSourceStopsBeforeWritingUnverifiedMaterial() throws Exception {
        Fixture fixture = new Fixture(directory, "changed-source");
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(List.of("understanding"), fixture.generated);
        assertEquals(0, fixture.savedFinalCount());
    }

    @Test void ambiguousNamesAreBlockedBeforeAnyWritingRequest() throws Exception {
        Fixture fixture = new Fixture(directory, "blocked-identities");
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(List.of("understanding", "identity"), fixture.generated);
        assertEquals(0, fixture.savedFinalCount());
    }

    @Test void writerCannotReplaceVerifiedNameWithAnUnverifiedName() throws Exception {
        Fixture fixture = new Fixture(directory, "unverified-writer-name");
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(List.of("understanding", "identity", "original"), fixture.generated);
        assertEquals(0, fixture.savedFinalCount());
    }

    @Test void missingUnderstandingReviewCannotProduceCompletedEpisode() throws Exception {
        Fixture fixture = new Fixture(directory, "missing-understanding-check");
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(0, fixture.savedFinalCount());
    }

    @Test void plainLengthRepairIsAfterFactReviewAndDoesNotSpendFactBudget() throws Exception {
        Fixture fixture = new Fixture(directory, "length");
        JsonNode result = fixture.run(), receipt = result.path("wholeReviewReceipt");
        assertEquals(List.of("understanding", "identity", "original", "review", "length", "review"), fixture.generated);
        assertEquals(0, receipt.path("contentRepairRounds").asInt(-1));
        assertEquals(1, receipt.path("lengthRepairRounds").asInt(-1));
        assertTrue(receipt.path("passed").asBoolean());
        assertEquals(500, OutlineWorkflowLengthRepair.count(result.path("episodes").path(0).path("content").asText()));
    }

    @Test void twoFactualRepairsStillLeaveIndependentLengthBudgetAndReview() throws Exception {
        Fixture fixture = new Fixture(directory, "two-facts-then-length");
        JsonNode result = fixture.run(), receipt = result.path("wholeReviewReceipt");
        assertEquals(2, receipt.path("contentRepairRounds").asInt(-1));
        assertEquals(1, receipt.path("lengthRepairRounds").asInt(-1));
        assertEquals(2, fixture.generated.stream().filter("repair"::equals).count());
        assertEquals(1, fixture.generated.stream().filter("length"::equals).count());
        assertEquals(4, fixture.generated.stream().filter("review"::equals).count());
        assertTrue(receipt.path("passed").asBoolean());
        assertTrue(fixture.reviewedCarriedIssues >= 2);
    }

    @Test void modelFalsePassCannotBypassDeterministicLengthChecks() throws Exception {
        Fixture fixture = new Fixture(directory, "false-length-pass");
        JsonNode result = fixture.run();
        assertTrue(fixture.generated.contains("length"));
        assertEquals(500, OutlineWorkflowLengthRepair.count(result.path("episodes").path(0).path("content").asText()));
        assertTrue(result.path("wholeReviewReceipt").path("lengthChecks").path("content").path("passed").asBoolean());
    }

    @Test void stillShortLengthOutputNeverGetsAFinalReceipt() throws Exception {
        Fixture fixture = new Fixture(directory, "length-still-short");
        BusinessException error = assertThrows(BusinessException.class, fixture::run);
        assertTrue(error.getMessage().contains("字数"));
        assertEquals(0, fixture.savedFinalCount());
        assertEquals(1, fixture.generated.stream().filter("review"::equals).count());
    }

    @Test void lengthExpansionMustBeRecheckedForNewFactualErrors() throws Exception {
        Fixture fixture = new Fixture(directory, "length-new-fact");
        JsonNode result = fixture.run();
        assertEquals(1, fixture.generated.stream().filter("length"::equals).count());
        assertFalse(result.path("wholeReviewReceipt").path("passed").asBoolean());
        assertFalse(result.path("qualityWarnings").isEmpty());
        assertEquals(2, result.path("wholeReviewReceipt").path("contentRepairRounds").asInt());
    }

    @Test void repetitionNearTheMinimumUsesOneFieldRepairAndIndependentReview() throws Exception {
        Fixture fixture = new Fixture(directory, "style-low-slack");
        JsonNode result = fixture.run();
        assertTrue(result.path("wholeReviewReceipt").path("passed").asBoolean());
        assertEquals(1, fixture.repairCount);
        assertEquals(0, fixture.localRepairCount);
        assertTrue(fixture.lastRepairPrompt.contains("允许重组这个受影响字段"));
        assertEquals(2, fixture.reviewCount);
    }

    @Test void finalStyleBudgetMayRewriteTheAffectedFieldButCannotHideANewFact() throws Exception {
        for (String mode : List.of("two-facts-then-style-low-slack", "two-facts-then-style-low-slack-new-fact")) {
            Fixture fixture = new Fixture(directory.resolve(mode), mode);
            JsonNode result = fixture.run(), receipt = result.path("wholeReviewReceipt");
            assertEquals(3, fixture.repairCount);
            assertEquals(2, fixture.localRepairCount);
            assertEquals(4, fixture.reviewCount);
            assertTrue(receipt.path("stylePolishUsed").asBoolean());
            assertEquals(!mode.endsWith("new-fact"), receipt.path("passed").asBoolean());
            assertTrue(fixture.lastRepairPrompt.contains("允许重组这个受影响字段"));
        }
    }

    @Test void uncertainAttributionIsSupplementedAndUnderstoodAgainBeforeNamesOrWriting() throws Exception {
        Fixture fixture = new Fixture(directory, "uncertain-frames");
        JsonNode result = fixture.run();
        assertEquals(List.of("understanding", "frames", "understanding", "identity", "original", "review"), fixture.activity);
        assertEquals(2, fixture.understandingCount);
        assertEquals(1, fixture.frameSupplementCalls);
        assertTrue(fixture.secondUnderstandingHadFrames);
        assertTrue(fixture.firstReviewedNotes.isEmpty());
        assertTrue(result.path("wholeReviewReceipt").path("passed").asBoolean());
    }

    @Test void transcriptRequestUsesAudioBeforeReunderstandingAndNeverPretendsItWasAFrameRequest() throws Exception {
        Fixture fixture = new Fixture(directory, "uncertain-audio");
        assertTrue(fixture.run().path("wholeReviewReceipt").path("passed").asBoolean());
        assertEquals(List.of("understanding", "audio", "understanding", "identity", "original", "review"), fixture.activity);
        assertEquals(0, fixture.frameSupplementCalls);
        assertEquals(1, fixture.audioSupplementCalls);
        assertTrue(fixture.secondUnderstandingHadAudio);
    }

    @Test void combinedEvidenceIsCompleteBeforeTheSingleReunderstandingRequest() throws Exception {
        Fixture fixture = new Fixture(directory, "uncertain-both");
        assertTrue(fixture.run().path("wholeReviewReceipt").path("passed").asBoolean());
        assertEquals(List.of("understanding", "frames", "audio", "understanding", "identity", "original", "review"), fixture.activity);
        assertTrue(fixture.secondUnderstandingHadFrames);
        assertTrue(fixture.secondUnderstandingHadAudio);
        assertEquals(2, fixture.understandingCount);
    }

    @Test void unresolvedAttributionAfterEvidenceCannotReachNamesWritingOrAFinalReceipt() throws Exception {
        Fixture fixture = new Fixture(directory, "uncertain-unresolved");
        BusinessException error = assertThrows(BusinessException.class, fixture::run);
        assertTrue(error.getMessage().contains("归属"));
        assertEquals(List.of("understanding", "frames", "understanding"), fixture.activity);
        assertEquals(0, fixture.savedFinalCount());
        int requests = fixture.generated.size();
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(requests, fixture.generated.size());
        assertEquals(1, fixture.materializedFrames);
    }

    @Test void changedSupplementSourceCannotBeFedToTheSecondUnderstanding() throws Exception {
        Fixture fixture = new Fixture(directory, "uncertain-mismatched-source");
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(List.of("understanding", "frames"), fixture.activity);
        assertEquals(1, fixture.understandingCount);
        assertEquals(0, fixture.savedFinalCount());
    }

    @Test void stopAfterFrameCheckpointResumesWithoutRepeatingDecodeOrFirstUnderstanding() throws Exception {
        Fixture fixture = new Fixture(directory, "uncertain-stop-after-frames");
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(List.of("understanding", "frames"), fixture.activity);
        fixture.stopped.set(false);
        assertTrue(fixture.run().path("wholeReviewReceipt").path("passed").asBoolean());
        assertEquals(List.of("understanding", "frames", "understanding", "identity", "original", "review"), fixture.activity);
        // The media API is replayed; its existing evidence checkpoint is loaded, not decoded again.
        assertEquals(2, fixture.frameSupplementCalls);
        assertEquals(1, fixture.materializedFrames);
        assertEquals(2, fixture.understandingCount);
    }

    @Test void changedSourceAfterStopCannotReuseAnOldSupplementCheckpoint() throws Exception {
        Fixture fixture = new Fixture(directory, "uncertain-stop-after-frames");
        assertThrows(BusinessException.class, fixture::run);
        Files.writeString(directory.resolve("job/source.mp4"), "different video after stop");
        fixture.stopped.set(false);
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(List.of("understanding", "frames"), fixture.activity);
        assertEquals(1, fixture.materializedFrames);
        assertEquals(0, fixture.savedFinalCount());
    }

    @Test void stopAfterResolvedUnderstandingReusesBothUnderstandingCheckpoints() throws Exception {
        Fixture fixture = new Fixture(directory, "uncertain-stop-after-resolved");
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(List.of("understanding", "frames", "understanding"), fixture.activity);
        fixture.stopped.set(false);
        assertTrue(fixture.run().path("wholeReviewReceipt").path("passed").asBoolean());
        assertEquals(2, fixture.understandingCount);
        assertEquals(1, fixture.materializedFrames);
        assertEquals(1, fixture.generated.stream().filter("original"::equals).count());
    }

    @Test void completedEvidenceReplayDoesNotResubmitModelsOrRematerializeFramesAndAudio() throws Exception {
        Fixture fixture = new Fixture(directory, "uncertain-both");
        JsonNode first = fixture.run();
        int requests = fixture.generated.size();
        assertEquals(first, fixture.run());
        assertEquals(requests, fixture.generated.size());
        assertEquals(1, fixture.materializedFrames);
        assertEquals(1, fixture.materializedAudio);
        assertEquals(1, fixture.savedFinalCount());
    }

    @Test void tamperedResolvedUnderstandingIsRevalidatedBeforeReusingACompletedDraft() throws Exception {
        Fixture fixture = new Fixture(directory, "uncertain-frames");
        fixture.run();
        ObjectNode resolved = (ObjectNode) fixture.steps.entrySet().stream()
                .filter(entry -> entry.getKey().contains("-understanding-")
                        && entry.getValue().path("units").path(0).path("status").asText().equals("supported"))
                .findFirst().orElseThrow().getValue();
        ((ObjectNode) resolved.path("units").path(0)).put("status", "uncertain").putNull("speaker");
        resolved.withArray("issues").addObject().put("unitId", 1).put("question", "恢复后仍不明确的发话归属");
        fixture.evidenceRequest(resolved, "frames");
        int requests = fixture.generated.size();
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(requests, fixture.generated.size());
        assertEquals(1, fixture.materializedFrames);
    }

    @Test void laterReviewCannotSpendAttributionFrameAndAudioBudgetsAgain() throws Exception {
        Fixture fixture = new Fixture(directory, "uncertain-repeat-evidence");
        JsonNode result = fixture.run();
        assertFalse(result.path("wholeReviewReceipt").path("passed").asBoolean());
        assertEquals(1, fixture.frameSupplementCalls);
        assertEquals(1, fixture.audioSupplementCalls);
        assertEquals(2, fixture.understandingCount);
        assertEquals(2, fixture.repairCount);
    }

    @Test void repairCannotReassignStableCharacterIdsToDifferentPeople() throws Exception {
        Fixture fixture = new Fixture(directory, "reordered-identities");
        assertThrows(BusinessException.class, fixture::run);
        assertTrue(fixture.generated.contains("repair"));
        assertEquals(0, fixture.savedFinalCount());
    }

    @Test void repairCannotAddAPersonOutsideTheReviewedUnderstandingPlan() throws Exception {
        Fixture fixture = new Fixture(directory, "added-character");
        assertThrows(BusinessException.class, fixture::run);
        assertTrue(fixture.generated.contains("repair"));
        assertEquals(0, fixture.savedFinalCount());
    }

    @Test void unnamedRelationsCannotSilentlySwapStableUnderstandingIds() throws Exception {
        Fixture fixture = new Fixture(directory, "reordered-role-identities");
        assertThrows(BusinessException.class, fixture::run);
        assertTrue(fixture.generated.contains("repair"));
        assertEquals(0, fixture.savedFinalCount());
    }

    @Test void unnamedPersonMayGainVerifiedNameWithoutLosingAttributionId() throws Exception {
        Fixture fixture = new Fixture(directory, "role-to-name");
        JsonNode result = fixture.run();
        assertTrue(result.path("wholeReviewReceipt").path("passed").asBoolean());
        JsonNode understanding = result.path("wholeReviewReceipt").path("understanding");
        assertEquals(1, understanding.path("units").path(0).path("speaker").asInt());
        assertEquals("张明", understanding.path("characters").path(0).path("name").asText());
        assertEquals("张明", understanding.path("verifiedNames").path(0).path("canonicalName").asText());
        assertEquals("张明", result.path("characters").path(0).path("name").asText());
    }

    @Test void stopAfterUnderstandingThenResumeKeepsTheSavedUnderstanding() throws Exception {
        Fixture fixture = new Fixture(directory, "stop-after-understanding");
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(List.of("understanding"), fixture.generated);
        assertEquals(0, fixture.savedFinalCount());
        fixture.stopped.set(false);
        assertTrue(fixture.run().path("wholeReviewReceipt").path("passed").asBoolean());
        assertEquals(1, fixture.generated.stream().filter("understanding"::equals).count());
    }

    @Test void stopAfterWriteThenResumeReusesNamesAndProseButStillReviews() throws Exception {
        Fixture fixture = new Fixture(directory, "stop-after-original");
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(List.of("understanding", "identity", "original"), fixture.generated);
        assertEquals(0, fixture.savedFinalCount());
        fixture.stopped.set(false);
        assertTrue(fixture.run().path("wholeReviewReceipt").path("passed").asBoolean());
        assertEquals(List.of("understanding", "identity", "original", "review"), fixture.generated);
    }

    @Test void completedReplayDoesNotResetRepairBudgetOrResubmitModels() throws Exception {
        Fixture fixture = new Fixture(directory, "two-facts-then-length");
        JsonNode first = fixture.run();
        int requests = fixture.generated.size();
        assertEquals(first, fixture.run());
        assertEquals(requests, fixture.generated.size());
        assertEquals(1, fixture.savedFinalCount());
    }

    @Test void wireReferencesAreCanonicalizedBeforeSavingAndCanonicalCheckpointsReplay() throws Exception {
        Fixture fixture = new Fixture(directory, "valid");
        JsonNode first = fixture.run();
        JsonNode candidate = fixture.steps.entrySet().stream()
                .filter(entry -> entry.getKey().contains("-understanding-"))
                .findFirst().orElseThrow().getValue().path("identityCandidates").path(0);
        assertTrue(candidate.has("priorEvidenceId"));
        assertEquals("", candidate.path("priorEvidenceId").asText());
        assertFalse(candidate.has("priorEvidenceRef"));
        int requests = fixture.generated.size();
        assertEquals(first, fixture.run());
        assertEquals(requests, fixture.generated.size());
    }

    @Test void providerCannotReturnAnInternalEvidenceIdInsteadOfTheWireContract() throws Exception {
        Fixture fixture = new Fixture(directory, "wire-internal-evidence-id");
        BusinessException error = assertThrows(BusinessException.class, fixture::run);
        assertTrue(error.getMessage().contains("priorEvidenceRef"));
        assertEquals(List.of("understanding"), fixture.generated);
        assertEquals(0, fixture.savedFinalCount());
    }

    @Test void replacingASavedCanonicalCandidateWithWireFieldsCannotBypassCheckpointValidation() throws Exception {
        Fixture fixture = new Fixture(directory, "valid");
        fixture.run();
        ObjectNode candidate = (ObjectNode) fixture.steps.entrySet().stream()
                .filter(entry -> entry.getKey().contains("-understanding-"))
                .findFirst().orElseThrow().getValue().path("identityCandidates").path(0);
        candidate.remove("priorEvidenceId");
        candidate.put("priorEvidenceRef", "");
        int requests = fixture.generated.size();
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(requests, fixture.generated.size());
    }

    @Test void completedIdentityRepairReusesCanonicalCandidatesWithoutReinterpretingWireFields() throws Exception {
        Fixture fixture = new Fixture(directory, "role-to-name");
        JsonNode first = fixture.run();
        JsonNode repaired = fixture.steps.values().stream()
                .filter(value -> value.has("draft") && value.has("identityCandidates"))
                .findFirst().orElseThrow();
        assertTrue(repaired.path("identityCandidates").path(0).has("priorEvidenceId"));
        assertFalse(repaired.path("identityCandidates").path(0).has("priorEvidenceRef"));
        int requests = fixture.generated.size();
        assertEquals(first, fixture.run());
        assertEquals(requests, fixture.generated.size());
    }

    @Test void tamperedSavedUnderstandingCannotBypassReplayValidation() throws Exception {
        Fixture fixture = new Fixture(directory, "valid");
        fixture.run();
        JsonNode understanding = fixture.steps.entrySet().stream().filter(entry -> entry.getKey().contains("-understanding-"))
                .findFirst().orElseThrow().getValue();
        ((ObjectNode) understanding.path("units").path(0)).put("speaker", 77);
        int requests = fixture.generated.size();
        assertThrows(BusinessException.class, fixture::run);
        assertEquals(requests, fixture.generated.size());
    }

    @Test void qualityRetryRefreshesOnlyFailedRepairAndKeepsUnderstandingNamesAndDraft() throws Exception {
        Fixture fixture = new Fixture(directory, "retry-failed");
        JsonNode failed = fixture.run();
        assertFalse(failed.path("wholeReviewReceipt").path("passed").asBoolean());
        long repairs = fixture.generated.stream().filter("repair"::equals).count();
        fixture.retryWith(failed, 1, false);
        JsonNode corrected = fixture.run();
        assertTrue(corrected.path("wholeReviewReceipt").path("passed").asBoolean());
        assertEquals(repairs + 1, fixture.generated.stream().filter("repair"::equals).count());
        for (String stage : List.of("understanding", "identity", "original"))
            assertEquals(1, fixture.generated.stream().filter(stage::equals).count());
        assertEquals(2, fixture.savedFinalCount());
    }

    @Test void deliveryGateFailureAlsoRefreshesRepairWhenReceiptMapIsAbsent() throws Exception {
        Fixture fixture = new Fixture(directory, "retry-failed");
        JsonNode failed = fixture.run();
        fixture.retryWith(failed, 1, true);
        assertTrue(fixture.run().path("wholeReviewReceipt").path("passed").asBoolean());
        assertEquals(1, fixture.generated.stream().filter("original"::equals).count());
    }

    @Test void passedEpisodeIsNotRegeneratedWhenAnotherEpisodeNeedsRetry() throws Exception {
        Fixture fixture = new Fixture(directory, "valid");
        JsonNode passed = fixture.run();
        int requests = fixture.generated.size();
        fixture.retryWith(passed, 1, false);
        assertEquals(passed, fixture.run());
        assertEquals(requests, fixture.generated.size());
        assertEquals(1, fixture.savedFinalCount());
    }

    @Test void episodeFixedOnFirstRetryCannotFallBackToOldFailureOnNextJobRetry() throws Exception {
        Fixture fixture = new Fixture(directory, "retry-failed");
        JsonNode failed = fixture.run();
        fixture.retryWith(failed, 1, false);
        JsonNode corrected = fixture.run();
        assertTrue(corrected.path("wholeReviewReceipt").path("passed").asBoolean());
        int requests = fixture.generated.size();
        fixture.retryWith(corrected, 2, false);
        assertEquals(corrected, fixture.run());
        assertEquals(requests, fixture.generated.size());
        assertEquals(2, fixture.savedFinalCount());
    }

    private static final class Fixture {
        final Path directory;
        final String mode;
        final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
        final OutlineWorkflowModelRunner models = mock(OutlineWorkflowModelRunner.class);
        final AtomicBoolean stopped = new AtomicBoolean();
        final Map<String, JsonNode> steps = new HashMap<>();
        final List<String> generated = new ArrayList<>();
        final List<String> activity = new ArrayList<>();
        final Map<String, Prepared> evidenceCheckpoints = new HashMap<>();
        final OutlineWholeEpisodeWorkflow workflow;
        final String sourceHash;
        final List<String> firstReviewedNotes = new ArrayList<>();
        String writerPrompt = "", reviewPrompt = "", lastRepairPrompt = "";
        int reviewCount, repairCount, localRepairCount, reviewedCarriedIssues;
        int understandingCount, frameSupplementCalls, audioSupplementCalls, materializedFrames, materializedAudio;
        boolean secondUnderstandingHadFrames, secondUnderstandingHadAudio;
        int qualityRevision, retryEpoch;
        JsonNode previousJobResult;

        Fixture(Path directory, String mode) throws Exception {
            this.directory = directory; this.mode = mode;
            Files.createDirectories(directory.resolve("job/whole-episode-media"));
            Files.writeString(directory.resolve("job/source.mp4"), "synthetic source, not actual video");
            sourceHash = digest(directory.resolve("job/source.mp4"));
            Path frame = directory.resolve("job/whole-episode-media/native.jpg");
            ImageIO.write(new BufferedImage(32, 32, BufferedImage.TYPE_INT_RGB), "jpg", frame.toFile());
            ObjectNode context = J.createObjectNode().put("episode", 7).put("durationSeconds", 100)
                    .put("videoEndSeconds", 100).put("hasAudio", true);
            ArrayNode frames = context.putArray("images").addObject().put("inputId", "whole-frame").putArray("frames");
            for (int i = 1; i <= 2; i++) frames.addObject().put("timestampSeconds", i * 2)
                    .put("sourceRef", "job/whole-episode-media/native.jpg").put("sourceSha256", digest(frame));
            AiMultimodalInputVO image = new AiMultimodalInputVO(); image.setId("whole-frame"); image.setSize(1L);
            Prepared prepared = new Prepared("test-media", context, List.of(image), sourceHash, false);
            OutlineWholeEpisodeMedia media = mock(OutlineWholeEpisodeMedia.class);
            OutlineWholeEpisodeAudio audio = mock(OutlineWholeEpisodeAudio.class);
            OutlineWholeEpisodeSubtitles subtitles = mock(OutlineWholeEpisodeSubtitles.class);
            OutlineWorkflowCancellation cancellation = mock(OutlineWorkflowCancellation.class);
            OutlineWorkflowFiles files = new OutlineWorkflowFiles(J, directory.toString());
            when(cancellation.enter(any())).thenReturn(() -> { });
            doAnswer(call -> { if (stopped.get()) throw new BusinessException(409, "stopped"); return null; })
                    .when(store).requireRunning(any());
            doAnswer(call -> { store.requireRunning(call.getArgument(0)); call.getArgument(1, Runnable.class).run(); return null; })
                    .when(store).saveMediaCheckpoint(any(), any());
            when(media.prepare(any(), anyInt())).thenReturn(prepared);
            when(subtitles.transcribe(any(), anyInt(), any(), anyString())).thenAnswer(call -> call.getArgument(2));
            when(subtitles.writingInputs(any())).thenAnswer(call -> call.getArgument(0, Prepared.class).inputs());
            when(subtitles.writingMaterial(any())).thenAnswer(call -> call.getArgument(0));
            when(media.supplement(any(), anyInt(), any(), anyList())).thenAnswer(call -> {
                frameSupplementCalls++;
                return supplement(call, "frames");
            });
            when(audio.supplement(any(), anyInt(), any())).thenAnswer(call -> {
                audioSupplementCalls++;
                return supplement(call, "audio");
            });
            when(models.run(any(), anyString(), anyString(), anyList(), any())).thenAnswer(this::response);
            when(models.run(any(), anyString(), anyString(), anyList(), any(), any())).thenAnswer(this::response);
            workflow = new OutlineWholeEpisodeWorkflow(media, audio, subtitles, models, new OutlineWorkflowDocuments(),
                    store, files, cancellation, new OutlineEpisodePipeline(cancellation));
        }

        JsonNode run() throws Exception {
            ObjectNode payload = J.createObjectNode().put("executionMode", "whole-episode-v1").put("title", "合成工作流测试");
            if (qualityRevision > 0) payload.put("lengthRevision", qualityRevision);
            payload.putObject("videos").putObject("7").put("path", "job/source.mp4");
            OutlineJob job = new OutlineJob("job", 1, 1, "original", "running", "", null, null, 1L,
                    payload, previousJobResult, null, null, "lease", LocalDateTime.of(2026, 9, 30, 12, 0));
            return workflow.extract(job, List.of(7), 10, "test-config").getFirst();
        }

        JsonNode response(InvocationOnMock call) throws Exception {
            String key = call.getArgument(1), prompt = call.getArgument(2);
            UnaryOperator<JsonNode> validator = call.getArgument(4);
            if (steps.containsKey(key)) {
                UnaryOperator<JsonNode> checkpoint = call.getArguments().length == 6 ? call.getArgument(5) : validator;
                return checkpoint.apply(steps.get(key).deepCopy());
            }
            String stage = key.contains("-understanding-") ? "understanding" : key.contains("-identity-") ? "identity"
                    : key.startsWith("whole-original-") ? "original" : key.startsWith("whole-review-") ? "review"
                    : prompt.contains("只返回length_repair") ? "length" : "repair";
            generated.add(stage);
            activity.add(stage);
            ObjectNode value;
            switch (stage) {
                case "understanding" -> {
                    understandingCount++;
                    if (understandingCount == 2) {
                        List<AiMultimodalInputVO> actualInputs = call.getArgument(3);
                        secondUnderstandingHadFrames = prompt.contains("targetedReviewWindows")
                                && actualInputs.stream().anyMatch(input -> input.getId().equals("attribution-frame-evidence"));
                        secondUnderstandingHadAudio = prompt.contains("syntheticTranscriptEvidence");
                    }
                    value = understanding();
                    if (understandingCount == 2 && mode.startsWith("uncertain-")) {
                        ObjectNode patch = J.createObjectNode().put("kind", "attribution_supplement")
                                .put("episode", 7).put("title", "合成工作流测试");
                        patch.set("unitReplacements", value.path("units").deepCopy());
                        patch.putArray("scopeDecisions");
                        ArrayNode blocking = patch.putArray("blockingDecisions");
                        for (JsonNode unit : value.path("units")) if (unit.path("status").asText().equals("uncertain")
                                && unit.path("voiceKind").asText().equals("dialogue") && unit.path("timeline").asText().equals("present")) {
                            ObjectNode decision = blocking.addObject().put("unitId", unit.path("id").asInt())
                                    .put("reason", "合成场景中未核言语决定追责对象，省略会改变主线中的责任主体。");
                            ObjectNode impacts = decision.putObject("criticalImpact");
                            for (String field : List.of("identity", "agency", "negation", "decision", "relationship", "causality", "ending"))
                                impacts.put(field, field.equals("agency"));
                        }
                        patch.putArray("globalChecks");
                        patch.set("causalLinks", value.path("causalLinks").deepCopy());
                        patch.set("issues", value.path("issues").deepCopy());
                        patch.set("evidenceRequests", value.path("evidenceRequests").deepCopy());
                        value = patch;
                    }
                }
                case "identity" -> value = identityReading(prompt);
                case "original" -> { writerPrompt = prompt; value = draft(shortDraft() ? 359 : mode.contains("style-low-slack") ? 450 : 500, mode.equals("unverified-writer-name")); }
                case "review" -> {
                    reviewPrompt = prompt; reviewCount++;
                    JsonNode current = extract(prompt, "currentDraft"), obligations = extract(prompt, "previousOpenIssues");
                    if (reviewCount == 1) current.path("notes").forEach(note -> firstReviewedNotes.add(note.asText()));
                    reviewedCarriedIssues += obligations.size();
                    value = review(current, obligations);
                }
                case "length" -> {
                    value = J.createObjectNode().put("kind", "length_repair").put("episode", 7);
                    value.putObject("fields").put("content", content(mode.equals("length-still-short") ? 400 : 500, "张明"));
                }
                default -> {
                    repairCount++;
                    lastRepairPrompt = prompt;
                    if (prompt.contains("本阶段仅输出quality_repair局部编辑")) {
                        localRepairCount++;
                        JsonNode current = extract(prompt, "currentDraft");
                        value = J.createObjectNode().put("kind", "quality_repair").put("episode", 7);
                        value.putObject("fields").putArray("content").addObject().putArray("edits").addObject()
                                .put("op", "replace").put("issue", 0)
                                .put("old", current.path("episodes").path(0).path("content").asText().substring(0, 3))
                                .put("text", "张明" + (retryEpoch > 0 ? "新" : repairCount == 1 ? "初" : "终"));
                        value.putArray("notes");
                        break;
                    }
                    ObjectNode repaired = draft(mode.equals("two-facts-then-length") ? 359 : 500, false);
                    ((ObjectNode) repaired.path("episodes").path(0)).put("content", content(mode.equals("two-facts-then-length") ? 359 : 500, "张明") + "");
                    // Keep different valid drafts so a later factual round has a distinct review checkpoint.
                    ((ObjectNode) repaired.path("episodes").path(0)).put("content",
                            repaired.path("episodes").path(0).path("content").asText().replaceFirst("文", repairCount == 1 ? "初" : "终"));
                    if (mode.equals("reordered-identities")) {
                        ((ObjectNode) repaired.path("characters").path(0)).put("name", "李红");
                        ((ObjectNode) repaired.path("characters").path(1)).put("name", "张明");
                    }
                    if (mode.equals("reordered-role-identities")) {
                        ((ObjectNode) repaired.path("characters").path(0)).put("name", "女孩");
                        ((ObjectNode) repaired.path("characters").path(1)).put("name", "母亲");
                    }
                    if (mode.equals("role-to-name")) {
                        ((ObjectNode) repaired.path("characters").path(0)).put("name", "张明");
                        for (String field : List.of("summary", "synopsis", "content")) {
                            ObjectNode row = (ObjectNode) repaired.path("episodes").path(0);
                            row.put(field, row.path(field).asText().replace("男子", "张明"));
                        }
                    }
                    if (mode.equals("added-character")) character(repaired.withArray("characters"), 2, "朋友");
                    value = J.createObjectNode(); value.set("draft", repaired);
                    ArrayNode candidates = value.putArray("identityCandidates");
                    for (JsonNode character : repaired.path("characters")) {
                        String name = character.path("name").asText(); int id = character.path("id").asInt();
                        if (OutlineWholeEpisodeIdentities.role(name)) candidates.addObject().put("characterId", id).put("name", name).put("sourceType", "role")
                                .putNull("timestampSeconds").put("roleName", name).put("priorEvidenceRef", "");
                        else candidate(candidates, id, name, name.equals("李红") ? 4 : 2);
                    }
                }
            }
            JsonNode checked = validator.apply(value);
            steps.put(key, checked.deepCopy());
            if (mode.equals("stop-after-" + stage)) stopped.set(true);
            if (mode.equals("uncertain-stop-after-resolved") && stage.equals("understanding") && understandingCount == 2)
                stopped.set(true);
            if (mode.equals("changed-source") && stage.equals("understanding")) Files.writeString(directory.resolve("job/source.mp4"), "changed");
            return checked;
        }

        Prepared supplement(InvocationOnMock call, String kind) throws Exception {
            store.requireRunning(call.getArgument(0));
            Prepared before = call.getArgument(2);
            if (!digest(directory.resolve("job/source.mp4")).equals(before.sourceSha256()))
                throw new BusinessException(409, "补证前原视频发生变化");
            String checkpointKey = kind + ":" + before.key();
            Prepared saved = evidenceCheckpoints.get(checkpointKey);
            if (saved != null) return saved;
            activity.add(kind);
            ObjectNode context = before.context().deepCopy();
            List<AiMultimodalInputVO> inputs = new ArrayList<>(before.inputs());
            if (kind.equals("frames")) {
                materializedFrames++;
                List<Window> windows = call.getArgument(3);
                assertEquals(1, windows.size());
                assertEquals(1.0, windows.getFirst().startSeconds());
                assertEquals(5.0, windows.getFirst().endSeconds());
                context.putArray("targetedReviewWindows").addObject().put("startSeconds", 1).put("endSeconds", 5)
                        .put("question", windows.getFirst().question()).put("actualFrameCount", 1);
                context.withArray("images").addObject().put("inputId", "attribution-frame-evidence")
                        .put("kind", "review-window").putArray("frames").addObject().put("timestampSeconds", 3)
                        .put("sourceRef", "job/whole-episode-media/native.jpg")
                        .put("sourceSha256", digest(directory.resolve("job/whole-episode-media/native.jpg")));
                AiMultimodalInputVO frameInput = new AiMultimodalInputVO();
                frameInput.setId("attribution-frame-evidence");
                frameInput.setSize(1L);
                inputs.add(frameInput);
            } else {
                materializedAudio++;
                context.put("audioProvided", true).put("transcript", "syntheticTranscriptEvidence");
                context.putObject("audioSupplement").put("version", "whole-audio-v1")
                        .put("hasAudio", true).put("sourceSha256", before.sourceSha256());
                context.putArray("segments").addObject().put("start", 1).put("end", 5).put("text", "syntheticTranscriptEvidence");
            }
            String hash = mode.equals("uncertain-mismatched-source") ? "a".repeat(64) : before.sourceSha256();
            Prepared supplemented = new Prepared(before.key() + ":" + kind, context, inputs, hash, false);
            evidenceCheckpoints.put(checkpointKey, supplemented);
            if (mode.equals("uncertain-stop-after-frames") && kind.equals("frames")) stopped.set(true);
            return supplemented;
        }

        boolean shortDraft() { return mode.startsWith("length") || mode.equals("two-facts-then-length") || mode.equals("false-length-pass"); }
        boolean twoPeople() { return mode.equals("blocked-identities") || mode.equals("reordered-identities") || mode.equals("reordered-role-identities"); }

        ObjectNode understanding() {
            ObjectNode value = J.createObjectNode().put("kind", "episode_understanding").put("episode", 7).put("title", "合成工作流测试");
            ArrayNode characters = value.putArray("characters"), candidates = value.putArray("identityCandidates");
            if (mode.equals("reordered-role-identities") || mode.equals("role-to-name")) {
                String role = mode.equals("role-to-name") ? "男子" : "母亲";
                character(characters, 1, role); roleCandidate(candidates, 1, role);
                if (twoPeople()) { character(characters, 2, "女孩"); roleCandidate(candidates, 2, "女孩"); }
            } else {
                character(characters, 1, "旧明"); candidate(candidates, 1, "旧明", 2);
                if (twoPeople()) { character(characters, 2, "旧红"); candidate(candidates, 2, "旧红", 4); }
            }
            if (mode.equals("wire-internal-evidence-id")) {
                ObjectNode candidate = (ObjectNode) candidates.get(0);
                candidate.remove("priorEvidenceRef");
                candidate.put("priorEvidenceId", "");
            }
            boolean uncertain = mode.startsWith("uncertain-") && (understandingCount == 1 || mode.equals("uncertain-unresolved"));
            ObjectNode unit = value.putArray("units").addObject().put("id", 1).put("startSeconds", 0).put("endSeconds", 9)
                    .put("speaker", 1).put("voiceKind", "dialogue").put("timeline", "present").putNull("originOwner")
                    .put("status", uncertain ? "uncertain" : "supported")
                    .put("development", "主要人物回应请求").put("evidence", "连续镜头的开口及对方回应对应");
            unit.putArray("subjects").add(1);
            value.putArray("causalLinks"); value.putArray("issues"); value.putArray("evidenceRequests");
            if (uncertain) {
                unit.putNull("speaker");
                value.withArray("issues").addObject().put("unitId", 1).put("question", "需核对发话人与回应对象");
                if (!mode.equals("uncertain-audio")) evidenceRequest(value, "frames");
                if (mode.equals("uncertain-audio") || mode.equals("uncertain-both") || mode.equals("uncertain-repeat-evidence"))
                    evidenceRequest(value, "transcript");
            }
            return value;
        }

        void evidenceRequest(ObjectNode understanding, String kind) {
            understanding.withArray("evidenceRequests").addObject().put("unitId", 1).put("kind", kind)
                    .put("startSeconds", 1).put("endSeconds", 5).put("question", "核实这一轮问答中谁在向谁说话");
        }

        ObjectNode identityReading(String prompt) throws Exception {
            JsonNode frames = extract(prompt, "实际附件定位");
            ObjectNode value = J.createObjectNode().put("kind", "identity_reading");
            ArrayNode readings = value.putArray("readings");
            for (JsonNode frame : frames) {
                String name = mode.equals("blocked-identities") || frame.path("timestampSeconds").asInt() == 2 ? "张明" : "李红";
                readings.addObject().put("inputId", frame.path("inputId").asText()).put("status", "readable")
                        .put("identityText", name + "请回应").put("evidence", "合成盲读测试凭证").putArray("names").add(name);
            }
            return value;
        }

        ObjectNode draft(int count, boolean badName) {
            String name = mode.equals("reordered-role-identities") ? "母亲" : mode.equals("role-to-name") ? "男子" : badName ? "旧明" : "张明";
            ObjectNode value = J.createObjectNode().put("kind", "original").put("title", "合成工作流测试");
            value.putArray("episodes").addObject().put("episode", 7).put("summary", name + "简".repeat(48))
                    .put("synopsis", name + "梗".repeat(198)).put("content", content(count, name));
            value.putArray("events");
            ArrayNode characters = value.putArray("characters"); character(characters, 1, name);
            if (twoPeople()) character(characters, 2, mode.equals("reordered-role-identities") ? "女孩" : "李红");
            value.putArray("notes");
            return value;
        }

        ObjectNode review(JsonNode draft, JsonNode obligations) {
            ObjectNode value = J.createObjectNode().put("kind", "raw_quality_review").put("episode", 7).put("passed", true).put("needsAudio", false);
            for (String field : List.of("issues", "lookbacks", "readabilityIssues", "noteChecks", "previousIssueChecks",
                    "dialogueAttributionChecks", "identityChecks", "nameInventory", "narrativeChecks", "understandingChecks")) value.putArray(field);
            for (int i = 0; i < draft.path("notes").size(); i++) check(value.withArray("noteChecks"), "noteIndex", i);
            for (int i = 0; i < obligations.size(); i++) check(value.withArray("previousIssueChecks"), "issueIndex", i);
            for (JsonNode character : draft.path("characters")) {
                String name = character.path("name").asText();
                value.withArray("identityChecks").addObject().put("characterId", character.path("id").asInt()).put("canonicalName", name)
                        .put("status", "supported").put("sourceStartSeconds", 2).put("sourceEndSeconds", 4).put("evidence", "合成材料支持此人物");
                if (!OutlineWholeEpisodeIdentities.role(name)) value.withArray("nameInventory").add(name);
            }
            for (String field : List.of("summary", "synopsis", "content")) value.withArray("narrativeChecks").addObject()
                    .put("field", field).put("status", "supported").put("mainDevelopment", "合成材料的主线")
                    .put("draftQuote", draft.path("episodes").path(0).path(field).asText().substring(0, 2))
                    .put("sourceStartSeconds", 2).put("sourceEndSeconds", 4).put("evidence", "合成材料的叙事依据").put("issueIndex", -1);
            if (!mode.equals("missing-understanding-check")) value.withArray("understandingChecks").addObject()
                    .put("unitId", 1).put("status", "supported").put("evidence", "独立核对原片后当前稿归属正确").put("issueIndex", -1);
            boolean fact = mode.equals("two-facts-then-length") && reviewCount <= 2
                    || mode.startsWith("two-facts-then-style-low-slack") && reviewCount <= 2
                    || mode.equals("two-facts-then-style-low-slack-new-fact") && reviewCount > 3
                    || mode.equals("length-new-fact") && reviewCount > 1
                    || mode.equals("retry-failed") && retryEpoch == 0
                    || (mode.equals("reordered-identities") || mode.equals("added-character") || mode.equals("reordered-role-identities")
                        || mode.equals("role-to-name")) && reviewCount == 1;
            if (fact) issue(value, draft,
                    mode.equals("reordered-identities") || mode.equals("added-character") || mode.equals("reordered-role-identities")
                            || mode.equals("role-to-name") ? "identity" : "fact");
            else if (mode.equals("style-low-slack") && reviewCount == 1
                    || mode.startsWith("two-facts-then-style-low-slack") && reviewCount == 3) issue(value, draft, "repetition");
            else if (OutlineWorkflowLengthRepair.count(draft.path("episodes").path(0).path("content").asText()) < 450
                    && !mode.equals("false-length-pass")) issue(value, draft, "length");
            if (mode.equals("uncertain-repeat-evidence")) {
                issue(value, draft, "fact");
                value.put("needsAudio", true);
                value.withArray("lookbacks").addObject().put("startSeconds", 1).put("endSeconds", 5)
                        .put("question", "补证后仍须核实问答对象");
            }
            return value;
        }

        long savedFinalCount() throws Exception {
            try (var paths = Files.walk(directory)) { return paths.filter(path -> path.getFileName().toString().startsWith("whole-episode-final-")).count(); }
        }

        void retryWith(JsonNode result, int revision, boolean gateOnly) {
            ObjectNode previous = J.createObjectNode();
            if (gateOnly) previous.putObject("wholeEpisodeDeliveryChecks").putObject("7").put("passed", false);
            else previous.putObject("wholeEpisodeReceipts").set("7", result.path("wholeReviewReceipt").deepCopy());
            previousJobResult = previous;
            qualityRevision = revision; retryEpoch++;
        }
    }

    private static void character(ArrayNode array, int id, String name) {
        array.addObject().put("id", id).put("name", name).put("identity", "本集人物").put("traits", "")
                .put("arc", "回应请求").put("outcome", "继续交涉");
    }

    private static void candidate(ArrayNode array, int id, String name, int timestamp) {
        array.addObject().put("characterId", id).put("name", name).put("sourceType", "subtitle")
                .put("timestampSeconds", timestamp).put("roleName", id == 1 ? "男子" : "女子").put("priorEvidenceRef", "");
    }

    private static void roleCandidate(ArrayNode array, int id, String name) {
        array.addObject().put("characterId", id).put("name", name).put("sourceType", "role")
                .putNull("timestampSeconds").put("roleName", name).put("priorEvidenceRef", "");
    }

    private static String content(int count, String name) { return name + "文".repeat(count - name.length()); }

    private static void check(ArrayNode array, String indexKey, int index) {
        array.addObject().put(indexKey, index).put("status", "resolved").put("sourceStartSeconds", 2).put("sourceEndSeconds", 4)
                .put("evidence", "已对照本轮合成原片核定");
    }

    private static void issue(ObjectNode review, JsonNode draft, String code) {
        review.put("passed", false);
        review.withArray("issues").addObject().put("field", "episodes[0].content").put("code", code)
                .put("draftQuote", draft.path("episodes").path(0).path("content").asText().substring(0, 3))
                .put("sourceStartSeconds", code.equals("length") ? 0 : 2).put("sourceEndSeconds", code.equals("length") ? 0 : 4)
                .put("evidence", "合成审查的具体依据").put("instruction", "修正该栏问题");
    }

    private static JsonNode extract(String prompt, String key) throws Exception {
        String marker = "\n" + key + "：\n";
        int index = prompt.indexOf(marker);
        if (index < 0) throw new AssertionError("Missing prompt section: " + key);
        return J.readTree(prompt.substring(index + marker.length()));
    }

    private static String digest(Path path) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(path)));
    }
}
