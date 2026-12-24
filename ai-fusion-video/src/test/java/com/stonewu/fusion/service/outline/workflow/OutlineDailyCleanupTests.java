package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.service.project.ProjectMediaCleanupService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.mockito.ArgumentCaptor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionSynchronizationManager;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class OutlineDailyCleanupTests {
    private final ObjectMapper mapper = new ObjectMapper();
    @TempDir Path directory;

    @Test void schedulerRunsDailyAndBackfillHasNoIndependentPoll() throws Exception {
        Scheduled schedule = OutlineFileCleanupQueue.class.getMethod("retryPending").getAnnotation(Scheduled.class);
        assertThat(schedule.cron()).isEqualTo("${app.outline.file-cleanup-cron:0 30 3 * * *}");
        assertThat(schedule.zone()).isEqualTo("${app.outline.file-cleanup-zone:Asia/Shanghai}");
        assertThat(OutlineFileCleanupQueue.class.getMethod("backfillCompleted").getAnnotation(Scheduled.class)).isNull();
    }

    @Test void everyResumableStatusIsProtectedEvenWithAStaleQueuedPlan() throws Exception {
        for (String status : List.of("draft", "queued", "running", "stopping", "stopped", "failed", "needs_review")) {
            Fixture f = new Fixture(status, true);
            f.queue.process("job");
            verifyNoInteractions(f.codex, f.files, f.media);
            verify(f.jdbc, never()).update(anyString(), any(), any());
        }
    }

    @Test void sharedReferencesUseCurrentCommittedRowsAfterRunnerQuiescence() throws Exception {
        Fixture f = new Fixture("completed", true);
        f.queue.process("job");
        ArgumentCaptor<TransactionDefinition> definition = ArgumentCaptor.forClass(TransactionDefinition.class);
        verify(f.manager).getTransaction(definition.capture());
        assertThat(definition.getValue().getIsolationLevel()).isEqualTo(TransactionDefinition.ISOLATION_READ_COMMITTED);
        assertThat(definition.getValue().getPropagationBehavior()).isEqualTo(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
    }

    @Test void completionYoungerThanOneDayPreservesAllSourceFiles() throws Exception {
        Fixture f = new Fixture("completed", false);
        f.queue.process("job");
        verifyNoInteractions(f.codex, f.files, f.media);
        verify(f.jdbc, never()).update(anyString(), any(), any());
    }

    @Test void completedCleanupPreservesWorkbooksAndCompletionTimestampAndOnlyUsesOwnedReferences() throws Exception {
        Fixture f = new Fixture("completed", true);
        var video = media("uploaded.mp4");
        var workbook = media("source.xlsx");
        f.plan(List.of(video, workbook));
        when(f.media.deleteIfUnreferenced(video)).thenReturn(true);
        f.queue.process("job");
        verify(f.media).deleteIfUnreferenced(video);
        verify(f.media, never()).deleteIfUnreferenced(workbook);
        verify(f.media, never()).collect(any());
        verify(f.files).deleteJobArtifactsExceptWorkbooks("job");
        verify(f.files, never()).deleteJobDirectory(anyString());
        ArgumentCaptor<String> payloads = ArgumentCaptor.forClass(String.class);
        verify(f.jdbc, times(2)).update(eq("UPDATE afv_outline_job SET payload_json=?,updated_at=updated_at WHERE id=? AND status IN ('completed','cancelled')"), payloads.capture(), eq("job"));
        JsonNode cleaned = mapper.readTree(payloads.getAllValues().getLast());
        assertThat(cleaned.path("template").asText()).isEqualTo("job/template.xlsx");
        assertThat(cleaned.path("replacementPath").asText()).isEqualTo("job/replacement.xlsx");
        assertThat(cleaned.path("sourceFile").path("url").asText()).isEqualTo("/media/source.xlsx");
        assertThat(cleaned.path("replacementFile").path("url").asText()).isEqualTo("/media/replacement.xlsx");
        assertThat(cleaned.path("videos").path("1").has("url")).isFalse();
        assertThat(cleaned.path("videos").path("1").path("name").asText()).isEqualTo("第一集.mp4");
        assertThat(cleaned.path("cleanup").path("completedAt").asText()).isNotBlank();
        assertThat(cleaned.path("cleanup").path("policy").asText()).isEqualTo("terminal-24h-daily-v1");
        verify(f.jdbc).update("DELETE FROM afv_outline_file_cleanup WHERE job_id=?", "job");
    }

    @Test void discardedUploadExpiresOnlyAfterItsOwnRetentionWindow() throws Exception {
        Fixture recent = new Fixture("cancelled", false);
        recent.queue.process("job");
        verifyNoInteractions(recent.codex, recent.files, recent.media);
        Fixture expired = new Fixture("cancelled", true);
        expired.queue.process("job");
        verify(expired.codex).deleteJob("job", "legacy");
        verify(expired.files).deleteJobArtifactsExceptWorkbooks("job");
        verify(expired.jdbc).update("DELETE FROM afv_outline_file_cleanup WHERE job_id=?", "job");
    }

    @Test void liveAssetReferencesKeepSharedMedia() throws Exception {
        Fixture f = new Fixture("completed", true);
        var video = media("shared.mp4");
        f.plan(List.of(video));
        when(f.media.deleteIfUnreferenced(video)).thenReturn(false);
        when(f.media.isReferenced(video)).thenReturn(true);
        f.queue.process("job");
        verify(f.media).isReferenced(video);
        verify(f.jdbc).update("DELETE FROM afv_outline_file_cleanup WHERE job_id=?", "job");
    }

    @Test void nonQuiescentRunnerRefusalPreservesInputsAndRetriesTomorrow() throws Exception {
        Fixture f = new Fixture("completed", true);
        when(f.codex.deleteJob("job", "legacy")).thenThrow(new IllegalStateException("still running"));
        f.queue.process("job");
        verifyNoInteractions(f.files, f.media);
        verify(f.jdbc, never()).update(eq("UPDATE afv_outline_job SET payload_json=?,updated_at=updated_at WHERE id=? AND status IN ('completed','cancelled')"), any(), any());
        verify(f.jdbc).update(contains("INTERVAL 1 DAY),last_error=?"), eq("IllegalStateException"), eq("job"));
    }

    @Test void cleanupReceiptPreventsEndlessBackfillAndNoNewFilesAreDeleted() {
        Fixture f = new Fixture();
        ObjectNode payload = payload();
        payload.putObject("cleanup").put("completedAt", "2026-10-14T00:00:00Z");
        TransactionSynchronizationManager.setActualTransactionActive(true);
        try { f.queue.enqueue(job("completed", payload)); }
        finally { TransactionSynchronizationManager.setActualTransactionActive(false); }
        verifyNoInteractions(f.jdbc, f.codex, f.files, f.media);
    }

    @Test void privateDirectoryCleanupPreservesAllWorkbookInputsAndOtherJobs() throws Exception {
        OutlineWorkflowFiles files = new OutlineWorkflowFiles(mapper, directory.toString());
        Files.createDirectories(directory.resolve("job/nested"));
        Files.createDirectories(directory.resolve("other"));
        for (String name : List.of("job/template.xlsx", "job/source.xlsx", "job/replacement.xlsx", "job/nested/rules.CSV", "other/input.mp4"))
            Files.writeString(directory.resolve(name), "preserve");
        for (String name : List.of("job/source.mp4", "job/nested/frame.png", "job/checkpoint.json"))
            Files.writeString(directory.resolve(name), "expire");
        files.deleteJobArtifactsExceptWorkbooks("job");
        assertThat(directory.resolve("job/source.mp4")).doesNotExist();
        assertThat(directory.resolve("job/nested/frame.png")).doesNotExist();
        assertThat(directory.resolve("job/checkpoint.json")).doesNotExist();
        for (String name : List.of("job/template.xlsx", "job/source.xlsx", "job/replacement.xlsx", "job/nested/rules.CSV", "other/input.mp4"))
            assertThat(Files.readString(directory.resolve(name))).isEqualTo("preserve");
        files.deleteJobArtifactsExceptWorkbooks("job");
    }

    @Test void symlinkIsRejectedBeforeAnyPrivateFileIsRemoved() throws Exception {
        OutlineWorkflowFiles files = new OutlineWorkflowFiles(mapper, directory.toString());
        Files.createDirectories(directory.resolve("job"));
        Files.writeString(directory.resolve("outside.mp4"), "preserve");
        Files.writeString(directory.resolve("job/source.mp4"), "preserve");
        Files.createSymbolicLink(directory.resolve("job/link.mp4"), directory.resolve("outside.mp4"));
        assertThatThrownBy(() -> files.deleteJobArtifactsExceptWorkbooks("job")).isInstanceOf(IOException.class);
        assertThat(Files.readString(directory.resolve("outside.mp4"))).isEqualTo("preserve");
        assertThat(Files.readString(directory.resolve("job/source.mp4"))).isEqualTo("preserve");
    }

    private ProjectMediaCleanupService.Descriptor media(String name) {
        return new ProjectMediaCleanupService.Descriptor(null, directory.toString(), name, "/media/" + name);
    }

    private ObjectNode payload() {
        ObjectNode payload = mapper.createObjectNode().put("template", "job/template.xlsx").put("replacementPath", "job/replacement.xlsx");
        payload.putObject("sourceFile").put("url", "/media/source.xlsx");
        payload.putObject("replacementFile").put("url", "/media/replacement.xlsx");
        payload.putObject("videos").putObject("1").put("name", "第一集.mp4").put("path", "job/input.mp4").put("url", "/media/input.mp4");
        payload.putObject("codexExecution").put("runId", "test");
        return payload;
    }

    private OutlineJob job(String status, ObjectNode payload) {
        return new OutlineJob("job", 49L, 1L, "original", status, "", null, null, null,
                payload, mapper.createObjectNode().put("result", "untouched"), null,
                "/media/final.xlsx", null, LocalDateTime.now().minusDays(2));
    }

    private class Fixture {
        final JdbcTemplate jdbc = mock(JdbcTemplate.class);
        final OutlineCodexClient codex = mock(OutlineCodexClient.class);
        final OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
        final ProjectMediaCleanupService media = mock(ProjectMediaCleanupService.class);
        final PlatformTransactionManager manager = mock(PlatformTransactionManager.class);
        final OutlineFileCleanupQueue queue;
        Fixture() {
            when(manager.getTransaction(any())).thenReturn(new SimpleTransactionStatus());
            queue = new OutlineFileCleanupQueue(jdbc, mapper, codex, files, media, manager);
        }
        Fixture(String status, boolean oldEnough) throws Exception {
            this();
            plan(List.of());
            when(jdbc.query(startsWith("SELECT * FROM afv_outline_job"), any(RowMapper.class), eq("job")))
                    .thenReturn(List.of(job(status, payload())));
            when(jdbc.queryForObject(startsWith("SELECT COUNT(*) FROM afv_outline_job"), eq(Integer.class), eq("job")))
                    .thenReturn(oldEnough ? 1 : 0);
        }
        void plan(List<ProjectMediaCleanupService.Descriptor> descriptors) throws Exception {
            OutlineFileCleanupQueue.Plan plan = new OutlineFileCleanupQueue.Plan("job", 49L, List.of("job"), descriptors, List.of(), Map.of("job", "legacy"));
            when(jdbc.queryForList(startsWith("SELECT plan_json FROM afv_outline_file_cleanup"), eq(String.class), eq("job")))
                    .thenReturn(List.of(mapper.writeValueAsString(plan)));
        }
    }
}
