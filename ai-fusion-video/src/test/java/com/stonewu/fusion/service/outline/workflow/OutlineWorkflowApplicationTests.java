package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.security.SecurityUserDetails;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import org.mockito.InOrder;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;

import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.inOrder;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineWorkflowApplicationTests {
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
    private final OutlineWorkbookProcessor workbooks = mock(OutlineWorkbookProcessor.class);
    private final OutlineWorkflowDocuments documents = new OutlineWorkflowDocuments();
    private final MediaStorageService storage = mock(MediaStorageService.class);
    private final ProjectService projects = mock(ProjectService.class);
    private final AiModelService models = mock(AiModelService.class);
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowCancellation cancellation = mock(OutlineWorkflowCancellation.class);
    private final OutlineWorkflowApplication application = new OutlineWorkflowApplication(
            store, files, workbooks, documents, storage, projects, models, mapper, cancellation);
    private final MockMultipartFile video = new MockMultipartFile("file", "第1集.mp4", "video/mp4",
            new byte[]{0, 0, 0, 8, 'f', 't', 'y', 'p'});
    private final MockMultipartFile workbook = new MockMultipartFile("file", "替换表.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", new byte[]{1});

    @BeforeEach
    void authenticate() {
        ReflectionTestUtils.setField(application, "codexEnabled", true);
        ReflectionTestUtils.setField(application, "codexNativeRuntimeFingerprint", "a".repeat(64));
        ReflectionTestUtils.setField(application, "replacementNativeProfile", OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE);
        ReflectionTestUtils.setField(application, "replacementNativeRuntimeFingerprint", "b".repeat(64));
        var user = new SecurityUserDetails(7L, "fixture", "", 1, null, List.of());
        SecurityContextHolder.getContext().setAuthentication(new UsernamePasswordAuthenticationToken(user, "", List.of()));
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        AiModel model = new AiModel();
        model.setId(3L);
        model.setCode("gpt-6.1-sol");
        model.setModelType(1);
        model.setStatus(1);
        model.setMultimodalInputTransports(Map.of("image", List.of("base64")));
        when(models.getById(3L)).thenReturn(model);
    }

    @AfterEach
    void clearAuthentication() {
        SecurityContextHolder.clearContext();
    }

    @Test
    void checksProjectAccessBeforeCreatingUploadingOrReadingSourceMaterials() {
        assertThatThrownBy(() -> application.createExtraction(99L, request(List.of(1))))
                .isInstanceOf(BusinessException.class).hasMessageContaining("无权访问");
        assertThatThrownBy(() -> application.importOriginal(99L, workbook)).hasMessageContaining("无权访问");
        assertThatThrownBy(() -> application.replace(99L, workbook, 3L, "foreign-source", 10)).hasMessageContaining("无权访问");
        verifyNoInteractions(store, files, workbooks, storage);
        verify(models, never()).getById(any());
    }

    @Test
    void deniesReadingAndMutatingAnotherProjectsJob() {
        when(store.get("foreign")).thenReturn(job("foreign", 99, "original", "draft", payload(false), null));
        assertThatThrownBy(() -> application.detail("foreign")).hasMessageContaining("无权访问");
        assertThatThrownBy(() -> application.uploadVideo("foreign", 1, video)).hasMessageContaining("无权访问");
        assertThatThrownBy(() -> application.start("foreign")).hasMessageContaining("无权访问");
        assertThatThrownBy(() -> application.retry("foreign")).hasMessageContaining("无权访问");
        assertThatThrownBy(() -> application.discard("foreign")).hasMessageContaining("无权访问");
        assertThatThrownBy(() -> application.accept("foreign")).hasMessageContaining("无权访问");
        assertThatThrownBy(() -> application.review("foreign", mapper.createObjectNode())).hasMessageContaining("无权访问");
        verify(store, never()).draftUpdate(anyString(), any());
        verify(store, never()).enqueue(anyString(), anyList(), any());
        verify(store, never()).discard(anyString());
        verify(store, never()).accept(anyString());
        verifyNoInteractions(files, workbooks, storage);
    }

    @Test
    void detailExposesOnlySafeCurrentPreviewIdentityAndKeepsQueuedRevisionsEmpty() {
        ObjectNode payload = payload(false).put("executionEngine", "codex-v1").put("codexRevision", 2);
        payload.putObject("codexExecution").put("runId", "a".repeat(32)).putObject("request")
                .put("inputFingerprint", "b".repeat(64)).put("workerToken", "private-worker-fixture");
        when(store.get("job")).thenReturn(job("job", 11, "original", "running", payload, null));

        JsonNode detail = application.detail("job");

        assertThat(detail.path("previewIdentity").size()).isEqualTo(4);
        assertThat(detail.path("previewIdentity").path("engine").asText()).isEqualTo("codex-v1");
        assertThat(detail.path("previewIdentity").path("runId").asText()).isEqualTo("a".repeat(32));
        assertThat(detail.path("previewIdentity").path("revision").asInt()).isEqualTo(2);
        assertThat(detail.path("previewIdentity").path("inputFingerprint").asText()).isEqualTo("b".repeat(64));
        assertThat(detail.toString()).doesNotContain("private-worker-fixture", "workerToken", "codexExecution");

        payload.remove("codexExecution");
        when(store.get("job")).thenReturn(job("job", 11, "original", "queued", payload, null));
        JsonNode queued = application.detail("job");
        assertThat(queued.path("previewIdentity").path("revision").asInt()).isEqualTo(2);
        assertThat(queued.path("previewIdentity").path("runId").asText()).isEmpty();
        assertThat(queued.path("previewIdentity").path("inputFingerprint").asText()).isEmpty();
    }

    @Test
    void requiresAuthenticationBeforeCheckingProjectOrModel() {
        SecurityContextHolder.clearContext();
        assertThatThrownBy(() -> application.createExtraction(11L, request(List.of(1)))).hasMessageContaining("未登录");
        verify(projects, never()).canAccessProject(11L, 7L);
        verifyNoInteractions(store, files, workbooks, storage);
        verify(models, never()).getById(any());
    }

    @Test
    void rejectsWrongProjectAndNonOriginalSourcesBeforeSavingReplacementFile() {
        when(store.get("foreign-source")).thenReturn(job("foreign-source", 99, "original", "completed", payload(true), originalResult()));
        when(store.get("replacement-source")).thenReturn(job("replacement-source", 11, "replacement", "completed", payload(true), originalResult()));
        assertThatThrownBy(() -> application.replace(11L, workbook, 3L, "foreign-source", 10)).hasMessageContaining("当前项目已完成的原版大纲");
        assertThatThrownBy(() -> application.replace(11L, workbook, 3L, "replacement-source", 10)).hasMessageContaining("当前项目已完成的原版大纲");
        verifyNoInteractions(files, workbooks, storage);
    }

    @ParameterizedTest
    @ValueSource(strings = {"draft", "queued", "running", "failed", "needs_review"})
    void onlyCompletedOriginalCanBeUsedAsReplacementSource(String status) {
        when(store.get("source")).thenReturn(job("source", 11, "original", status, payload(true), originalResult()));
        assertThatThrownBy(() -> application.replace(11L, workbook, 3L, "source", 10)).hasMessageContaining("已完成的原版大纲");
        verifyNoInteractions(files, workbooks, storage);
    }

    @Test
    void refusesMissingOrDuplicateEpisodesBeforeCreatingTemplateOrJob() {
        assertThatThrownBy(() -> application.createExtraction(11L, request(List.of(1, 3)))).hasMessageContaining("缺少第2集");
        assertThatThrownBy(() -> application.createExtraction(11L, request(List.of(2, 3)))).hasMessageContaining("缺少第1集");
        assertThatThrownBy(() -> application.createExtraction(11L, request(List.of(1, 1)))).hasMessageContaining("重复");
        assertThatThrownBy(() -> application.createExtraction(11L, request(List.of()))).hasMessageContaining("集号");
        verifyNoInteractions(files, store, storage);
    }

    @Test
    void createsSortedCompleteManifestUsingAuthenticatedUser() {
        when(files.template(anyString())).thenReturn("created/template.xlsx");
        when(store.create(anyString(), eq(11L), eq(7L), eq("original"), isNull(), eq(3L), any(), eq("draft"), isNull(), isNull()))
                .thenAnswer(invocation -> job(invocation.getArgument(0), 11, "original", "draft", invocation.getArgument(6), null));
        JsonNode created = application.createExtraction(11L, request(List.of(3, 1, 2)));
        assertThat(created.path("expectedEpisodes").toString()).isEqualTo("[1,2,3]");
        assertThat(created.path("status").asText()).isEqualTo("draft");
        ArgumentCaptor<JsonNode> captured = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).create(anyString(), eq(11L), eq(7L), eq("original"), isNull(), eq(3L), captured.capture(), eq("draft"), isNull(), isNull());
        assertThat(captured.getValue().path("videos").isEmpty()).isTrue();
        assertThat(captured.getValue().path("title").asText()).isEqualTo("测试剧名");
        assertThat(captured.getValue().path("tolerancePercent").asInt()).isEqualTo(10);
    }

    @Test
    void disabledCodexExecutionRejectsExtractionAndReplacementInsteadOfSelectingTheLegacyFlow() {
        ReflectionTestUtils.setField(application, "codexEnabled", false);

        assertThatThrownBy(() -> application.createExtraction(11L, request(List.of(1))))
                .isInstanceOf(BusinessException.class).hasMessageContaining("旧执行器已停用");
        assertThatThrownBy(() -> application.replace(11L, workbook, 3L, "source", 10))
                .isInstanceOf(BusinessException.class).hasMessageContaining("旧执行器已停用");

        verifyNoInteractions(store, files, workbooks, storage, models);
    }

    @Test
    void newExtractionFreezesCurrentEvidenceFlowModelEffortAndEngine() {
        when(files.template(anyString())).thenReturn("created/template.xlsx");
        when(store.create(anyString(), eq(11L), eq(7L), eq("original"), isNull(), eq(3L), any(), eq("draft"), isNull(), isNull()))
                .thenAnswer(invocation -> job(invocation.getArgument(0), 11, "original", "draft", invocation.getArgument(6), null));
        application.createExtraction(11L, request(List.of(1)));
        ArgumentCaptor<JsonNode> captured = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).create(anyString(), eq(11L), eq(7L), eq("original"), isNull(), eq(3L), captured.capture(), eq("draft"), isNull(), isNull());
        JsonNode codex = captured.getValue();
        assertThat(codex.path("executionEngine").asText()).isEqualTo("codex-v1");
        assertThat(codex.path("codexModel").asText()).isEqualTo("gpt-6.1-sol");
        assertThat(codex.path("codexEffort").asText()).isEqualTo("max");
        assertThat(codex.path("codexConfigVersion").asText()).isEqualTo("codex-outline-v1");
        assertThat(codex.path("codexBudgetSeconds").asInt()).isEqualTo(3600);
        assertThat(codex.path("codexMaxModelCalls").asInt()).isEqualTo(120);
        assertThat(codex.has("strategySelectionVersion")).isFalse();
        assertThat(codex.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD).path("id").asText())
                .isEqualTo(OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE);
        assertThat(codex.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD).path("runtimeFingerprint").asText())
                .isEqualTo("a".repeat(64));
        assertThat(codex.path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD).path("options")
                .path("workflowPlanVersion").asText()).isEqualTo(OutlineCodexNativeVideoProfile.EVIDENCE_PLAN);
        assertThat(codex.path("createdAt").asText()).isNotBlank();
    }

    @Test
    void explicitAstraConfigurationCannotCreateTheCurrentNativeWorkflow() {
        when(files.template(anyString())).thenReturn("created/template.xlsx");
        ReflectionTestUtils.setField(application, "codexModel", "gpt-6-astra");
        ReflectionTestUtils.setField(application, "codexEffort", "high");
        models.getById(3L).setCode("gpt-6-astra");

        assertThatThrownBy(() -> application.createExtraction(11L, request(List.of(1))))
                .isInstanceOf(BusinessException.class).hasMessage("原视频正文模型与持久工作流版本不匹配")
                .extracting("code").isEqualTo(422);

        verifyNoInteractions(store, storage, workbooks);
    }

    @ParameterizedTest
    @ValueSource(strings = {OutlineCodexNativeVideoProfile.LEGACY_ROUTE, OutlineCodexNativeVideoProfile.PROFILE,
            OutlineCodexNativeVideoProfile.ALL_GEMINI_PROFILE, OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE,
            "original-native-gpt-local-media-evidence-flow-v1",
            OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE, OutlineCodexNativeVideoProfile.GEMINI_ID_FLOW_PROFILE})
    void retiredExtractionProfileIsRejectedBeforeCreatingFilesOrAJob(String profile) {
        ReflectionTestUtils.setField(application, "codexNativeProfile", profile);

        assertThatThrownBy(() -> application.createExtraction(11L, request(List.of(1))))
                .isInstanceOf(BusinessException.class).hasMessageContaining("当前完整视频证据流");

        verifyNoInteractions(store, files, storage, workbooks, models);
    }

    @Test
    void unknownCodexModelIsRejectedBeforeCreatingAJob() {
        ReflectionTestUtils.setField(application, "codexEnabled", true);
        ReflectionTestUtils.setField(application, "codexModel", "unknown-model");
        models.getById(3L).setCode("unknown-model");

        assertThatThrownBy(() -> application.createExtraction(11L, request(List.of(1))))
                .hasMessageContaining("Codex 执行器配置无效");
        verifyNoInteractions(store);
    }

    @Test
    void codexBudgetAndCallLimitAreFrozenFromOperatorConfiguration() {
        when(files.template(anyString())).thenReturn("created/template.xlsx");
        when(store.create(anyString(), eq(11L), eq(7L), eq("original"), isNull(), eq(3L), any(), eq("draft"), isNull(), isNull()))
                .thenAnswer(invocation -> job(invocation.getArgument(0), 11, "original", "draft", invocation.getArgument(6), null));
        ReflectionTestUtils.setField(application, "codexEnabled", true);
        ReflectionTestUtils.setField(application, "codexBudgetSeconds", 86400);
        ReflectionTestUtils.setField(application, "codexMaxModelCalls", 500);

        application.createExtraction(11L, request(List.of(1)));

        ArgumentCaptor<JsonNode> captured = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).create(anyString(), eq(11L), eq(7L), eq("original"), isNull(), eq(3L), captured.capture(), eq("draft"), isNull(), isNull());
        assertThat(captured.getValue().path("codexBudgetSeconds").asInt()).isEqualTo(86400);
        assertThat(captured.getValue().path("codexMaxModelCalls").asInt()).isEqualTo(500);
    }

    @Test
    void fullSeasonCreationFreezesEpisodeScaledBudgetsBeforeAnyUpload() {
        when(files.template(anyString())).thenReturn("created/template.xlsx");
        when(store.create(anyString(), eq(11L), eq(7L), eq("original"), isNull(), eq(3L), any(), eq("draft"), isNull(), isNull()))
                .thenAnswer(invocation -> job(invocation.getArgument(0), 11, "original", "draft", invocation.getArgument(6), null));
        ReflectionTestUtils.setField(application, "codexEnabled", true);
        application.createExtraction(11L, request(IntStream.rangeClosed(1, 65).boxed().toList()));
        ArgumentCaptor<JsonNode> captured = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).create(anyString(), eq(11L), eq(7L), eq("original"), isNull(), eq(3L), captured.capture(), eq("draft"), isNull(), isNull());
        assertThat(captured.getValue().path("codexBudgetSeconds").asInt()).isEqualTo(58500);
        assertThat(captured.getValue().path("codexMaxModelCalls").asInt()).isEqualTo(2144);
        assertThat(captured.getValue().path("codexBudgetPolicy").asText()).isEqualTo("stage-envelope-v2");
        assertThat(captured.getValue().path("codexBudgetEpisodeCount").asInt()).isEqualTo(65);
    }

    @Test
    void legacyDraftRejectsVideoUploadInsteadOfUpgradingItsExecutionProtocol() {
        ObjectNode payload = legacySeasonPayload(64);
        OutlineJob draft = job("job", 11, "original", "draft", payload, null);
        when(store.get("job")).thenReturn(draft);

        assertThatThrownBy(() -> application.uploadVideo("job", 65, video))
                .isInstanceOf(BusinessException.class).hasMessageContaining("历史旧执行任务仅可查看");

        assertThat(payload.path("codexEffort").asText()).isEqualTo("high");
        assertThat(payload.path("videos").size()).isEqualTo(64);
        verify(store, never()).draftUpdate(anyString(), any());
        verify(store, never()).savePayload(anyString(), any());
        verifyNoInteractions(files, storage, workbooks);
    }

    @Test
    void completeLegacyDraftRemainsReadableButCannotStartOrRetry() {
        OutlineJob draft = job("job", 11, "original", "draft", legacySeasonPayload(65), null);
        when(store.get("job")).thenReturn(draft);

        assertThat(application.detail("job").path("uploadedEpisodes").size()).isEqualTo(65);
        assertThatThrownBy(() -> application.start("job"))
                .isInstanceOf(BusinessException.class).hasMessageContaining("历史旧执行任务仅可查看");
        assertThatThrownBy(() -> application.retry("job"))
                .isInstanceOf(BusinessException.class).hasMessageContaining("历史旧执行任务仅可查看");

        assertThat(draft.payload().path("codexBudgetSeconds").asInt()).isEqualTo(3600);
        verify(store, never()).draftUpdate(anyString(), any());
        verify(store, never()).savePayload(anyString(), any());
        verify(store, never()).enqueue(anyString(), anyList(), any());
        verifyNoInteractions(files, storage, workbooks);
    }

    @Test
    void codexUploadDoesNotAccidentallySelectLegacyWholeEpisodeFlow() {
        ObjectNode payload = payload(true).put("executionEngine", "codex-v1");
        ObjectNode before = payload.deepCopy();
        OutlineWorkflowApplication.selectInitialStrategy(payload);
        assertThat(payload).isEqualTo(before);
    }

    @Test
    void refusesToStartUntilEveryManifestEpisodeIsUploaded() {
        ObjectNode payload = payload(false);
        ((ObjectNode) payload.get("videos")).putObject("1").put("path", "job/1.mp4");
        when(store.get("job")).thenReturn(job("job", 11, "original", "draft", payload, null));
        assertThatThrownBy(() -> application.start("job")).hasMessageContaining("尚未上传集数：[2]");
        verify(store, never()).enqueue(anyString(), anyList(), any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"queued", "running", "completed"})
    void repeatedStartAndRetryReturnExistingJobWithoutEnqueueing(String status) {
        when(store.get("job")).thenReturn(job("job", 11, "original", status, payload(true), null));
        assertThat(application.start("job").path("status").asText()).isEqualTo(status);
        assertThat(application.retry("job").path("status").asText()).isEqualTo(status);
        verify(store, never()).enqueue(anyString(), anyList(), any());
        verifyNoInteractions(files, storage, workbooks);
    }

    @Test
    void successfulStartQueuesOnceAndRefreshDoesNotDuplicateIt() {
        OutlineJob draft = job("job", 11, "original", "draft", payload(true), null);
        OutlineJob queued = job("job", 11, "original", "queued", payload(true), null);
        when(store.get("job")).thenReturn(draft, queued);
        doAnswer(invocation -> {
            Consumer<OutlineJob> operation = invocation.getArgument(1);
            operation.accept(draft);
            return queued;
        }).when(store).draftUpdate(eq("job"), any());
        assertThat(application.start("job").path("status").asText()).isEqualTo("queued");
        assertThat(application.start("job").path("status").asText()).isEqualTo("queued");
        verify(store, times(1)).draftUpdate(eq("job"), any());
        ArgumentCaptor<JsonNode> saved = ArgumentCaptor.forClass(JsonNode.class);
        verify(store, times(1)).savePayload(eq("job"), saved.capture());
        assertThat(saved.getValue().path("videos")).isEqualTo(draft.payload().path("videos"));
        assertThat(saved.getValue().path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD))
                .isEqualTo(draft.payload().path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD));
        verify(store, never()).enqueue(anyString(), anyList(), any());
    }

    @Test
    void failedJobRetryQueuesOnceWithoutReuploadingSources() {
        OutlineJob failed = job("job", 11, "original", "failed", payload(true), null);
        OutlineJob queued = job("job", 11, "original", "queued", payload(true), null);
        when(store.get("job")).thenReturn(failed, queued);
        when(store.enqueue("job", List.of("failed", "needs_review", "stopped"), null)).thenReturn(queued);
        assertThat(application.retry("job").path("status").asText()).isEqualTo("queued");
        assertThat(application.retry("job").path("status").asText()).isEqualTo("queued");
        verify(store, times(1)).enqueue("job", List.of("failed", "needs_review", "stopped"), null);
        verify(store, never()).savePayload(anyString(), any());
        verifyNoInteractions(files, storage, workbooks);
    }

    @Test
    void stoppedJobContinuesTheSameJobWithoutTouchingUploadedSources() {
        OutlineJob stopped = job("job", 11, "original", "stopped", payload(true), null);
        OutlineJob queued = job("job", 11, "original", "queued", payload(true), null);
        when(store.get("job")).thenReturn(stopped);
        when(store.enqueue("job", List.of("failed", "needs_review", "stopped"), null)).thenReturn(queued);
        assertThat(application.retry("job").path("id").asText()).isEqualTo("job");
        verifyNoInteractions(files, storage, workbooks);
    }

    @Test
    void stopUsesProjectAuthorizationBeforeInterruptingAnyTask() {
        when(store.get("job")).thenReturn(job("job", 11, "original", "running", payload(true), null));
        when(projects.canAccessProject(11L, 7L)).thenReturn(false);
        assertThatThrownBy(() -> application.stop("job")).hasMessageContaining("无权访问");
        verifyNoInteractions(cancellation);
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        when(cancellation.stop("job")).thenReturn(job("job", 11, "original", "stopping", payload(true), null));
        assertThat(application.stop("job").path("status").asText()).isEqualTo("stopping");
        verify(cancellation).stop("job");
    }

    @Test
    void concurrentUploadUsesLockedDraftStateToRejectAlreadyStoredEpisode() {
        OutlineJob initial = job("job", 11, "original", "draft", payload(false), null);
        OutlineJob locked = job("job", 11, "original", "draft", payload(true), null);
        when(store.get("job")).thenReturn(initial);
        runDraftOperation(locked);
        mockVideoStorage();
        assertThatThrownBy(() -> application.uploadVideo("job", 1, video))
                .isInstanceOf(BusinessException.class).hasMessageContaining("该集已保存");
        InOrder order = inOrder(files, storage, store);
        order.verify(files).upload("job", video, true);
        order.verify(storage).storeFile(Path.of("/tmp/outline-test-saved.mp4"), "outline/7/11/workflow/originals", "mp4");
        order.verify(store).draftUpdate(eq("job"), any());
        verify(store, never()).savePayload(anyString(), any());
        assertThat(initial.payload().path("videos")).isEmpty();
    }

    @Test
    void uploadRejectsEpisodesOutsideManifestUnderDraftLock() {
        OutlineJob draft = job("job", 11, "original", "draft", payload(false), null);
        when(store.get("job")).thenReturn(draft);
        runDraftOperation(draft);
        assertThatThrownBy(() -> application.uploadVideo("job", 3, video)).hasMessageContaining("全集清单");
        verifyNoInteractions(files, storage);
        verify(store, never()).savePayload(anyString(), any());
    }

    @Test
    void uploadPreservesDraftInputAndRecordsRetainedVideoReference() {
        OutlineJob draft = job("job", 11, "original", "draft", payload(false), null);
        when(store.get("job")).thenReturn(draft);
        runDraftOperation(draft);
        mockVideoStorage();
        application.uploadVideo("job", 1, video);
        ArgumentCaptor<JsonNode> saved = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).savePayload(eq("job"), saved.capture());
        JsonNode item = saved.getValue().path("videos").path("1");
        assertThat(item.path("name").asText()).isEqualTo("第1集.mp4");
        assertThat(item.path("path").asText()).isEqualTo("job/saved.mp4");
        assertThat(item.path("url").asText()).isEqualTo("/media/original.mp4");
        assertThat(item.path("size").asLong()).isEqualTo(video.getSize());
        assertThat(saved.getValue().path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD))
                .isEqualTo(draft.payload().path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD));
        assertThat(draft.payload().path("videos")).isEmpty();
    }

    @Test
    void refreshReturnsUploadedEpisodeNamesAndSizesInEpisodeOrder() {
        ObjectNode payload = payload(false);
        ObjectNode videos = (ObjectNode) payload.get("videos");
        videos.putObject("2").put("name", "第2集.mp4").put("size", 200).put("path", "job/2.mp4");
        videos.putObject("1").put("name", "第1集.mp4").put("size", 100).put("path", "job/1.mp4");
        when(store.get("job")).thenReturn(job("job", 11, "original", "draft", payload, null));
        JsonNode result = application.detail("job");
        assertThat(result.path("uploadedEpisodes").toString()).isEqualTo("[1,2]");
        assertThat(result.path("uploadedVideos").get(0).path("name").asText()).isEqualTo("第1集.mp4");
        assertThat(result.path("uploadedVideos").get(0).path("size").asLong()).isEqualTo(100);
        assertThat(result.path("uploadedVideos").get(1).path("episode").asInt()).isEqualTo(2);
    }

    private void mockVideoStorage() {
        when(files.upload("job", video, true)).thenReturn("job/saved.mp4");
        Path path = Path.of("/tmp/outline-test-saved.mp4");
        when(files.path("job/saved.mp4")).thenReturn(path);
        when(storage.storeFile(path, "outline/7/11/workflow/originals", "mp4")).thenReturn("/media/original.mp4");
    }

    private ObjectNode legacySeasonPayload(int uploaded) {
        ObjectNode payload = mapper.createObjectNode().put("title", "测试剧名").put("template", "job/template.xlsx")
                .put("executionEngine", "codex-v1")
                .put("codexRevision", 0).put("codexModel", "gpt-6-astra").put("codexEffort", "high")
                .put("codexBudgetSeconds", 3600).put("codexMaxModelCalls", 120);
        payload.set("expectedEpisodes", mapper.valueToTree(IntStream.rangeClosed(1, 65).boxed().toList()));
        ObjectNode videos = payload.putObject("videos");
        for (int episode = 1; episode <= uploaded; episode++)
            videos.putObject(Integer.toString(episode)).put("path", "job/" + episode + ".mp4");
        return payload;
    }

    private void runDraftOperation(OutlineJob locked) {
        doAnswer(invocation -> {
            Consumer<OutlineJob> operation = invocation.getArgument(1);
            operation.accept(locked);
            return locked;
        }).when(store).draftUpdate(eq("job"), any());
    }

    private OutlineWorkflowApplication.CreateExtraction request(List<Integer> episodes) {
        return new OutlineWorkflowApplication.CreateExtraction(" 测试剧名 ", 3L, 10, episodes);
    }

    private ObjectNode payload(boolean uploaded) {
        ObjectNode payload = mapper.createObjectNode().put("title", "测试剧名").put("template", "job/template.xlsx")
                .put("tolerancePercent", 10).put("executionEngine", "codex-v1").put("codexRevision", 0)
                .put("codexModel", "gpt-6.1-sol").put("codexEffort", "max")
                .put("codexConfigVersion", "codex-outline-v1").put("codexBudgetSeconds", 3600)
                .put("codexMaxModelCalls", 120);
        OutlineCodexNativeVideoProfile.freeze(payload, "original", OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE,
                "a".repeat(64));
        payload.putArray("expectedEpisodes").add(1).add(2);
        ObjectNode videos = payload.putObject("videos");
        if (uploaded) {
            videos.putObject("1").put("path", "job/1.mp4");
            videos.putObject("2").put("path", "job/2.mp4");
        }
        return payload;
    }

    private ObjectNode originalResult() {
        ObjectNode result = mapper.createObjectNode().put("kind", "original").put("title", "测试剧名");
        result.putArray("episodes").addObject().put("episode", 1);
        return result;
    }

    private OutlineJob job(String id, long project, String kind, String status, JsonNode payload, JsonNode result) {
        return new OutlineJob(id, project, 7, kind, status, "", null, null, 3L, payload, result,
                null, null, null, LocalDateTime.of(2026, 9, 23, 12, 0));
    }
}
