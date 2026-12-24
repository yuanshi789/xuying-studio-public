package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.security.SecurityUserDetails;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.util.ReflectionTestUtils;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class OutlineNativeEvidenceFlowTests {
    private final ObjectMapper json = new ObjectMapper();
    @TempDir Path directory;

    private ObjectNode payload(String profile) {
        ObjectNode payload = json.createObjectNode().put("executionEngine", "codex-v1")
                .put("codexModel", profile.equals(OutlineCodexNativeVideoProfile.ALL_GEMINI_PROFILE) ? "gemini-3.1-pro-low" : "gpt-6.1-sol")
                .put("codexEffort", profile.equals(OutlineCodexNativeVideoProfile.ALL_GEMINI_PROFILE) ? "provider_default"
                    : profile.equals(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE) ? "max" : "ultra")
                .put("codexConfigVersion", "codex-outline-v1").put("title", "合成协议测试").put("tolerancePercent", 10);
        OutlineCodexNativeVideoProfile.freeze(payload, "original", profile, "f".repeat(64));
        return payload;
    }
    private ObjectNode request(ObjectNode payload) {
        ObjectNode request = json.createObjectNode().put("jobId", "synthetic-job").put("revision", 0)
                .put("kind", "original").put("title", payload.path("title").asText()).put("model", payload.path("codexModel").asText())
                .put("effort", payload.path("codexEffort").asText()).put("configVersion", "codex-outline-v1")
                .put("inputFingerprint", "a".repeat(64)).put("workerToken", "synthetic-worker")
                .put("nativeGatewayTransportRoute", "direct_https");
        OutlineCodexNativeVideoProfile.copyToRequest(payload, "original", request);
        ObjectNode input = request.putObject("input");
        input.putObject("template").put("sha256", "d".repeat(64));
        input.putArray("expectedEpisodes").add(1);
        input.putArray("videos").addObject().put("episode", 1).put("sha256", "b".repeat(64));
        return request;
    }
    private OutlineJob job(ObjectNode payload, String status) {
        return new OutlineJob("synthetic-job", 1, 1, "original", status, "", null, null, 3L,
                payload, null, null, null, "synthetic-worker", LocalDateTime.now());
    }
    private ObjectNode program(ObjectNode node) {
        return node.put("programValidationPassed", true).put("modelReviewPerformed", false)
                .put("programValidationOnly", true).put("factualAccuracyVerified", false);
    }
    private ObjectNode writer(ObjectNode node, String id, String resultHash) {
        return node.put("session", id).put("callId", id).put("executionId", "synthetic-execution")
                .put("model", "gpt-6.1-sol").put("requestedEffort", "max").put("effectiveEffort", "max")
                .put("transport", "chat-completions-direct").put("requestHash", "e".repeat(64))
                .put("resultSha256", resultHash).put("finishReason", "stop").put("completedResponseParsed", true)
                .put("modelReviewPerformed", false);
    }
    private ObjectNode completed(ObjectNode request) {
        ObjectNode state = json.createObjectNode().put("status", "completed").put("quiescent", true)
                .put("runtimeFingerprint", "f".repeat(64)).put("runtimeVersion", "codex-outline-v1")
                .put("runId", OutlineCodexHashes.runId(request)).put("workerToken", "synthetic-worker");
        for (String field : List.of("jobId", "revision", "inputFingerprint")) state.set(field, request.path(field));
        ObjectNode result = state.putObject("result").put("kind", "original").put("title", request.path("title").asText());
        ObjectNode body = result.putArray("episodes").addObject().put("episode", 1)
                .put("summary", "甲".repeat(50)).put("synopsis", "甲".repeat(200)).put("content", "甲".repeat(500));
        result.putArray("events").addObject().put("id", 1).put("event", "合成事件").put("episodes", "第1集")
                .put("characters", "合成人物").put("description", "合成测试内容").put("result", "合成状态");
        result.putArray("characters").addObject().put("id", 1).put("name", "合成人物").put("identity", "合成身份")
                .put("traits", "").put("arc", "合成经历").put("outcome", "合成状态");
        result.putArray("notes").add("第1集：合成待明事项").add("合成核心备注");
        ObjectNode receipt = program(state.putObject("receipt")).put("engine", "codex-v1").put("passed", false)
                .put("originalNativeOnePass", true).put("mediaMode", OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE)
                .put("runtimeFingerprint", "f".repeat(64)).put("localFramesExtracted", 0)
                .put("templateSha256", request.path("input").path("template").path("sha256").asText());
        for (String key : List.of("jobId", "revision", "inputFingerprint", "model", "effort", "configVersion", "nativeSourceModel", "nativeSourceEffort"))
            receipt.set(key, request.path(key));
        receipt.putArray("expectedEpisodes").add(1); receipt.putArray("bodyPasses");
        ObjectNode validation = program(receipt.putArray("programValidations").addObject()).put("episode", 1)
                .put("bodySha256", OutlineCodexHashes.json(body)).put("videoSha256", request.path("input").path("videos").get(0).path("sha256").asText())
                .put("sourceObservationSha256", "c".repeat(64)).put("writerResultSha256", "a".repeat(64));
        validation.putObject("counts").put("summary", 50).put("synopsis", 200).put("content", 500);
        validation.putObject("sourceVideoReadCall").put("status", "completed").put("videoIncluded", true)
                .put("derivedMediaIncluded", true).put("finishReason", "completed").put("candidateCount", 1).put("episode", 1)
                .put("videoSHA256", validation.path("videoSha256").asText()).put("videoBytes", 12)
                .put("model", request.path("nativeSourceModel").asText()).put("effort", request.path("nativeSourceEffort").asText()).put("callId", "synthetic-source")
                .put("transport", "gpt-local-media-responses").put("sourceReadMode", "local-asr-and-png")
                .put("mediaProfile", "gpt-local-frames-asr-v1").put("inputImages", 4).put("localFramesExtracted", 4)
                .put("requestSHA256", "e".repeat(64)).put("responseSHA256", "e".repeat(64)).put("resultSHA256", "c".repeat(64));
        ((ObjectNode) validation.path("sourceVideoReadCall")).put("videoIncluded", false)
                .putObject("responseDiagnostics").putObject("gatewayConfiguration")
                .put("schema", "outline-execution-config-v1").put("model", "gpt-6.1-sol")
                .put("effectiveEffort", "max").put("transport", "responses")
                .put("networkRoute", "direct_https").put("providerOrigin", "https://sub2.jubaohuyuxlb.com")
                .put("endpoint", "/v1/responses").put("sourceMode", "server-local-asr-png")
                .put("gatewayConfigurationObserved", true).put("providerExecutionVerified", false);
        writer(validation.putObject("writerCall"), "synthetic-body-writer", "a".repeat(64));
        validation.putArray("notes").add("合成待明事项");
        validation.put("notesSha256", OutlineCodexHashes.json(validation.path("notes")));
        receipt.put("programValidationsSha256", OutlineCodexHashes.json(receipt.path("programValidations")))
                .put("bodySetSha256", OutlineCodexHashes.json(result.path("episodes"))).put("resultSha256", OutlineCodexHashes.json(result));
        ObjectNode core = program(receipt.putObject("coreTables")).put("bodySetSha256", receipt.path("bodySetSha256").asText())
                .put("programValidationsSha256", receipt.path("programValidationsSha256").asText()).put("writerResultSha256", "d".repeat(64));
        core.putArray("coreNotes").add("合成核心备注");
        core.put("notesSha256", OutlineCodexHashes.json(json.createArrayNode().add("第1集：合成待明事项")));
        ObjectNode coreResult = json.createObjectNode();
        coreResult.set("events", result.path("events")); coreResult.set("characters", result.path("characters")); coreResult.set("notes", core.path("coreNotes"));
        core.put("coreSha256", OutlineCodexHashes.json(coreResult)); writer(core.putObject("writerCall"), "synthetic-core-writer", "d".repeat(64));
        state.set("preview", result.deepCopy());
        return state;
    }

    private ObjectNode evidenceState(ObjectNode request, boolean supplement) {
        ObjectNode state = completed(request);
        ObjectNode receipt = (ObjectNode) state.path("receipt");
        receipt.put("localFramesExtracted", supplement ? 8 : 4)
                .put("mediaMode", OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE)
                .put("nativeWorkflowProfile", OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE)
                .put("workflowPlanVersion", OutlineCodexNativeVideoProfile.EVIDENCE_PLAN).put("sourceSupplementLimit", 1).put("modelGlobalConcurrency", 4);
        receipt.putObject("sourceSupplementCounts").put("1", supplement ? 1 : 0);
        ObjectNode castCall = (ObjectNode) receipt.path("programValidations").get(0).path("sourceVideoReadCall").deepCopy();
        castCall.put("callId", "synthetic-cast-index").put("session", "onepass-cast-index-1-http-0")
                .put("executionId", "synthetic-execution").put("stageHTTPAttempts", 1);
        receipt.set("castIndexCall", castCall);
        receipt.putObject("castIndex").set("sourceCall", castCall.deepCopy());
        receipt.put("castIndexFramesExtracted", 4);
        ObjectNode attempts = receipt.putObject("sourceSupplementAttempts");
        var attemptList = attempts.putArray("1");
        if (supplement) attemptList.addObject().put("attempt", 1)
                .put("session", "evidence-flow-source-supplement-1")
                .put("status", "completed").put("model", "gpt-6.1-sol")
                .put("effectiveEffort", "max");
        ObjectNode validation = (ObjectNode) receipt.path("programValidations").get(0);
        ((ObjectNode) validation.path("sourceVideoReadCall")).put("session", "onepass-read-video-1-http-0")
                .put("executionId", "synthetic-execution").put("stageHTTPAttempts", 1);
        validation.put("workflowPlanVersion", OutlineCodexNativeVideoProfile.EVIDENCE_PLAN).put("sourceEvidenceSha256", "2".repeat(64))
                .put("relatedContextSha256", "3".repeat(64));
        validation.putNull("sourceSupplementCall");
        if (supplement) {
            ObjectNode call = (ObjectNode) validation.path("sourceVideoReadCall").deepCopy();
            call.put("callId", "synthetic-supplement").put("resultSHA256", "4".repeat(64))
                    .put("session", "evidence-flow-source-supplement-1-http-0")
                    .put("requestHash", "8".repeat(64));
            validation.set("sourceSupplementCall", call);
            ObjectNode attempt = (ObjectNode) attemptList.get(0);
            attempt.set("call", call.deepCopy());
            attempt.put("callId", "synthetic-supplement").put("resultSha256", "4".repeat(64))
                    .put("requestHash", "8".repeat(64)).put("modelCalls", 1);
        }
        var metrics = receipt.putArray("phaseMetrics");
        metrics.addObject().put("phase", "source").put("session", "onepass-cast-index-1").put("phaseQueueSeconds", 0).put("ownedStageSeconds", 1);
        metrics.addObject().put("phase", "source").put("session", "onepass-read-video-1").put("phaseQueueSeconds", 0).put("ownedStageSeconds", 1);
        if (supplement) metrics.addObject().put("phase", "source").put("session", "evidence-flow-source-supplement-1").put("phaseQueueSeconds", 0).put("ownedStageSeconds", 1);
        metrics.addObject().put("phase", "writer").put("session", "onepass-write-outline-1").put("phaseQueueSeconds", 0).put("ownedStageSeconds", 1);
        metrics.addObject().put("phase", "writer").put("session", "onepass-build-core").put("phaseQueueSeconds", 0).put("ownedStageSeconds", 1);
        ObjectNode risk = json.createObjectNode().put("profile", "bounded-original-media-risk-check-v1").put("episode", 1)
                .put("contractSha256", "9".repeat(64)).put("fullRawSha256", "c".repeat(64))
                .put("riskSetSha256", OutlineCodexHashes.json(json.createArrayNode())).put("declaredRiskCount", 0)
                .put("programPass", true).put("factPass", false).put("samplePerformed", false).put("completeVideoRead", false)
                .put("coverage", "no-declared-risk-sample").put("modelReviewPerformed", false)
                .put("sourceSupplementOnly", true).put("additionalModelCalls", 0);
        risk.putArray("declaredRisks"); risk.putArray("checks"); risk.putArray("sampleRanges");
        validation.set("sourceRiskChecks", risk);
        receipt.put("sourceRiskChecksProfile", "bounded-original-media-risk-check-v1");
        receipt.putObject("sourceRiskChecks").set("1", risk.deepCopy());
        refreshValidationHash(receipt);
        return state;
    }

    private ObjectNode sampledRiskState(ObjectNode request, String status) {
        ObjectNode state = evidenceState(request, true), receipt = (ObjectNode) state.path("receipt");
        ObjectNode validation = (ObjectNode) receipt.path("programValidations").get(0);
        ObjectNode call = (ObjectNode) validation.path("sourceSupplementCall");
        ObjectNode frame = json.createObjectNode().put("id", "real-frame-ref").put("path", "synthetic.png")
                .put("sha256", "a".repeat(64)).put("sourceFrameSHA256", "b".repeat(64))
                .put("episode", 1).put("timeSeconds", 1).put("videoSha256", "b".repeat(64));
        call.putArray("sourceFrames").add(frame); call.putArray("subtitleSegments"); call.putArray("subtitleSources");
        ((ObjectNode) receipt.path("sourceSupplementAttempts").path("1").get(0)).set("call", call.deepCopy());
        ObjectNode risk = (ObjectNode) validation.path("sourceRiskChecks");
        risk.put("declaredRiskCount", 1).put("samplePerformed", true).put("coverage", "bounded-declared-risk-sample-only")
                .put("resultFactsSha256", "2".repeat(64)); risk.putArray("unresolvedRiskIds");
        ObjectNode declared = risk.withArray("declaredRisks").addObject().put("id", "r1").put("kind", "cause")
                .put("targetKind", "event").put("targetId", "event1").put("start", 0).put("end", 3).put("status", "needs_check");
        declared.putArray("fields").add("cause");
        declared.putObject("sourceRefs").putArray("frameIds"); ((ObjectNode) declared.path("sourceRefs")).putArray("subtitleIds");
        ObjectNode raw = declared.deepCopy();
        risk.put("riskSetSha256", OutlineCodexHashes.json(json.createArrayNode().add(raw)));
        declared.putObject("before").put("cause", "before"); declared.putObject("primaryMediaReferences").putArray("frames");
        ObjectNode checked = risk.withArray("checks").addObject().put("riskId", "r1").put("kind", "cause")
                .put("targetKind", "event").put("targetId", "event1").put("status", status)
                .put("sourceCallId", call.path("callId").asText()).put("sourceRequestSHA256", call.path("requestSHA256").asText())
                .put("sourceResponseSHA256", call.path("responseSHA256").asText()).put("performedBy", "source_model_patch");
        checked.putObject("window").put("start", 0).put("end", 3);
        checked.putObject("before").put("cause", "before");
        checked.putObject("after").put("cause", "corrected".equals(status) ? "after" : "before");
        ObjectNode changes = checked.putObject("changes"); if ("corrected".equals(status)) changes.put("cause", "after");
        checked.putArray("newEvidenceIds"); checked.putObject("mediaReferences").putArray("frames").add(frame.deepCopy());
        ((ObjectNode) checked.path("mediaReferences")).putArray("asrSegments");
        risk.withArray("sampleRanges").addObject().put("riskId", "r1").put("start", 0).put("end", 3);
        ((ObjectNode) receipt.path("sourceRiskChecks")).set("1", risk.deepCopy()); refreshValidationHash(receipt);
        return state;
    }

    @Test void sourceRiskGateAcceptsBoundedConfirmedOrCorrectedRealMediaAndNeverClaimsWholeVideoFacts() {
        ObjectNode payload = payload(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE), request = request(payload);
        for (String status : List.of("confirmed", "corrected")) {
            ObjectNode state = sampledRiskState(request, status);
            assertThat(OutlineCodexProgramDeliveryGate.validate(new OutlineWorkflowDocuments(), job(payload, "running"), request, state, List.of(1)))
                    .isEqualTo(state.path("result"));
        }
    }

    @Test void sourceRiskGateRejectsUnresolvedWholeVideoClaimsMissingOrForeignMediaAndWindowDrift() {
        ObjectNode payload = payload(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE), request = request(payload);
        List<Consumer<ObjectNode>> changes = List.of(
            risk -> risk.put("factPass", true), risk -> risk.put("completeVideoRead", true),
            risk -> risk.put("additionalModelCalls", 1), risk -> risk.put("fullRawSha256", "d".repeat(64)),
            risk -> risk.put("coverage", "full"), risk -> risk.putArray("checks"),
            risk -> ((ObjectNode) risk.path("checks").get(0)).put("status", "unresolved"),
            risk -> ((ObjectNode) risk.path("checks").get(0)).put("sourceCallId", "foreign-call"),
            risk -> ((ObjectNode) risk.path("checks").get(0).path("mediaReferences")).putArray("frames"),
            risk -> ((ObjectNode) risk.path("checks").get(0).path("mediaReferences").path("frames").get(0)).put("sha256", "d".repeat(64)),
            risk -> ((ObjectNode) risk.path("checks").get(0).path("window")).put("start", 2),
            risk -> ((ObjectNode) risk.path("checks").get(0).path("after")).put("cause", "unreported-change"));
        for (Consumer<ObjectNode> change : changes) {
            ObjectNode state = sampledRiskState(request, "confirmed"), receipt = (ObjectNode) state.path("receipt");
            ObjectNode risk = (ObjectNode) receipt.path("programValidations").get(0).path("sourceRiskChecks"); change.accept(risk);
            ((ObjectNode) receipt.path("sourceRiskChecks")).set("1", risk.deepCopy()); refreshValidationHash(receipt);
            assertThatThrownBy(() -> OutlineCodexProgramDeliveryGate.validate(new OutlineWorkflowDocuments(), job(payload, "running"), request, state, List.of(1)))
                    .isInstanceOf(BusinessException.class);
        }
    }

    private void refreshValidationHash(ObjectNode receipt) {
        receipt.put("programValidationsSha256", OutlineCodexHashes.json(receipt.path("programValidations")));
        ((ObjectNode) receipt.path("coreTables")).set("programValidationsSha256", receipt.path("programValidationsSha256"));
    }

    private ObjectNode protocolCorrectionState(ObjectNode request) {
        ObjectNode state = evidenceState(request, true);
        ObjectNode receipt = (ObjectNode) state.path("receipt");
        ArrayNode attempts = (ArrayNode) receipt.path("sourceSupplementAttempts").path("1");
        ObjectNode first = (ObjectNode) attempts.get(0);
        first.put("status", "failed");
        ObjectNode corrected = first.deepCopy();
        corrected.put("attempt", 2).put("status", "completed")
                .put("session", "evidence-flow-source-supplement-1-protocol-correction")
                .put("callId", "synthetic-corrected-supplement").put("resultSha256", "6".repeat(64));
        ((ObjectNode) corrected.path("call")).put("callId", "synthetic-corrected-supplement")
                .put("resultSHA256", "6".repeat(64))
                .put("session", "evidence-flow-source-supplement-1-protocol-correction-http-0");
        attempts.add(corrected);
        ((ObjectNode) receipt.path("programValidations").get(0))
                .set("sourceSupplementCall", corrected.path("call").deepCopy());
        receipt.put("localFramesExtracted", 12);
        ((ArrayNode) receipt.path("phaseMetrics")).addObject().put("phase", "source")
                .put("session", "evidence-flow-source-supplement-1-protocol-correction")
                .put("phaseQueueSeconds", 0).put("ownedStageSeconds", 1);
        refreshValidationHash(receipt);
        return state;
    }

    @Test void evidenceGateRetainsFailedProtocolCallBeforeSingleCorrectionAndCountsItsFrames() {
        ObjectNode payload = payload(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE), request = request(payload);
        ObjectNode state = protocolCorrectionState(request);
        assertThat(OutlineCodexProgramDeliveryGate.validate(new OutlineWorkflowDocuments(), job(payload, "running"), request, state, List.of(1)))
                .isEqualTo(state.path("result"));
    }

    @Test void evidenceGateRejectsMissingAttemptReceiptsCastBindingsAndSwappedTimingRoles() {
        ObjectNode payload = payload(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE), request = request(payload);
        List<Consumer<ObjectNode>> changes = List.of(
            state -> ((ObjectNode) state.path("receipt")).remove("castIndexCall"),
            state -> ((ObjectNode) state.path("receipt").path("castIndex").path("sourceCall")).put("callId", "unbound-cast"),
            state -> ((ObjectNode) state.path("receipt")).put("castIndexFramesExtracted", 5),
            state -> ((ObjectNode) state.path("receipt").path("sourceSupplementAttempts").path("1").get(0)).remove("call"),
            state -> ((ObjectNode) state.path("receipt").path("sourceSupplementAttempts").path("1").get(0)).put("modelCalls", 2),
            state -> ((ObjectNode) state.path("receipt").path("sourceSupplementAttempts").path("1").get(0).path("call"))
                    .put("session", "evidence-flow-source-supplement-1-http-1"),
            state -> ((ObjectNode) state.path("receipt")).put("localFramesExtracted", 8),
            state -> {
                ((ObjectNode) state.path("receipt").path("phaseMetrics").get(0)).put("phase", "writer");
                ((ObjectNode) state.path("receipt").path("phaseMetrics").get(3)).put("phase", "source");
            },
            state -> ((ObjectNode) state.path("receipt").path("programValidations").get(0))
                    .set("sourceSupplementCall", state.path("receipt").path("sourceSupplementAttempts").path("1").get(0).path("call")));
        for (Consumer<ObjectNode> change : changes) {
            ObjectNode state = protocolCorrectionState(request); change.accept(state);
            refreshValidationHash((ObjectNode) state.path("receipt"));
            assertThatThrownBy(() -> OutlineCodexProgramDeliveryGate.validate(new OutlineWorkflowDocuments(), job(payload, "running"), request, state, List.of(1)))
                    .isInstanceOf(BusinessException.class);
        }
    }

    @Test void evidenceRequestFreezesNewPlanAndCannotBeClaimedByOldTask() {
        ObjectNode payload = payload(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE), request = request(payload);
        assertThat(OutlineCodexNativeVideoProfile.requestRoute(request)).isEqualTo("native-original-v1");
        assertThat(request.path("workflowPlanVersion").asText()).isEqualTo(OutlineCodexNativeVideoProfile.EVIDENCE_PLAN);
        assertThat(request.path("sourceSupplementLimit").asInt()).isEqualTo(1);
        assertThat(request.path("modelGlobalConcurrency").asInt()).isEqualTo(4);
        for (String field : List.of("workflowPlanVersion", "sourceSupplementLimit", "modelGlobalConcurrency", "nativeVideoMediaProfile")) {
            ObjectNode bad = request.deepCopy(); bad.remove(field);
            assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.requestRoute(bad)).isInstanceOf(BusinessException.class);
        }
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.verifyPersistedRequest(payload(OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE), "original", request))
                .isInstanceOf(BusinessException.class);
    }

    @Test void mainReadAndBoundedSupplementCompleteThroughEvidenceGateWithoutReview() {
        ObjectNode payload = payload(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE), request = request(payload);
        for (boolean supplement : List.of(false, true)) {
            ObjectNode state = evidenceState(request, supplement);
            assertThat(OutlineCodexProgramDeliveryGate.validate(new OutlineWorkflowDocuments(), job(payload, "running"), request, state, List.of(1)))
                    .isEqualTo(state.path("result"));
        }
    }

    @Test void evidenceGateRejectsWrongPlanExcessSupplementWrongVideoReusedCallAndMissingTiming() {
        ObjectNode payload = payload(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE), request = request(payload);
        List<Consumer<ObjectNode>> changes = List.of(
            state -> ((ObjectNode) state.path("receipt")).put("workflowPlanVersion", "old"),
            state -> ((ObjectNode) state.path("receipt").path("sourceSupplementCounts")).put("1", 2),
            state -> ((ObjectNode) state.path("receipt").path("sourceSupplementCounts")).put("2", 0),
            state -> ((ObjectNode) state.path("receipt").path("programValidations").get(0).path("sourceSupplementCall")).put("videoSHA256", "5".repeat(64)),
            state -> ((ObjectNode) state.path("receipt").path("programValidations").get(0).path("sourceSupplementCall")).put("callId", "synthetic-source"),
            state -> ((ObjectNode) state.path("receipt").path("programValidations").get(0).path("sourceVideoReadCall")).put("model", "gemini-3.1-pro-low"),
            state -> ((ObjectNode) state.path("receipt").path("programValidations").get(0).path("sourceVideoReadCall")).put("effort", "ultra"),
            state -> ((ObjectNode) state.path("receipt").path("programValidations").get(0).path("sourceVideoReadCall")).put("transport", "gemini-native-video"),
            state -> ((ObjectNode) state.path("receipt").path("programValidations").get(0).path("sourceVideoReadCall")).remove("sourceReadMode"),
            state -> ((ObjectNode) state.path("receipt").path("programValidations").get(0).path("sourceVideoReadCall")).put("inputImages", 3),
            state -> ((ObjectNode) state.path("receipt")).put("localFramesExtracted", 9),
            state -> ((ObjectNode) state.path("receipt").path("programValidations").get(0).path("writerCall")).put("requestedEffort", "ultra"),
            state -> ((ObjectNode) state.path("receipt").path("programValidations").get(0)).remove("sourceEvidenceSha256"),
            state -> ((ObjectNode) state.path("receipt").path("programValidations").get(0)).put("relatedContextSha256", "not-a-sha"),
            state -> ((ObjectNode) state.path("receipt")).putArray("phaseMetrics"),
            state -> ((ObjectNode) state.path("receipt").path("phaseMetrics").get(0)).put("ownedStageSeconds", -1),
            state -> ((ObjectNode) state.path("receipt")).put("modelReviewPerformed", true));
        for (Consumer<ObjectNode> change : changes) {
            ObjectNode state = evidenceState(request, true); change.accept(state);
            refreshValidationHash((ObjectNode) state.path("receipt"));
            assertThatThrownBy(() -> OutlineCodexProgramDeliveryGate.validate(new OutlineWorkflowDocuments(), job(payload, "running"), request, state, List.of(1)))
                    .isInstanceOf(BusinessException.class);
        }
    }

    @Test void apiPreservesExecutionManifestAndNewCreatesCannotUseOldProfile() {
        OutlineWorkflowApplication app = new OutlineWorkflowApplication(mock(OutlineWorkflowStore.class), mock(OutlineWorkflowFiles.class),
            mock(OutlineWorkbookProcessor.class), mock(OutlineWorkflowDocuments.class), mock(MediaStorageService.class),
            mock(ProjectService.class), mock(AiModelService.class), json, mock(OutlineWorkflowCancellation.class));
        ReflectionTestUtils.setField(app, "codexEnabled", true);
        ObjectNode configured = json.createObjectNode();
        ReflectionTestUtils.invokeMethod(app, "configureCodex", configured, "original", 1);
        assertThat(configured.path("createdAt").asText()).isNotBlank();
        assertThat(configured.path("codexEffort").asText()).isEqualTo("max");
        for (String profile : List.of(OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE, OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE,
                OutlineCodexNativeVideoProfile.LEGACY_EVIDENCE_FLOW_PROFILE, OutlineCodexNativeVideoProfile.ALL_GEMINI_PROFILE, "legacy")) {
            ReflectionTestUtils.setField(app, "codexNativeProfile", profile);
            assertThatThrownBy(() -> ReflectionTestUtils.invokeMethod(app, "configureCodex", json.createObjectNode(), "original", 1))
                    .isInstanceOf(BusinessException.class);
        }
        ObjectNode payload = payload(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE);
        ObjectNode manifest = payload.putObject("codexExecution").putObject("lastState").putObject("executionManifest")
            .put("workflowProfile", OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE).put("serverStartedAt", "synthetic-time");
        ObjectNode view = ReflectionTestUtils.invokeMethod(app, "view", job(payload, "running"), false);
        assertThat(view.path("executionManifest")).isEqualTo(manifest);
        manifest.put("workflowProfile", "changed-after-read");
        assertThat(view.path("executionManifest").path("workflowProfile").asText()).isEqualTo(OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE);
    }

    @Test void actualCreateWithModelIdOneFreezesGptMaxAndEvidenceWithoutImageCapability() {
        OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
        OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
        ProjectService projects = mock(ProjectService.class);
        AiModelService models = mock(AiModelService.class);
        OutlineWorkflowApplication app = new OutlineWorkflowApplication(store, files,
            new OutlineWorkbookProcessor(), new OutlineWorkflowDocuments(), mock(MediaStorageService.class),
            projects, models, json, mock(OutlineWorkflowCancellation.class));
        ReflectionTestUtils.setField(app, "codexEnabled", true);
        ReflectionTestUtils.setField(app, "codexNativeRuntimeFingerprint", "f".repeat(64));
        when(projects.canAccessProject(35L, 1L)).thenReturn(true);
        when(models.getById(1L)).thenReturn(AiModel.builder().id(1L).code("gpt-6.1-sol")
            .modelType(1).status(1).multimodalInputTransports(Map.of()).build());
        when(files.template(anyString())).thenReturn("synthetic/template.xlsx");
        when(store.create(anyString(), eq(35L), eq(1L), eq("original"), isNull(), eq(1L), any(), eq("draft"), isNull(), isNull()))
            .thenAnswer(call -> new OutlineJob(call.getArgument(0), 35, 1, "original", "draft", "", null, null, 1L,
                call.getArgument(6), null, null, null, null, LocalDateTime.now()));
        var user = new SecurityUserDetails(1L, "synthetic", "", 1, null, List.of());
        SecurityContextHolder.getContext().setAuthentication(new UsernamePasswordAuthenticationToken(user, "", List.of()));
        try {
            JsonNode created = app.createExtraction(35L, new OutlineWorkflowApplication.CreateExtraction("合成协议测试", 1L, 10, List.of(1)));
            assertThat(created.path("workflowProfile").asText()).isEqualTo(OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE);
            assertThat(created.path("executionModel").asText()).isEqualTo("gpt-6.1-sol");
            assertThat(created.path("executionEffort").asText()).isEqualTo("max");
            verify(store).create(anyString(), eq(35L), eq(1L), eq("original"), isNull(), eq(1L), argThat(value -> {
                JsonNode frozen = value.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD);
                return frozen.path("id").asText().equals(OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE)
                    && frozen.path("runtimeFingerprint").asText().equals("f".repeat(64))
                    && frozen.path("options").path("workflowPlanVersion").asText().equals(OutlineCodexNativeVideoProfile.EVIDENCE_PLAN)
                    && frozen.path("options").path("modelGlobalConcurrency").asInt() == 4;
            }), eq("draft"), isNull(), isNull());
        } finally { SecurityContextHolder.clearContext(); }
    }

    @Test void replacementSnapshotHasIndependentTextRoleAndCannotAcceptVideoRequestOrOriginalKind() {
        ObjectNode payload = json.createObjectNode().put("executionEngine", "codex-v1").put("codexModel", "gpt-6.1-sol").put("codexEffort", "max");
        OutlineCodexNativeVideoProfile.freeze(payload, "replacement", OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE, "f".repeat(64));
        ObjectNode request = json.createObjectNode().put("kind", "replacement").put("model", "gpt-6.1-sol").put("effort", "max");
        OutlineCodexNativeVideoProfile.copyToRequest(payload, "replacement", request);
        assertThat(OutlineCodexNativeVideoProfile.requestRoute(request)).isEqualTo("native-replacement-v1");
        assertThat(request.has("nativeSourceModel")).isFalse();
        assertThat(request.path("replacementNativeCanonicalHybrid").asBoolean()).isTrue();
        assertThat(request.path("replacementPlanVersion").asText()).isEqualTo("canonical-map-then-narrative-v1");
        OutlineCodexNativeVideoProfile.verifyPersistedRequest(payload, "replacement", request);
        request.put("kind", "original");
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.requestRoute(request)).isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.validateVideo(payload,
            new MockMultipartFile("file", "1.mp4", "video/mp4", new byte[]{0,0,0,8,'f','t','y','p'}))).isInstanceOf(BusinessException.class);
    }

}
