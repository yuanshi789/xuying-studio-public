package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.entity.ai.AiModel;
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

class OutlineNativeOnePassTests {
    private final ObjectMapper json = new ObjectMapper();
    @TempDir Path directory;

    private ObjectNode payload(String profile) {
        ObjectNode payload = json.createObjectNode().put("executionEngine", "codex-v1")
                .put("codexModel", profile.equals(OutlineCodexNativeVideoProfile.ALL_GEMINI_PROFILE) ? "gemini-3.1-pro-low" : "gpt-6.1-sol")
                .put("codexEffort", profile.equals(OutlineCodexNativeVideoProfile.ALL_GEMINI_PROFILE) ? "provider_default" : "ultra")
                .put("codexConfigVersion", "codex-outline-v1").put("title", "合成协议测试").put("tolerancePercent", 10);
        OutlineCodexNativeVideoProfile.freeze(payload, "original", profile, "f".repeat(64));
        return payload;
    }
    private ObjectNode request(ObjectNode payload) {
        ObjectNode request = json.createObjectNode().put("jobId", "synthetic-job").put("revision", 0)
                .put("kind", "original").put("title", payload.path("title").asText()).put("model", payload.path("codexModel").asText())
                .put("effort", payload.path("codexEffort").asText()).put("configVersion", "codex-outline-v1")
                .put("inputFingerprint", "a".repeat(64)).put("workerToken", "synthetic-worker");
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
                .put("model", "gpt-6.1-sol").put("requestedEffort", "ultra").put("effectiveEffort", "max")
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
                .put("finishReason", "STOP").put("candidateCount", 1).put("episode", 1)
                .put("videoSHA256", validation.path("videoSha256").asText()).put("videoBytes", 12)
                .put("model", "gemini-3.1-pro-low").put("effort", "provider_default").put("callId", "synthetic-source")
                .put("requestSHA256", "e".repeat(64)).put("responseSHA256", "e".repeat(64)).put("resultSHA256", "c".repeat(64));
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

    @Test void newProfileFreezesExactTwoRolesAndOldRequestsCannotBeRelabeled() {
        ObjectNode fresh = payload(OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE), outgoing = request(fresh);
        assertThat(OutlineCodexNativeVideoProfile.isOnePass(outgoing)).isTrue();
        assertThat(outgoing.path("originalNativeOnePass").asBoolean()).isTrue();
        assertThat(outgoing.path("originalNativeAllGemini").asBoolean()).isFalse();
        assertThat(outgoing.path("nativeVideoMediaProfile").asText()).isEqualTo("native-video-fps2-high-v1");
        assertThat(outgoing.path("nativeSourceModel").asText()).isEqualTo("gemini-3.1-pro-low");
        assertThat(outgoing.path("model").asText()).isEqualTo("gpt-6.1-sol");
        for (String profile : List.of(OutlineCodexNativeVideoProfile.PROFILE, OutlineCodexNativeVideoProfile.ALL_GEMINI_PROFILE)) {
            ObjectNode old = payload(profile), oldRequest = request(old); String before = old.toString();
            OutlineCodexNativeVideoProfile.verifyPersistedRequest(old, "original", oldRequest);
            assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.verifyPersistedRequest(old, "original", outgoing)).isInstanceOf(BusinessException.class);
            oldRequest.put("originalNativeOnePass", true);
            assertThatThrownBy(() -> OutlineCodexNativeVideoProfile.requestRoute(oldRequest)).isInstanceOf(BusinessException.class);
            assertThat(old.toString()).isEqualTo(before);
        }
    }

    @Test void honestProgramOnlyCompletionUsesIndependentGateWhileOldReviewGateRejectsIt() {
        ObjectNode payload = payload(OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE), request = request(payload), state = completed(request);
        assertThat(OutlineCodexProgramDeliveryGate.validate(new OutlineWorkflowDocuments(), job(payload, "running"), request, state, List.of(1)))
                .isEqualTo(state.path("result"));
        assertThat(state.path("receipt").path("passed").asBoolean()).isFalse();
        assertThat(state.path("receipt").path("bodyPasses").isEmpty()).isTrue();
        assertThatThrownBy(() -> new OutlineCodexDeliveryGate(new OutlineWorkflowDocuments())
                .validate(job(payload, "running"), request, state, List.of(1))).isInstanceOf(BusinessException.class);
    }

    @Test void programGateRejectsTamperedBodyCountsSourcesNotesAndFalseReviewClaims() {
        ObjectNode payload = payload(OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE), request = request(payload);
        List<Consumer<ObjectNode>> changes = List.of(
                value -> ((ObjectNode) value.path("receipt")).put("modelReviewPerformed", true),
                value -> ((ObjectNode) value.path("receipt")).put("factualAccuracyVerified", true),
                value -> ((ObjectNode) value.path("receipt").path("programValidations").get(0).path("counts")).put("summary", 49),
                value -> ((ObjectNode) value.path("receipt").path("programValidations").get(0).path("sourceVideoReadCall")).put("videoSHA256", "e".repeat(64)),
                value -> ((ObjectNode) value.path("receipt").path("programValidations").get(0).path("writerCall")).put("effectiveEffort", "high"),
                value -> ((ObjectNode) value.path("result").path("episodes").get(0)).put("summary", "乙".repeat(50)),
                value -> ((ObjectNode) value.path("result")).putArray("notes"),
                value -> ((ObjectNode) value.path("result").path("events").get(0)).put("description", "被更改的合成内容"));
        for (Consumer<ObjectNode> change : changes) {
            ObjectNode bad = completed(request); change.accept(bad);
            ((ObjectNode) bad.path("receipt")).put("resultSha256", OutlineCodexHashes.json(bad.path("result")))
                    .put("programValidationsSha256", OutlineCodexHashes.json(bad.path("receipt").path("programValidations")));
            assertThatThrownBy(() -> OutlineCodexProgramDeliveryGate.validate(new OutlineWorkflowDocuments(), job(payload, "running"), request, bad, List.of(1)))
                    .isInstanceOf(BusinessException.class);
        }
    }

    private OutlineWorkflowApplication application(AiModelService models) {
        return new OutlineWorkflowApplication(mock(OutlineWorkflowStore.class), mock(OutlineWorkflowFiles.class),
                mock(OutlineWorkbookProcessor.class), mock(OutlineWorkflowDocuments.class), mock(MediaStorageService.class),
                mock(ProjectService.class), models, json, mock(OutlineWorkflowCancellation.class));
    }

    @Test void apiViewsPreserveFrozenOldLabelsAndExposeActualProgressOnlyForNewTasks() {
        OutlineWorkflowApplication app = application(mock(AiModelService.class));
        ObjectNode payload = payload(OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE).put("createdAt", "2026-10-09T01:00:00Z");
        ObjectNode state = payload.putObject("codexExecution").putObject("lastState").put("createdAt", "2026-10-09T01:01:00Z");
        ObjectNode progress = state.putObject("pipelineProgress").put("startedAt", "2026-10-09T01:01:00Z")
                .put("stage", "write-outline").put("videoReadCount", 1).put("generatedCount", 0).put("totalEpisodes", 1)
                .put("elapsedSeconds", 24.5).put("transportRetryCount", 1);
        progress.putArray("episodeStages").addObject().put("episode", 1).put("stage", "write-outline").put("updatedAt", "2026-10-09T01:01:24Z");
        ObjectNode view = ReflectionTestUtils.invokeMethod(app, "view", job(payload, "running"), false);
        assertThat(view.path("pipelineProgress")).isEqualTo(progress);
        assertThat(view.path("executionModel").asText()).isEqualTo("gpt-6.1-sol");
        assertThat(view.path("executionSourceModel").asText()).isEqualTo("gemini-3.1-pro-low");
        assertThat(view.path("modelReviewPerformed").asBoolean(true)).isFalse();
        assertThat(view.path("createdAt").asText()).isEqualTo("2026-10-09T01:00:00Z");
        ObjectNode meaningful = OutlineCodexEngine.meaningfulState(state);
        assertThat(meaningful.path("pipelineProgress")).isEqualTo(progress);
        assertThat(meaningful.path("createdAt")).isEqualTo(state.path("createdAt"));
        state.put("updatedAt", "later"); assertThat(OutlineCodexEngine.meaningfulState(state)).isEqualTo(meaningful);
        ObjectNode old = payload(OutlineCodexNativeVideoProfile.ALL_GEMINI_PROFILE);
        ObjectNode oldView = ReflectionTestUtils.invokeMethod(app, "view", job(old, "completed"), false);
        assertThat(oldView.path("executionModel").asText()).isEqualTo("gemini-3.1-pro-low");
        assertThat(oldView.has("modelReviewPerformed")).isFalse();
    }

    @Test void newDefaultRequiresGptTextRoleWithoutImageCapabilityAndFreezesRealCreationTime() {
        AiModelService models = mock(AiModelService.class); OutlineWorkflowApplication app = application(models);
        ReflectionTestUtils.setField(app, "codexEnabled", true);
        ObjectNode configured = json.createObjectNode(); ReflectionTestUtils.invokeMethod(app, "configureCodex", configured, "original", 1);
        assertThat(configured.path("codexModel").asText()).isEqualTo("gpt-6.1-sol");
        assertThat(configured.path("codexEffort").asText()).isEqualTo("ultra");
        assertThat(configured.path("createdAt").asText()).isNotBlank();
        AiModel model = AiModel.builder().id(3L).code("gpt-6.1-sol").modelType(1).status(1).multimodalInputTransports(Map.of()).build();
        when(models.getById(3L)).thenReturn(model);
        ReflectionTestUtils.invokeMethod(app, "requireModel", 3L, true);
        model.setCode("gemini-3.1-pro-low");
        assertThatThrownBy(() -> ReflectionTestUtils.invokeMethod(app, "requireModel", 3L, true)).isInstanceOf(BusinessException.class);
    }

    private class EngineFixture {
        final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
        final OutlineCodexClient client = mock(OutlineCodexClient.class);
        final OutlineCodexDeliveryGate oldGate = mock(OutlineCodexDeliveryGate.class);
        final OutlineWorkflowFiles files = new OutlineWorkflowFiles(json, directory.toString());
        final OutlineWorkflowDocuments documents = spy(new OutlineWorkflowDocuments());
        final OutlineCodexEngine engine;
        final OutlineJob job;
        EngineFixture() throws Exception {
            ObjectNode payload = payload(OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE).put("template", files.template("synthetic-job"));
            byte[] mp4 = {0, 0, 0, 12, 'f', 't', 'y', 'p', 1, 2, 3, 4};
            String path = files.upload("synthetic-job", new MockMultipartFile("file", "1.mp4", "video/mp4", mp4), true);
            payload.putArray("expectedEpisodes").add(1); payload.putObject("videos").putObject("1").put("path", path).put("name", "1.mp4");
            job = job(payload, "running"); when(store.get(job.id())).thenReturn(job);
            doNothing().when(documents).validateTemplate(any());
            when(client.forRequest(any())).thenReturn(client);
            engine = new OutlineCodexEngine(store, files, documents, new OutlineWorkbookProcessor(), client, oldGate, json);
        }
    }

    @Test void actualEngineUsesNewGateAndPreservesFullSourceWithoutCallingLegacyReviewer() throws Exception {
        EngineFixture fixture = new EngineFixture();
        when(fixture.client.findControl(any())).thenAnswer(call -> completed(call.getArgument(0)));
        JsonNode result = fixture.engine.execute(fixture.job);
        assertThat(result.path("episodes")).hasSize(1);
        verifyNoInteractions(fixture.oldGate);
        verify(fixture.client, never()).attach(anyString(), anyString(), anyString(), anyBoolean());
        ObjectNode outgoing = ReflectionTestUtils.invokeMethod(fixture.engine, "request", fixture.job);
        assertThat(outgoing.path("originalNativeOnePass").asBoolean()).isTrue();
        assertThat(outgoing.path("inputFingerprint").asText()).isEqualTo(OutlineCodexHashes.json(outgoing.path("input")));
        assertThat(fixture.files.read(outgoing.path("input").path("videos").get(0).path("path").asText())).hasSize(12);
    }

    @Test void runnerProgramFailureBecomesFailedWithoutAutomaticRecoveryOrAnotherModelAttempt() throws Exception {
        EngineFixture fixture = new EngineFixture();
        when(fixture.client.findControl(any())).thenAnswer(call -> {
            ObjectNode state = completed(call.getArgument(0)).put("status", "needs_review");
            state.putArray("issues").add("合成程序失败"); return state;
        });
        assertThat(fixture.engine.execute(fixture.job)).isNull();
        verify(fixture.store).finish(eq(fixture.job), eq("failed"), anyString(), any(), any(), isNull());
        verify(fixture.client, never()).attach(anyString(), anyString(), anyString(), anyBoolean());
        verify(fixture.client, never()).create(any());
        verifyNoInteractions(fixture.oldGate);
    }

    @Test void rejectedCompletedProgramReceiptAlsoBecomesFailedWithoutLegacyReview() throws Exception {
        EngineFixture fixture = new EngineFixture();
        when(fixture.client.findControl(any())).thenAnswer(call -> {
            ObjectNode state = completed(call.getArgument(0));
            ((ObjectNode) state.path("receipt").path("programValidations").get(0).path("counts")).put("summary", 49);
            return state;
        });
        assertThat(fixture.engine.execute(fixture.job)).isNull();
        verify(fixture.store).finish(eq(fixture.job), eq("failed"), anyString(), any(), any(), isNull());
        verify(fixture.client, never()).attach(anyString(), anyString(), anyString(), anyBoolean());
        verifyNoInteractions(fixture.oldGate);
    }

    @Test void exactAssembledApplicationAndEngineConstructorsResolveInRealSpringContext() {
        try (AnnotationConfigApplicationContext context = new AnnotationConfigApplicationContext()) {
            // Keep unrelated mocks outside annotation post-processing; resolve
            // the two actual assembled component constructors and Value fields.
            context.getBeanFactory().registerSingleton("mapper", json);
            context.getBeanFactory().registerSingleton("store", mock(OutlineWorkflowStore.class));
            context.getBeanFactory().registerSingleton("files", mock(OutlineWorkflowFiles.class));
            context.getBeanFactory().registerSingleton("documents", new OutlineWorkflowDocuments());
            context.getBeanFactory().registerSingleton("workbooks", mock(OutlineWorkbookProcessor.class));
            context.getBeanFactory().registerSingleton("client", mock(OutlineCodexClient.class));
            context.getBeanFactory().registerSingleton("gate", mock(OutlineCodexDeliveryGate.class));
            context.getBeanFactory().registerSingleton("storage", mock(MediaStorageService.class));
            context.getBeanFactory().registerSingleton("projects", mock(ProjectService.class));
            context.getBeanFactory().registerSingleton("models", mock(AiModelService.class));
            context.getBeanFactory().registerSingleton("cancellation", mock(OutlineWorkflowCancellation.class));
            context.getBeanFactory().registerSingleton("mediaExtractor", mock(OutlineMediaExtractor.class));
            context.register(OutlineCodexEngine.class, OutlineWorkflowApplication.class); context.refresh();
            assertThat(context.getBean(OutlineCodexEngine.class)).isNotNull();
            assertThat(context.getBean(OutlineWorkflowApplication.class)).isNotNull();
        }
    }
}
