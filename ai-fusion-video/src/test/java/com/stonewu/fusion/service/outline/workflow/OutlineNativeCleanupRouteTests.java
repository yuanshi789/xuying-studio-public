package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.project.ProjectDeletionCleanupService;
import com.stonewu.fusion.service.project.ProjectFileCleanupQueue;
import com.stonewu.fusion.service.project.ProjectMediaCleanupService;
import com.stonewu.fusion.service.storage.StorageConfigService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.mockito.ArgumentCaptor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionSynchronizationManager;

import java.lang.reflect.Constructor;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Offline cleanup contracts: no production I/O, no model calls, no real video fixture. */
class OutlineNativeCleanupRouteTests {
    private final ObjectMapper json = new ObjectMapper();
    @TempDir Path root;

    @Test void historicalPlansWithoutRoutesAndOldConstructorsRemainExplicitlyLegacy() throws Exception {
        OutlineFileCleanupQueue.Plan outline = json.readValue(
                "{\"jobId\":\"old\",\"runnerJobIds\":[\"old\"],\"media\":[]}", OutlineFileCleanupQueue.Plan.class);
        ProjectFileCleanupQueue.Plan project = json.readValue(
                "{\"codexJobIds\":[\"old\"],\"directories\":[],\"media\":[]}", ProjectFileCleanupQueue.Plan.class);
        assertThat(outline.runnerRoutes()).isEqualTo(Map.of("old", "legacy"));
        assertThat(project.runnerRoutes()).isEqualTo(Map.of("old", "legacy"));
        assertThat(new OutlineFileCleanupQueue.Plan("old", List.of("old"), List.of()).runnerRoutes())
                .isEqualTo(Map.of("old", "legacy"));
        assertThat(new OutlineFileCleanupQueue.Plan("old", 1L, List.of("old"), List.of(), List.of()).runnerRoutes())
                .isEqualTo(Map.of("old", "legacy"));
        assertThat(new ProjectFileCleanupQueue.Plan(List.of("old"), List.of(), List.of()).runnerRoutes())
                .isEqualTo(Map.of("old", "legacy"));
    }

    @Test void nativeRouteSurvivesSerializationWithoutTheTaskRowAndCannotBeMutated() throws Exception {
        OutlineFileCleanupQueue.Plan outline = nativeOutlinePlan();
        ProjectFileCleanupQueue.Plan project = nativeProjectPlan();
        OutlineFileCleanupQueue.Plan restoredOutline = json.readValue(json.writeValueAsString(outline), OutlineFileCleanupQueue.Plan.class);
        ProjectFileCleanupQueue.Plan restoredProject = json.readValue(json.writeValueAsString(project), ProjectFileCleanupQueue.Plan.class);
        assertThat(restoredOutline.runnerRoutes()).isEqualTo(Map.of("native-job", "native-original-v1"));
        assertThat(restoredProject.runnerRoutes()).isEqualTo(Map.of("native-job", "native-original-v1"));
        assertThatThrownBy(() -> restoredOutline.runnerRoutes().put("native-job", "legacy"))
                .isInstanceOf(UnsupportedOperationException.class);
        assertThatThrownBy(() -> restoredProject.runnerRoutes().put("native-job", "legacy"))
                .isInstanceOf(UnsupportedOperationException.class);
    }

    @Test void incompleteExtraAndUnknownRoutesAreRejectedBeforePhysicalCleanup() {
        for (Map<String, String> routes : List.of(Map.<String, String>of(),
                Map.of("native-job", "native-original-v1", "other", "legacy"), Map.of("native-job", "arbitrary-url"))) {
            assertThatThrownBy(() -> new OutlineFileCleanupQueue.Plan("native-job", null, List.of("native-job"), List.of(), List.of(), routes))
                    .isInstanceOf(RuntimeException.class);
            assertThatThrownBy(() -> new ProjectFileCleanupQueue.Plan(List.of("native-job"), List.of(), List.of(), routes))
                    .isInstanceOf(RuntimeException.class);
        }
    }

    @Test void completionEnqueueFreezesNativeRouteWithoutCompactingBeforeRetention() throws Exception {
        Fixture f = new Fixture();
        when(f.jdbc.queryForObject(anyString(), eq(Integer.class), eq("native-job"))).thenReturn(0);
        when(f.jdbc.update(startsWith("UPDATE afv_outline_job"), any(), eq("native-job"))).thenReturn(1);
        ObjectNode payload = nativePayload();
        payload.putObject("codexExecution").put("runId", "synthetic-run-id");
        TransactionSynchronizationManager.setActualTransactionActive(true);
        try { f.outline.enqueue(job(payload)); }
        finally { TransactionSynchronizationManager.setActualTransactionActive(false); }
        ArgumentCaptor<String> serialized = ArgumentCaptor.forClass(String.class);
        verify(f.jdbc).update(startsWith("INSERT INTO afv_outline_file_cleanup(job_id,plan_json,next_attempt_at)"), eq("native-job"), serialized.capture(), any());
        OutlineFileCleanupQueue.Plan plan = json.readValue(serialized.getValue(), OutlineFileCleanupQueue.Plan.class);
        assertThat(plan.runnerRoutes()).isEqualTo(Map.of("native-job", "native-original-v1"));
        verify(f.jdbc, never()).update(startsWith("UPDATE afv_outline_job"), any(), any());
        assertThat(payload.path("codexExecution").path("runId").asText()).isEqualTo("synthetic-run-id");
    }

    @Test void outlineCleanupUsesFrozenNativeRouteWhenTheDatabaseTaskRowIsGone() throws Exception {
        Fixture f = new Fixture();
        when(f.jdbc.queryForList(startsWith("SELECT plan_json FROM afv_outline_file_cleanup"), eq(String.class), eq("native-job")))
                .thenReturn(List.of(json.writeValueAsString(nativeOutlinePlan())));
        when(f.jdbc.query(startsWith("SELECT * FROM afv_outline_job"), any(RowMapper.class), eq("native-job")))
                .thenReturn(List.of());
        f.outline.process("native-job");
        var order = inOrder(f.codex, f.files, f.jdbc);
        order.verify(f.codex).deleteJob("native-job", "native-original-v1");
        order.verify(f.files).deleteJobArtifactsExceptWorkbooks("native-job");
        order.verify(f.jdbc).update(eq("DELETE FROM afv_outline_file_cleanup WHERE job_id=?"), eq("native-job"));
        verify(f.codex, never()).deleteJob(anyString());
        verify(f.codex, never()).deleteJob(anyString(), eq("legacy"));
    }

    @Test void projectCleanupUsesFrozenNativeRouteAfterProjectAndTaskRowsAreRemoved() throws Exception {
        Fixture f = new Fixture();
        when(f.jdbc.queryForList(startsWith("SELECT plan_json FROM afv_project_file_cleanup"), eq(String.class), eq(41L)))
                .thenReturn(List.of(json.writeValueAsString(nativeProjectPlan())));
        ReflectionTestUtils.invokeMethod(f.project, "process", 41L);
        var order = inOrder(f.codex, f.jdbc);
        order.verify(f.codex).deleteJob("native-job", "native-original-v1");
        order.verify(f.jdbc).update(eq("DELETE FROM afv_project_file_cleanup WHERE project_id=?"), eq(41L));
        verify(f.codex, never()).deleteJob(anyString());
        verify(f.codex, never()).deleteJob(anyString(), eq("legacy"));
    }

    @Test void runnerRefusalKeepsBothQueuesAndPhysicalSourceFilesForRetry() throws Exception {
        Fixture f = new Fixture();
        when(f.jdbc.queryForList(startsWith("SELECT plan_json FROM afv_outline_file_cleanup"), eq(String.class), eq("native-job")))
                .thenReturn(List.of(json.writeValueAsString(nativeOutlinePlan())));
        when(f.jdbc.query(startsWith("SELECT * FROM afv_outline_job"), any(RowMapper.class), eq("native-job")))
                .thenReturn(List.of());
        when(f.jdbc.queryForList(startsWith("SELECT plan_json FROM afv_project_file_cleanup"), eq(String.class), eq(41L)))
                .thenReturn(List.of(json.writeValueAsString(nativeProjectPlan())));
        when(f.codex.deleteJob("native-job", "native-original-v1")).thenThrow(new BusinessException(409, "still running"));
        f.outline.process("native-job");
        ReflectionTestUtils.invokeMethod(f.project, "process", 41L);
        verifyNoInteractions(f.media);
        verify(f.files, never()).deleteJobArtifactsExceptWorkbooks(anyString());
        verify(f.jdbc, never()).update(startsWith("DELETE FROM afv_outline_file_cleanup"), eq("native-job"));
        verify(f.jdbc, never()).update(startsWith("DELETE FROM afv_project_file_cleanup"), eq(41L));
        verify(f.jdbc).update(startsWith("UPDATE afv_outline_file_cleanup SET attempts=attempts+1"), any(), eq("native-job"));
        verify(f.jdbc).update(startsWith("UPDATE afv_project_file_cleanup SET attempts=attempts+1"), any(), eq(41L));
    }

    @Test void projectDeletionFreezesEachRouteWhilePayloadsStillExist() throws Exception {
        Fixture f = new Fixture();
        ProjectFileCleanupQueue queue = mock(ProjectFileCleanupQueue.class);
        ProjectDeletionCleanupService service = deletion(f, queue);
        List<Object> rows = List.of(row("native-job", nativePayload().toString()),
                row("legacy-job", json.createObjectNode().put("executionEngine", "codex-v1").toString()));
        ReflectionTestUtils.invokeMethod(service, "enqueueFiles", 41L, rows, List.of());
        ArgumentCaptor<ProjectFileCleanupQueue.Plan> capture = ArgumentCaptor.forClass(ProjectFileCleanupQueue.Plan.class);
        verify(queue).enqueue(eq(41L), capture.capture());
        assertThat(capture.getValue().runnerRoutes()).isEqualTo(Map.of("native-job", "native-original-v1"));
    }

    @Test void malformedNonEmptyPayloadRejectsProjectCleanupInsteadOfGuessingLegacy() throws Exception {
        Fixture f = new Fixture();
        ProjectFileCleanupQueue queue = mock(ProjectFileCleanupQueue.class);
        ProjectDeletionCleanupService service = deletion(f, queue);
        assertThatThrownBy(() -> ReflectionTestUtils.invokeMethod(service, "enqueueFiles", 41L,
                List.of(row("native-job", "{broken")), List.of())).isInstanceOf(BusinessException.class)
                .hasMessageContaining("项目与源文件已保留");
        verifyNoInteractions(queue);
    }

    @Test void nonObjectJsonPayloadCannotDiscardRunnerIdentityWhileDeletingProjectFiles() throws Exception {
        Fixture f = new Fixture();
        ProjectFileCleanupQueue queue = mock(ProjectFileCleanupQueue.class);
        ProjectDeletionCleanupService service = deletion(f, queue);
        for (String invalid : List.of("[]", "null", "42", "true", "\"x\""))
            assertThatThrownBy(() -> ReflectionTestUtils.invokeMethod(service, "enqueueFiles", 41L,
                    List.of(row("native-job", invalid)), List.of())).isInstanceOf(BusinessException.class)
                    .hasMessageContaining("项目与源文件已保留");
        verifyNoInteractions(queue);
    }

    @Test void historicalEmptyPayloadsRetainTheirNoRunnerCleanupBehavior() throws Exception {
        Fixture f = new Fixture();
        ProjectFileCleanupQueue queue = mock(ProjectFileCleanupQueue.class);
        ProjectDeletionCleanupService service = deletion(f, queue);
        ReflectionTestUtils.invokeMethod(service, "enqueueFiles", 41L,
                List.of(row("empty-job", ""), row("null-job", null)), List.of());
        ArgumentCaptor<ProjectFileCleanupQueue.Plan> capture = ArgumentCaptor.forClass(ProjectFileCleanupQueue.Plan.class);
        verify(queue).enqueue(eq(41L), capture.capture());
        assertThat(capture.getValue().codexJobIds()).isEmpty();
        assertThat(capture.getValue().runnerRoutes()).isEmpty();
        assertThat(capture.getValue().directories()).isNotEmpty();
    }

    private OutlineFileCleanupQueue.Plan nativeOutlinePlan() {
        return new OutlineFileCleanupQueue.Plan("native-job", null, List.of("native-job"), List.of(), List.of(),
                Map.of("native-job", "native-original-v1"));
    }

    private ProjectFileCleanupQueue.Plan nativeProjectPlan() {
        return new ProjectFileCleanupQueue.Plan(List.of("native-job"), List.of(), List.of(), Map.of("native-job", "native-original-v1"));
    }

    private ObjectNode nativePayload() {
        ObjectNode payload = json.createObjectNode().put("executionEngine", "codex-v1")
                .put("codexModel", "gpt-6.1-sol").put("codexEffort", "ultra");
        OutlineCodexNativeVideoProfile.freeze(payload, "original", OutlineCodexNativeVideoProfile.PROFILE, "a".repeat(64));
        return payload;
    }

    private OutlineJob job(ObjectNode payload) {
        return new OutlineJob("native-job", 41L, 7L, "original", "completed", "", null, null, null,
                payload, null, null, null, null, LocalDateTime.now());
    }

    private Object row(String id, String payload) throws Exception {
        Class<?> type = Class.forName("com.stonewu.fusion.service.project.ProjectDeletionCleanupService$JobRow");
        Constructor<?> constructor = type.getDeclaredConstructor(String.class, long.class, String.class, String.class);
        constructor.setAccessible(true);
        return constructor.newInstance(id, 7L, "stopped", payload);
    }

    private ProjectDeletionCleanupService deletion(Fixture fixture, ProjectFileCleanupQueue queue) {
        return new ProjectDeletionCleanupService(fixture.jdbc, json, queue, mock(StorageConfigService.class),
                fixture.media, root.resolve("workflows").toString(), root.resolve("media").toString());
    }

    private final class Fixture {
        final JdbcTemplate jdbc = mock(JdbcTemplate.class);
        final OutlineCodexClient codex = mock(OutlineCodexClient.class);
        final OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
        final ProjectMediaCleanupService media = mock(ProjectMediaCleanupService.class);
        final PlatformTransactionManager manager = mock(PlatformTransactionManager.class);
        final OutlineFileCleanupQueue outline;
        final ProjectFileCleanupQueue project;

        Fixture() throws Exception {
            when(manager.getTransaction(any())).thenAnswer(ignored -> new SimpleTransactionStatus());
            when(files.readJsonDocuments(anyString())).thenReturn(List.of());
            when(media.collectDescriptors(any())).thenReturn(List.of());
            outline = new OutlineFileCleanupQueue(jdbc, json, codex, files, media, manager);
            project = new ProjectFileCleanupQueue(jdbc, json, codex, media, manager);
        }
    }
}
