package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.security.SecurityUserDetails;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.mock.web.MockMultipartFile;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.*;

/** New outline jobs must fail closed when the native runner is not configured. */
class OutlineLegacyFailClosedTests {
    private final ObjectMapper mapper = new ObjectMapper();

    @AfterEach
    void clearAuthentication() {
        SecurityContextHolder.clearContext();
    }

    @Test
    void creationDoesNotCreateAJavaLegacyJobWhenCodexIsDisabled() {
        var store = mock(OutlineWorkflowStore.class);
        var projects = mock(ProjectService.class);
        var models = mock(AiModelService.class);
        var app = application(store, projects, models);
        authenticate(7L);
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);

        assertThatThrownBy(() -> app.createExtraction(11L,
                new OutlineWorkflowApplication.CreateExtraction("测试剧", 3L, 10, List.of(1))))
                .isInstanceOf(BusinessException.class)
                .hasMessageContaining("旧执行器已停用");
        verifyNoInteractions(store, models);
    }

    @Test
    void historicalJavaJobCannotBeUploadedStartedOrRetried() {
        var store = mock(OutlineWorkflowStore.class);
        var projects = mock(ProjectService.class);
        var app = application(store, projects, mock(AiModelService.class));
        authenticate(7L);
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        when(store.get("old")).thenReturn(oldJob("old", "draft"));

        assertThatThrownBy(() -> app.uploadVideo("old", 1,
                new MockMultipartFile("file", "1.mp4", "video/mp4", new byte[]{1})))
                .isInstanceOf(BusinessException.class).hasMessageContaining("仅可查看");
        assertThatThrownBy(() -> app.start("old")).isInstanceOf(BusinessException.class)
                .hasMessageContaining("仅可查看");
        assertThatThrownBy(() -> app.retry("old")).isInstanceOf(BusinessException.class)
                .hasMessageContaining("仅可查看");
        assertThatThrownBy(() -> app.stop("old")).isInstanceOf(BusinessException.class)
                .hasMessageContaining("仅可查看");
        verify(store, never()).enqueue(anyString(), anyList(), any());
    }

    @Test
    void historicalCodexJobWithoutNativeSnapshotCannotBeStartedOrRetried() {
        var store = mock(OutlineWorkflowStore.class);
        var projects = mock(ProjectService.class);
        var app = application(store, projects, mock(AiModelService.class));
        authenticate(7L);
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        var old = oldJob("old", "draft");
        ((ObjectNode) old.payload()).put("executionEngine", "codex-v1");
        when(store.get("old")).thenReturn(old);

        assertThatThrownBy(() -> app.start("old")).isInstanceOf(BusinessException.class)
                .hasMessageContaining("仅可查看");
        assertThatThrownBy(() -> app.retry("old")).isInstanceOf(BusinessException.class)
                .hasMessageContaining("仅可查看");
        verify(store, never()).enqueue(anyString(), anyList(), any());
    }

    @Test
    void historicalReplacementReviewCannotBeSubmittedOrAccepted() {
        var store = mock(OutlineWorkflowStore.class);
        var projects = mock(ProjectService.class);
        var app = application(store, projects, mock(AiModelService.class));
        ReflectionTestUtils.setField(app, "codexEnabled", true);
        authenticate(7L);
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        OutlineJob old = oldJob("old", "needs_review");
        old = new OutlineJob(old.id(), old.projectId(), old.userId(), "replacement", old.status(), old.progress(),
                old.error(), "source", old.modelId(), old.payload(), null, mapper.createObjectNode(), null,
                null, old.updatedAt());
        when(store.get("old")).thenReturn(old);

        assertThatThrownBy(() -> app.review("old", mapper.createObjectNode()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("仅可查看");
        assertThatThrownBy(() -> app.accept("old"))
                .isInstanceOf(BusinessException.class).hasMessageContaining("仅可查看");
        verify(store, never()).enqueue(anyString(), anyList(), any());
    }

    @Test
    void historicalNativeProfilesCannotResumeAfterTheCurrentProfileIsDeployed() {
        var store = mock(OutlineWorkflowStore.class);
        var projects = mock(ProjectService.class);
        var app = application(store, projects, mock(AiModelService.class));
        ReflectionTestUtils.setField(app, "codexEnabled", true);
        authenticate(7L);
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        OutlineJob old = oldJob("old", "stopped");
        ObjectNode payload = (ObjectNode) old.payload();
        payload.put("executionEngine", "codex-v1").put("codexModel", "gpt-6.1-sol")
                .put("codexEffort", "ultra").put("codexConfigVersion", "codex-outline-v1");
        OutlineCodexNativeVideoProfile.freeze(payload, "original", OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE,
                "a".repeat(64));
        when(store.get("old")).thenReturn(old);

        assertThatThrownBy(() -> app.start("old"))
                .isInstanceOf(BusinessException.class).hasMessageContaining("仅可查看");
        assertThatThrownBy(() -> app.retry("old"))
                .isInstanceOf(BusinessException.class).hasMessageContaining("仅可查看");
        verify(store, never()).enqueue(anyString(), anyList(), any());
    }

    private OutlineWorkflowApplication application(OutlineWorkflowStore store, ProjectService projects,
            AiModelService models) {
        var app = new OutlineWorkflowApplication(store, mock(OutlineWorkflowFiles.class),
                mock(OutlineWorkbookProcessor.class), new OutlineWorkflowDocuments(),
                mock(MediaStorageService.class), projects, models, mapper,
                mock(OutlineWorkflowCancellation.class));
        ReflectionTestUtils.setField(app, "codexEnabled", false);
        return app;
    }

    private OutlineJob oldJob(String id, String status) {
        ObjectNode payload = mapper.createObjectNode().put("title", "旧任务");
        return new OutlineJob(id, 11L, 7L, "original", status, "", null, null, 3L,
                payload, null, null, null, null, null);
    }

    private void authenticate(long userId) {
        var user = new SecurityUserDetails(userId, "fixture", "", 1, null, List.of());
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(user, "", List.of()));
    }
}
