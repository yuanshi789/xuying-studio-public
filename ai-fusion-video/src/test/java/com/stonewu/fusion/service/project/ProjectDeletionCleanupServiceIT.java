package com.stonewu.fusion.service.project;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.workflow.OutlineCodexClient;
import com.stonewu.fusion.service.storage.StorageConfigService;
import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfSystemProperty;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.transaction.support.TransactionTemplate;

import java.io.IOException;
import java.net.URI;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.clearInvocations;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doCallRealMethod;
import static org.mockito.Mockito.doNothing;
import static org.mockito.Mockito.doReturn;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.spy;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

/** Actual migrated MySQL schema; the protected project 29 exists only in this disposable fixture. */
@EnabledIfSystemProperty(named = "project.deletion.jdbc-url", matches = ".+")
class ProjectDeletionCleanupServiceIT {

    private static final long TARGET = 41L;
    private static final long PROTECTED = 29L;
    private static final long USER = 7L;
    private static final List<String> DOMAIN_TABLES = List.of(
            "afv_agent_state", "afv_agent_event", "afv_agent_model_call_usage", "afv_agent_message",
            "afv_agent_run", "afv_agent_conversation", "afv_outline_agent_history_cleanup",
            "afv_outline_step", "afv_outline_workflow", "afv_outline_job",
            "afv_image_item", "afv_video_item", "afv_image_task", "afv_video_task",
            "afv_storyboard_item", "afv_storyboard_scene", "afv_storyboard_episode", "afv_storyboard",
            "afv_script_scene_item", "afv_script_episode", "afv_script", "afv_asset_item", "afv_asset",
            "afv_project_member", "afv_project");

    private static JdbcTemplate admin;
    private static JdbcTemplate jdbc;
    private static DriverManagerDataSource dataSource;
    private static String schema;
    private static Flyway flyway;

    @TempDir Path root;
    private final ObjectMapper mapper = new ObjectMapper();
    private ProjectMediaCleanupService media;
    private OutlineCodexClient codex;
    private ProjectFileCleanupQueue queue;
    private ProjectDeletionCleanupService service;
    private TransactionTemplate transactions;
    private Fixture target;
    private Fixture protectedProject;
    private Map<String, List<Map<String, Object>>> protectedSnapshot;
    private Path workflowRoot;
    private Path mediaRoot;
    private ProjectMediaCleanupService.Descriptor descriptor;

    @BeforeAll
    static void createDisposableMigratedSchema() {
        String supplied = System.getProperty("project.deletion.jdbc-url");
        assertThat(supplied).startsWith("jdbc:mysql://");
        URI uri = URI.create(supplied.substring("jdbc:".length()));
        assertThat(uri.getHost()).isIn("127.0.0.1", "localhost");
        assertThat(uri.getPort()).isPositive();
        String endpoint = "jdbc:mysql://" + uri.getHost() + ":" + uri.getPort() + "/";
        String options = "?allowPublicKeyRetrieval=true&useSSL=false&serverTimezone=UTC";
        admin = new JdbcTemplate(new DriverManagerDataSource(endpoint + options, "root", ""));
        schema = "project_deletion_it_" + UUID.randomUUID().toString().replace("-", "");
        admin.execute("CREATE DATABASE `" + schema + "` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci");
        dataSource = new DriverManagerDataSource(endpoint + schema + options, "root", "");
        jdbc = new JdbcTemplate(dataSource);
        flyway = Flyway.configure().dataSource(dataSource).locations("classpath:db/migration").load();
        flyway.migrate();
        flyway.validate();
    }

    @AfterAll
    static void discardOnlyTheSchemaCreatedByThisClass() {
        if (admin != null && schema != null && schema.matches("project_deletion_it_[a-f0-9]{32}")) {
            admin.execute("DROP DATABASE `" + schema + "`");
        }
    }

    @BeforeEach
    void insertTwoIndependentProjectsAndDeferPhysicalCleanup() throws IOException {
        for (String table : DOMAIN_TABLES) jdbc.update("DELETE FROM " + table);
        jdbc.update("DELETE FROM afv_outline_agent_state_tombstone");
        jdbc.update("DELETE FROM afv_project_file_cleanup");
        workflowRoot = root.toRealPath().resolve("workflows");
        mediaRoot = root.toRealPath().resolve("media");
        media = mock(ProjectMediaCleanupService.class);
        // Shared-reference decisions belong to the media service tests. This
        // fixture models the successful deletion boundary only inside @TempDir.
        doAnswer(invocation -> {
            Path base = invocation.getArgument(0, Path.class);
            Path directory = invocation.getArgument(1, Path.class);
            assertThat(base).isEqualTo(mediaRoot);
            assertThat(directory.toAbsolutePath().normalize().startsWith(mediaRoot.resolve("outline"))).isTrue();
            assertThat(directory.getFileName().toString()).isEqualTo(Long.toString(TARGET));
            ProjectFileCleanupQueue.deleteDirectory(new ProjectFileCleanupQueue.Directory(
                    base.toString(), base.relativize(directory).toString()));
            return null;
        }).when(media).deleteLocalDirectoryIfUnreferenced(any(Path.class), any(Path.class));
        codex = mock(OutlineCodexClient.class);
        StorageConfigService storage = mock(StorageConfigService.class);
        DataSourceTransactionManager manager = new DataSourceTransactionManager(dataSource);
        transactions = new TransactionTemplate(manager);
        // Enqueue uses its real SQL and transaction synchronization; only the
        // asynchronous cleanup wake-up is held so its durable row can be inspected.
        queue = spy(new ProjectFileCleanupQueue(jdbc, mapper, codex, media, manager));
        doNothing().when(queue).process(anyLong());
        service = new ProjectDeletionCleanupService(jdbc, mapper, queue, storage, media,
                workflowRoot.toString(), mediaRoot.toString());
        protectedProject = insertFixture(PROTECTED);
        protectedSnapshot = domainSnapshot();
        target = insertFixture(TARGET);
        descriptor = new ProjectMediaCleanupService.Descriptor(null, mediaRoot.toString(),
                "uploads/target.png", "/media/uploads/target.png");
        when(media.collect(TARGET)).thenReturn(List.of(descriptor));
        when(media.deleteIfUnreferenced(descriptor)).thenReturn(true);
    }

    @Test
    void physicallyDeletesAllProjectRowsAndKeepsProject29AndDurableCleanupPlan() throws Exception {
        deleteInTransaction();

        // Includes logically deleted descendants, detached historical conversations,
        // child runs, usage, and both prefixed and unprefixed state storage keys.
        assertThat(domainSnapshot()).isEqualTo(protectedSnapshot);
        assertThat(jdbc.queryForList("SELECT agent_state_session_id FROM afv_outline_agent_state_tombstone "
                + "WHERE user_id=? ORDER BY agent_state_session_id", String.class, USER))
                .containsExactlyElementsOf(target.sessions().stream().sorted().toList());
        assertThat(count("afv_outline_agent_state_tombstone")).isEqualTo(target.sessions().size());
        assertThat(count("afv_project_file_cleanup")).isEqualTo(1);
        assertThat(jdbc.queryForObject("SELECT project_id FROM afv_project_file_cleanup", Long.class)).isEqualTo(TARGET);
        ProjectFileCleanupQueue.Plan plan = readPlan();
        assertThat(plan.codexJobIds()).containsExactly(target.job());
        assertThat(plan.media()).containsExactly(descriptor);
        assertThat(plan.directories()).contains(
                new ProjectFileCleanupQueue.Directory(workflowRoot.toString(), target.job()),
                new ProjectFileCleanupQueue.Directory(workflowRoot.toString(), target.replacement()),
                new ProjectFileCleanupQueue.Directory(mediaRoot.toString(), "outline/7/41"),
                new ProjectFileCleanupQueue.Directory(mediaRoot.toString(), "outline/9/41"));
        assertThat(plan.directories()).noneMatch(directory -> directory.relativePath().endsWith("/29")
                || directory.relativePath().equals(protectedProject.job()));
        assertThat(target.source()).hasContent("target-source-41");
        assertThat(protectedProject.source()).hasContent("target-source-29");
        verify(queue, never()).process(TARGET);
        verifyNoInteractions(codex);
        verify(media, never()).deleteIfUnreferenced(any());
        flyway.validate();
    }

    @ParameterizedTest
    @ValueSource(strings = {"queued", "running", "stopping"})
    void activeOutlineTasksRejectDeletionWithoutCommittingAnyCleanup(String status) {
        jdbc.update("UPDATE afv_outline_job SET status=? WHERE id=?", status, target.job());
        assertRejectedAndUnchanged("大纲任务");
    }

    @ParameterizedTest
    @ValueSource(strings = {"RUNNING", "WAITING_CONFIRMATION", "WAITING_EXTERNAL", "CANCEL_REQUESTED"})
    void activeChildAgentRunsRejectDeletionEvenWhenTheRootIsTerminal(String status) {
        jdbc.update("UPDATE afv_agent_run SET status=? WHERE run_id=?", status, target.childRun());
        assertRejectedAndUnchanged("Agent 任务");
    }

    @ParameterizedTest
    @CsvSource({"afv_image_task,0", "afv_image_task,1", "afv_video_task,0", "afv_video_task,1"})
    void activeGenerationTasksRejectDeletion(String table, int status) {
        jdbc.update("UPDATE " + table + " SET status=? WHERE project_id=?", status, TARGET);
        assertRejectedAndUnchanged("图片或视频任务");
    }

    @Test
    void activeVideoCompositionRejectsDeletion() {
        jdbc.update("UPDATE afv_storyboard_episode episode JOIN afv_storyboard board ON board.id=episode.storyboard_id "
                + "SET episode.compose_status=1 WHERE board.project_id=?", TARGET);
        assertRejectedAndUnchanged("图片或视频任务");
    }

    @Test
    void rollbackAfterAllDeleteSqlRestoresRowsAndNeverDeletesFiles() {
        Map<String, List<Map<String, Object>>> before = domainSnapshot();
        assertThatThrownBy(() -> transactions.executeWithoutResult(ignored -> {
            service.deleteProject(TARGET);
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM afv_project WHERE id=?", Long.class, TARGET)).isZero();
            assertThat(count("afv_project_file_cleanup")).isEqualTo(1);
            assertThat(count("afv_outline_agent_state_tombstone")).isEqualTo(target.sessions().size());
            throw new IllegalStateException("fixture forces rollback after deletion");
        })).hasMessageContaining("fixture forces rollback");

        assertThat(domainSnapshot()).isEqualTo(before);
        assertThat(count("afv_project_file_cleanup")).isZero();
        assertThat(count("afv_outline_agent_state_tombstone")).isZero();
        assertThat(target.source()).hasContent("target-source-41");
        assertThat(target.projectMedia()).hasContent("project-media-41");
        assertThat(protectedProject.source()).hasContent("target-source-29");
        verify(queue, never()).process(anyLong());
        verifyNoInteractions(codex);
        verify(media, never()).deleteIfUnreferenced(any());
    }

    @Test
    void failedCodexCleanupRetainsPlanAndFilesUntilAnIdempotentRetrySucceeds() throws Exception {
        deleteInTransaction();
        String originalPlan = jdbc.queryForObject("SELECT plan_json FROM afv_project_file_cleanup WHERE project_id=?",
                String.class, TARGET);
        when(codex.deleteJob(target.job())).thenThrow(new BusinessException(409, "runner has not exited"));
        doCallRealMethod().when(queue).process(TARGET);
        queue.process(TARGET);

        assertThat(jdbc.queryForObject("SELECT plan_json FROM afv_project_file_cleanup WHERE project_id=?",
                String.class, TARGET)).isEqualTo(originalPlan);
        assertThat(jdbc.queryForObject("SELECT attempts FROM afv_project_file_cleanup WHERE project_id=?",
                Integer.class, TARGET)).isEqualTo(1);
        assertThat(jdbc.queryForObject("SELECT next_attempt_at>UTC_TIMESTAMP(3) FROM afv_project_file_cleanup WHERE project_id=?",
                Boolean.class, TARGET)).isTrue();
        assertThat(target.source()).hasContent("target-source-41");
        assertThat(target.projectMedia()).hasContent("project-media-41");
        assertThat(domainSnapshot()).isEqualTo(protectedSnapshot);

        doReturn(mapper.createObjectNode().put("deleted", true)).when(codex).deleteJob(target.job());
        jdbc.update("UPDATE afv_project_file_cleanup SET next_attempt_at=UTC_TIMESTAMP(3) WHERE project_id=?", TARGET);
        queue.process(TARGET);
        assertThat(count("afv_project_file_cleanup")).isZero();
        assertThat(target.source()).doesNotExist();
        assertThat(target.projectMedia()).doesNotExist();
        assertThat(protectedProject.source()).hasContent("target-source-29");
        assertThat(protectedProject.projectMedia()).hasContent("project-media-29");
        assertThat(domainSnapshot()).isEqualTo(protectedSnapshot);
        verify(media).deleteIfUnreferenced(descriptor);
    }

    @Test
    void projectWithoutJobsStillQueuesItsMediaDirectoryAcrossUsers() throws IOException {
        long emptyProject = 52L;
        insert("afv_project", "id", emptyProject, "name", "no job", "owner_type", 1, "owner_id", USER);
        Path oldMedia = mediaRoot.resolve("outline/15/52/evidence.png");
        Files.createDirectories(oldMedia.getParent());
        Files.writeString(oldMedia, "media without an outline job");
        when(media.collect(emptyProject)).thenReturn(List.of());
        transactions.executeWithoutResult(ignored -> service.deleteProject(emptyProject));
        ArgumentCaptor<ProjectFileCleanupQueue.Plan> captured = ArgumentCaptor.forClass(ProjectFileCleanupQueue.Plan.class);
        verify(queue).enqueue(eq(emptyProject), captured.capture());
        assertThat(captured.getValue().codexJobIds()).isEmpty();
        assertThat(captured.getValue().directories()).contains(
                new ProjectFileCleanupQueue.Directory(mediaRoot.toString(), "outline/15/52"));
        assertThat(oldMedia).hasContent("media without an outline job");
    }

    private void assertRejectedAndUnchanged(String message) {
        Map<String, List<Map<String, Object>>> before = domainSnapshot();
        clearInvocations(queue);
        assertThatThrownBy(this::deleteInTransaction).isInstanceOfSatisfying(BusinessException.class, failure -> {
            assertThat(failure.getCode()).isEqualTo(409);
            assertThat(failure.getMessage()).contains(message);
        });
        assertThat(domainSnapshot()).isEqualTo(before);
        assertThat(count("afv_project_file_cleanup")).isZero();
        assertThat(count("afv_outline_agent_state_tombstone")).isZero();
        assertThat(target.source()).hasContent("target-source-41");
        assertThat(protectedProject.source()).hasContent("target-source-29");
        verify(queue, never()).enqueue(anyLong(), any());
        verify(queue, never()).process(anyLong());
        verifyNoInteractions(codex);
    }

    private void deleteInTransaction() {
        transactions.executeWithoutResult(ignored -> service.deleteProject(TARGET));
    }

    private ProjectFileCleanupQueue.Plan readPlan() throws IOException {
        return mapper.readValue(jdbc.queryForObject("SELECT plan_json FROM afv_project_file_cleanup WHERE project_id=?",
                String.class, TARGET), ProjectFileCleanupQueue.Plan.class);
    }

    private Map<String, List<Map<String, Object>>> domainSnapshot() {
        Map<String, List<Map<String, Object>>> snapshot = new LinkedHashMap<>();
        for (String table : DOMAIN_TABLES) {
            snapshot.put(table, jdbc.queryForList("SELECT * FROM " + table + " ORDER BY 1,2,3"));
        }
        return snapshot;
    }

    private long count(String table) {
        return jdbc.queryForObject("SELECT COUNT(*) FROM " + table, Long.class);
    }

    private Fixture insertFixture(long project) throws IOException {
        long id = project * 100;
        String job = "original_" + project;
        String replacement = "replacement_" + project;
        String conversation = "conversation_" + project;
        String historical = "historical_" + project;
        String runOnly = "run_only_" + project;
        String rootRun = "root_" + project;
        String childRun = "child_" + project;
        insert("afv_project", "id", project, "name", "fixture " + project, "owner_type", 1, "owner_id", USER);
        insert("afv_project_member", "id", id, "project_id", project, "user_id", USER);
        insert("afv_asset", "id", id, "project_id", project, "name", "asset");
        insert("afv_asset_item", "id", id, "asset_id", id);
        insert("afv_asset_item", "id", id + 1, "asset_id", id, "deleted", 1);
        insert("afv_script", "id", id, "project_id", project);
        insert("afv_script_episode", "id", id, "script_id", id);
        insert("afv_script_scene_item", "id", id, "script_id", id, "episode_id", id);
        insert("afv_storyboard", "id", id, "project_id", project, "script_id", id);
        insert("afv_storyboard_episode", "id", id, "storyboard_id", id, "script_episode_id", id);
        insert("afv_storyboard_scene", "id", id, "storyboard_id", id, "episode_id", id);
        insert("afv_storyboard_item", "id", id, "storyboard_id", id, "storyboard_episode_id", id, "storyboard_scene_id", id);
        for (String kind : List.of("image", "video")) {
            insert("afv_" + kind + "_task", "id", id, "task_id", kind + "_" + project,
                    "project_id", project, "user_id", USER, "status", 2);
            insert("afv_" + kind + "_item", "id", id, "task_id", id, "status", 1);
        }
        insert("afv_outline_job", "id", job, "project_id", project, "user_id", USER,
                "kind", "original", "status", "completed", "payload_json", "{\"executionEngine\":\"codex-v1\"}",
                "result_json", "{\"approved\":true}");
        insert("afv_outline_job", "id", replacement, "project_id", project, "user_id", USER,
                "kind", "replacement", "status", "stopped", "payload_json", "{}", "source_job_id", job);
        insert("afv_outline_workflow", "project_id", project, "original_job_id", job, "replacement_job_id", replacement);
        insert("afv_outline_step", "job_id", job, "step_key", "stage", "conversation_id", conversation,
                "status", "completed", "result_json", "{}");
        for (String conv : List.of(conversation, historical, runOnly)) {
            insert("afv_agent_conversation", "conversation_id", conv, "user_id", USER,
                    "project_id", conv.equals(conversation) ? project : null, "deleted", conv.equals(historical) ? 1 : 0);
            insert("afv_agent_message", "conversation_id", conv, "role", "assistant", "content", "fixture", "message_order", 1);
        }
        // The superseded conversation is reachable only through the cleanup queue;
        // it no longer appears in the current outline step or project index.
        for (String conv : List.of(conversation, historical)) {
            insert("afv_outline_agent_history_cleanup", "conversation_id", conv, "job_id", job,
                    "step_key", "stage", "user_id", USER);
        }
        List<String> sessions = new ArrayList<>();
        sessions.add(insertRun(rootRun, conversation, project, null));
        sessions.add(insertRun(childRun, conversation, null, rootRun));
        sessions.add(insertRun("retired_" + project, historical, null, null));
        sessions.add(insertRun("isolated_" + project, runOnly, project, null));
        Path source = workflowRoot.resolve(job).resolve("input.mp4");
        Files.createDirectories(source.getParent());
        Files.writeString(source, "target-source-" + project);
        Files.createDirectories(workflowRoot.resolve(replacement));
        Files.writeString(workflowRoot.resolve(replacement).resolve("result.xlsx"), "replacement fixture");
        Path projectMedia = mediaRoot.resolve("outline/7/" + project + "/evidence.png");
        Files.createDirectories(projectMedia.getParent());
        Files.writeString(projectMedia, "project-media-" + project);
        Files.createDirectories(mediaRoot.resolve("outline/9/" + project));
        return new Fixture(job, replacement, childRun, sessions, source, projectMedia);
    }

    private String insertRun(String run, String conversation, Long project, String parent) {
        String session = "afv:v2:" + run + ":video_outline";
        LocalDateTime started = LocalDateTime.of(2026, 10, 3, 0, 0);
        insert("afv_agent_run", "run_id", run, "conversation_id", conversation, "user_id", USER,
                "project_id", project, "parent_run_id", parent, "parent_tool_call_id", parent == null ? null : "child-tool",
                "agent_name", parent == null ? null : "child", "kernel_fingerprint", "fixture",
                "agent_definition_snapshot_json", "{}", "agent_state_session_id", session, "status", "COMPLETED",
                "deadline_at", started.plusHours(1), "started_at", started);
        insert("afv_agent_event", "run_id", run, "sequence_no", 1, "raw_event_type", "TEXT",
                "payload_json", "{}", "publish_required", 0, "publish_status", "NOT_REQUIRED");
        insert("afv_agent_model_call_usage", "run_id", run, "model_call_id", "call", "provider", "fixture",
                "model_code", "fixture", "status", "COMPLETED", "settlement_status", "SETTLED", "started_at", started);
        for (String physicalSession : List.of(session, USER + ":" + session)) {
            insert("afv_agent_state", "session_id", physicalSession, "state_key", "agent_state", "state_data", "{}");
        }
        return session;
    }

    /** Test-only column names are constants; all fixture values use JDBC parameters. */
    private void insert(String table, Object... values) {
        List<String> columns = new ArrayList<>();
        List<Object> arguments = new ArrayList<>();
        for (int i = 0; i < values.length; i += 2) {
            columns.add((String) values[i]);
            arguments.add(values[i + 1]);
        }
        jdbc.update("INSERT INTO " + table + "(" + String.join(",", columns) + ") VALUES ("
                + String.join(",", Collections.nCopies(arguments.size(), "?")) + ")", arguments.toArray());
    }

    private record Fixture(String job, String replacement, String childRun, List<String> sessions,
                           Path source, Path projectMedia) { }
}
