package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.project.ProjectService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.InOrder;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.ArgumentMatchers.startsWith;
import static org.mockito.Mockito.inOrder;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineWorkflowAutoStartTests {
    private static final String LOCK_JOB = "SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE";
    private static final String GET_JOB = "SELECT * FROM afv_outline_job WHERE id=?";
    private static final String LOCK_PROJECT = "SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE";
    private static final String SCAN = "SELECT * FROM afv_outline_job WHERE kind='original' AND status='draft' ORDER BY created_at FOR UPDATE SKIP LOCKED";
    private static final String AUTO_QUEUE = "UPDATE afv_outline_job SET status='queued',progress='全集视频已上传，等待后台处理',error=NULL,worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=? AND kind='original' AND status='draft'";
    private final ObjectMapper mapper = new ObjectMapper();
    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final PlatformTransactionManager manager = mock(PlatformTransactionManager.class);
    private final ProjectService projects = mock(ProjectService.class);
    private final AtomicReference<OutlineJob> persisted = new AtomicReference<>();
    private final Map<String, Object> workflow = new HashMap<>();
    private OutlineWorkflowStore store;
    private OutlineWorkflowFiles files;
    @TempDir Path root;

    @BeforeEach
    void setup() throws Exception {
        files = new OutlineWorkflowFiles(mapper, root.toString());
        Files.createDirectories(files.path("job"));
        Files.write(files.path("job/1.mp4"), new byte[]{1});
        Files.write(files.path("job/2.mp4"), new byte[]{2});
        store = new OutlineWorkflowStore(jdbc, new TransactionTemplate(manager), mapper, projects, files);
        when(manager.getTransaction(any())).thenAnswer(call -> new SimpleTransactionStatus());
        when(jdbc.query(eq(LOCK_JOB), anyJobMapper(), eq("job"))).thenAnswer(call -> List.of(persisted.get()));
        when(jdbc.query(eq(GET_JOB), anyJobMapper(), eq("job"))).thenAnswer(call -> List.of(persisted.get()));
        when(jdbc.query(eq(SCAN), anyJobMapper())).thenAnswer(call -> List.of(persisted.get()));
        workflow.put("original_job_id", "job");
        workflow.put("active_job_id", "job");
        when(jdbc.queryForMap(LOCK_PROJECT, 11L)).thenReturn(workflow);
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        when(jdbc.update(eq("UPDATE afv_outline_job SET payload_json=?,updated_at=NOW(3) WHERE id=?"), anyString(), eq("job")))
                .thenAnswer(call -> {
                    persisted.set(copy(persisted.get(), persisted.get().status(), mapper.readTree(call.getArgument(1, String.class))));
                    return 1;
                });
        when(jdbc.update(AUTO_QUEUE, "job")).thenAnswer(call -> {
            persisted.set(copy(persisted.get(), "queued", persisted.get().payload()));
            return 1;
        });
        persisted.set(job("original", "draft", payload(false), null, 3L));
    }

    @Test
    void finalUploadPersistsManifestAndQueuesInTheSameTransactionWithoutBrowserStart() throws Exception {
        JsonNode before = persisted.get().payload().deepCopy();
        byte[] firstVideo = Files.readAllBytes(files.path("job/1.mp4"));

        OutlineJob response = store.draftUpdate("job", job -> {
            ObjectNode payload = job.payload().deepCopy();
            payload.withObject("videos").putObject("2").put("path", "job/2.mp4");
            store.savePayload(job.id(), payload);
        });

        assertThat(response.status()).isEqualTo("queued");
        assertThat(response.payload().path("videos").size()).isEqualTo(2);
        assertThat(before.path("videos").size()).isEqualTo(1);
        assertThat(Files.readAllBytes(files.path("job/1.mp4"))).isEqualTo(firstVideo);
        assertThat(Files.readAllBytes(files.path("job/2.mp4"))).containsExactly((byte) 2);
        InOrder order = inOrder(jdbc, manager);
        order.verify(jdbc).query(eq(LOCK_JOB), anyJobMapper(), eq("job"));
        order.verify(jdbc).update(eq("UPDATE afv_outline_job SET payload_json=?,updated_at=NOW(3) WHERE id=?"), anyString(), eq("job"));
        order.verify(jdbc).queryForMap(LOCK_PROJECT, 11L);
        order.verify(jdbc).update(AUTO_QUEUE, "job");
        order.verify(manager).commit(any());
        verify(manager, times(1)).commit(any());
        verify(manager, never()).rollback(any());
    }

    @Test
    void largeProjectVideoQueuesOnlyForTheFrozenFrameMode() throws Exception {
        ReflectionTestUtils.setField(store, "extractionEngine", "project-video");
        byte[] bytes = OutlineProjectVideoExtractionTests.videoOfSize(10 * 1024 * 1024 + 1);
        Files.write(files.path("job/1.mp4"), bytes);
        ObjectNode payload = mapper.createObjectNode().put("executionEngine", OutlineProjectVideoExtraction.ENGINE)
                .put("projectVideoVersion", OutlineProjectVideoExtraction.VERSION);
        payload.putArray("expectedEpisodes").add(1);
        payload.putObject("videos").putObject("1").put("path", "job/1.mp4").put("size", bytes.length)
                .put("sha256", OutlineCodexHashes.bytes(bytes));
        persisted.set(copy(persisted.get(), "draft", payload));
        store.recoverCompleteDrafts();
        assertThat(persisted.get().status()).isEqualTo("draft");
        verify(jdbc, never()).update(AUTO_QUEUE, "job");

        payload.put("projectVideoVersion", OutlineProjectVideoExtraction.FRAME_VERSION);
        store.recoverCompleteDrafts();
        assertThat(persisted.get().status()).isEqualTo("queued");
        verify(jdbc).update(AUTO_QUEUE, "job");
    }

    @ParameterizedTest
    @ValueSource(strings = {"failed", "stopped"})
    void retryAdvancesOnlyTheRejectedVideoRevisionAndKeepsTheDraftForRestore(String status) throws Exception {
        ReflectionTestUtils.setField(store, "extractionEngine", "project-video");
        ObjectNode payload = mapper.createObjectNode().put("executionEngine", OutlineProjectVideoExtraction.ENGINE)
                .put("projectVideoVersion", OutlineProjectVideoExtraction.FRAME_VERSION).put("lengthRevision", 2);
        ObjectNode result = mapper.createObjectNode().put("rejectedReviewRevision", 2);
        result.putObject("originalCheckpoints").put("1", "a".repeat(64));
        persisted.set(new OutlineJob("job", 11L, 7L, "original", status, "", null, null, 3L,
                payload, result, null, null, null, LocalDateTime.now()));
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status='queued'"), isNull(), anyString(), eq("job")))
                .thenAnswer(call -> {
                    persisted.set(copy(persisted.get(), "queued", mapper.readTree(call.getArgument(2, String.class))));
                    return 1;
                });
        var allowed = List.of("failed", "stopped");
        OutlineJob retry = store.enqueue("job", allowed, null);
        assertThat(retry.payload().path("lengthRevision").asInt()).isEqualTo(3);
        assertThat(retry.result()).isEqualTo(result);
        assertThat(store.enqueue("job", allowed, null)).isSameAs(retry);
        persisted.set(copy(retry, "failed", retry.payload()));
        assertThat(store.enqueue("job", allowed, null).payload().path("lengthRevision").asInt()).isEqualTo(3);
        assertThat(payload.path("lengthRevision").asInt()).isEqualTo(2);
    }

    @Test
    void incompleteUploadRemainsDraftWithoutStartingModelWork() {
        OutlineJob result = store.draftUpdate("job", job -> store.savePayload(job.id(), job.payload()));

        assertThat(result.status()).isEqualTo("draft");
        verify(jdbc, never()).update(eq(AUTO_QUEUE), anyString());
        verifyNoInteractions(projects);
    }

    @Test
    void scheduledRecoveryQueuesAnAlreadyPersistedCompleteDraftAndStartIsIdempotent() {
        persisted.set(job("original", "draft", payload(true), null, 3L));

        store.recoverExpired();
        OutlineJob firstStart = store.enqueue("job", List.of("draft"), null);
        OutlineJob concurrentStart = store.enqueue("job", List.of("draft"), null);
        store.recoverCompleteDrafts();

        assertThat(firstStart.status()).isEqualTo("queued");
        assertThat(concurrentStart).isSameAs(firstStart);
        verify(jdbc, times(1)).update(AUTO_QUEUE, "job");
        verify(jdbc, times(1)).queryForMap(LOCK_PROJECT, 11L);
        verify(jdbc, times(2)).query(eq(SCAN), anyJobMapper());
        verify(jdbc, never()).update(startsWith("UPDATE afv_outline_job SET payload_json="), any(Object[].class));
    }

    @ParameterizedTest
    @ValueSource(strings = {"queued", "running", "completed", "stopping", "stopped", "cancelled", "failed", "needs_review"})
    void recoveryNeverRestartsNonDraftJobsEvenIfTheyWereInAnEarlierCandidateSnapshot(String status) {
        persisted.set(job("original", status, payload(true), null, 3L));

        store.recoverCompleteDrafts();

        assertThat(persisted.get().status()).isEqualTo(status);
        verify(jdbc, never()).update(anyString(), any(Object[].class));
        verifyNoInteractions(projects);
    }

    @ParameterizedTest
    @ValueSource(strings = {"original_job_id", "active_job_id"})
    void recoveryCannotReviveAnOldProjectVersionOrStealAnotherTasksSlot(String pointer) {
        persisted.set(job("original", "draft", payload(true), null, 3L));
        workflow.put(pointer, "newer-job");

        store.recoverCompleteDrafts();

        assertThat(persisted.get().status()).isEqualTo("draft");
        verify(jdbc, never()).update(anyString(), any(Object[].class));
    }

    @Test
    void draftWithoutItsActiveProjectPointerIsNotAutomaticallyReactivated() {
        persisted.set(job("original", "draft", payload(true), null, 3L));
        workflow.remove("active_job_id");

        store.recoverCompleteDrafts();

        verify(jdbc, never()).update(anyString(), any(Object[].class));
    }

    @Test
    void revokedProjectAccessPreventsAutomaticAndExplicitDraftStart() {
        persisted.set(job("original", "draft", payload(true), null, 3L));
        when(projects.canAccessProject(11L, 7L)).thenReturn(false);

        store.recoverCompleteDrafts();

        assertThat(persisted.get().status()).isEqualTo("draft");
        assertThatThrownBy(() -> store.enqueue("job", List.of("draft"), null))
                .isInstanceOf(BusinessException.class).hasMessageContaining("无权访问");
        verify(jdbc, never()).update(anyString(), any(Object[].class));
    }

    @ParameterizedTest
    @ValueSource(strings = {"missingManifest", "emptyManifest", "duplicateEpisode", "missingEpisode", "textEpisode",
            "fractionEpisode", "missingVideo", "placeholder", "blankPath", "foreignPath", "traversalPath", "extraVideo"})
    void malformedOrIncompleteManifestCannotQueue(String defect) {
        ObjectNode payload = payload(true);
        switch (defect) {
            case "missingManifest" -> payload.remove("expectedEpisodes");
            case "emptyManifest" -> payload.putArray("expectedEpisodes");
            case "duplicateEpisode" -> payload.putArray("expectedEpisodes").add(1).add(1);
            case "missingEpisode" -> payload.putArray("expectedEpisodes").add(1).add(3);
            case "textEpisode" -> payload.putArray("expectedEpisodes").add(1).add("2");
            case "fractionEpisode" -> payload.putArray("expectedEpisodes").add(1).add(2.0);
            case "missingVideo" -> payload.withObject("videos").remove("2");
            case "placeholder" -> payload.withObject("videos").putNull("2");
            case "blankPath" -> payload.withObject("videos").putObject("2").put("path", "");
            case "foreignPath" -> payload.withObject("videos").putObject("2").put("path", "other/2.mp4");
            case "traversalPath" -> payload.withObject("videos").putObject("2").put("path", "job/../other/2.mp4");
            case "extraVideo" -> payload.withObject("videos").putObject("3").put("path", "job/2.mp4");
            default -> throw new AssertionError(defect);
        }
        persisted.set(job("original", "draft", payload, null, 3L));

        store.recoverCompleteDrafts();

        assertThat(persisted.get().status()).isEqualTo("draft");
        verify(jdbc, never()).update(anyString(), any(Object[].class));
        assertThatThrownBy(() -> store.enqueue("job", List.of("draft"), null)).hasMessageContaining("完整保存");
    }

    @ParameterizedTest
    @ValueSource(strings = {"missing", "empty"})
    void savedReferencesMustPointToNonemptyVideoFiles(String condition) throws Exception {
        persisted.set(job("original", "draft", payload(true), null, 3L));
        if (condition.equals("missing")) Files.delete(files.path("job/2.mp4"));
        else Files.write(files.path("job/2.mp4"), new byte[0]);

        store.recoverCompleteDrafts();

        verify(jdbc, never()).update(anyString(), any(Object[].class));
        verifyNoInteractions(projects);
    }

    @ParameterizedTest
    @ValueSource(strings = {"replacement", "import", "sourceLinked"})
    void onlyOriginalVideoExtractionDraftsAreEligible(String type) {
        persisted.set(job(type.equals("replacement") ? "replacement" : "original", "draft", payload(true),
                type.equals("sourceLinked") ? "source-job" : null, type.equals("import") ? null : 3L));

        store.recoverCompleteDrafts();

        verify(jdbc, never()).update(anyString(), any(Object[].class));
        verifyNoInteractions(projects);
    }

    @Test
    void uploadOperationFailureRollsBackWithoutEnqueueing() {
        assertThatThrownBy(() -> store.draftUpdate("job", job -> { throw new BusinessException(500, "保存失败"); }))
                .hasMessageContaining("保存失败");

        verify(manager).rollback(any());
        verify(manager, never()).commit(any());
        verify(jdbc, never()).update(anyString(), any(Object[].class));
    }

    @Test
    void historicalCompleteDraftWithoutCurrentProfileIsNotAutomaticallyQueued() {
        OutlineJob old = job("original", "draft", payload(true), null, 3L);
        ((ObjectNode) old.payload()).remove(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD);
        persisted.set(old);

        store.recoverCompleteDrafts();

        assertThat(persisted.get().status()).isEqualTo("draft");
        verify(jdbc, never()).update(anyString(), any(Object[].class));
        verifyNoInteractions(projects);
    }

    private ObjectNode payload(boolean complete) {
        ObjectNode payload = mapper.createObjectNode().put("title", "测试剧").put("template", "job/template.xlsx");
        payload.putArray("expectedEpisodes").add(1).add(2);
        ObjectNode videos = payload.putObject("videos");
        videos.putObject("1").put("path", "job/1.mp4");
        if (complete) videos.putObject("2").put("path", "job/2.mp4");
        return payload;
    }

    private OutlineJob job(String kind, String status, JsonNode payload, String sourceId, Long model) {
        if ("original".equals(kind) && sourceId == null && model != null) {
            ObjectNode nativePayload = (ObjectNode) payload;
            nativePayload.put("executionEngine", "codex-v1").put("codexModel", "gpt-6.1-sol")
                    .put("codexEffort", "max").put("codexConfigVersion", "codex-outline-v1");
            OutlineCodexNativeVideoProfile.freeze(nativePayload, "original",
                    OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE, "e".repeat(64));
        }
        return new OutlineJob("job", 11, 7, kind, status, "", null, sourceId, model,
                payload, null, null, null, null, LocalDateTime.of(2026, 9, 26, 12, 0));
    }

    private OutlineJob copy(OutlineJob before, String status, JsonNode payload) {
        return new OutlineJob(before.id(), before.projectId(), before.userId(), before.kind(), status,
                before.progress(), before.error(), before.sourceJobId(), before.modelId(), payload,
                before.result(), before.mapping(), before.fileUrl(), before.workerToken(), before.updatedAt());
    }

    private RowMapper<OutlineJob> anyJobMapper() { return any(); }
}
