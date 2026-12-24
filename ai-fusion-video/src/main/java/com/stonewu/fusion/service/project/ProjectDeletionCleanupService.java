package com.stonewu.fusion.service.project;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.workflow.OutlineCodexNativeVideoProfile;
import com.stonewu.fusion.entity.storage.StorageConfig;
import com.stonewu.fusion.service.storage.StorageConfigService;
import com.stonewu.fusion.service.storage.StorageTypes;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.dao.EmptyResultDataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import java.util.Collections;
import java.util.stream.Stream;

/**
 * 物理清理项目级数据。项目删除是不可逆操作，因此所有后台任务必须先处于终态。
 */
@Service
@Slf4j
public class ProjectDeletionCleanupService {

    private static final Set<String> ACTIVE_JOB_STATUSES = Set.of("queued", "running", "stopping");
    private static final Set<String> ACTIVE_AGENT_STATUSES = Set.of(
            "RUNNING", "WAITING_CONFIRMATION", "WAITING_EXTERNAL", "CANCEL_REQUESTED");

    private final JdbcTemplate jdbc;
    private final ObjectMapper mapper;
    private final ProjectFileCleanupQueue cleanupQueue;
    private final StorageConfigService storageConfigService;
    private final ProjectMediaCleanupService mediaCleanupService;
    private final Path workflowRoot;
    private final Path mediaRoot;

    public ProjectDeletionCleanupService(
            JdbcTemplate jdbc,
            ObjectMapper mapper,
            ProjectFileCleanupQueue cleanupQueue,
            StorageConfigService storageConfigService,
            ProjectMediaCleanupService mediaCleanupService,
            @Value("${OUTLINE_WORKFLOW_PATH:./data/outline-workflows}") String workflowRoot,
            @Value("${app.storage.local-base-path:./data/media}") String mediaRoot) {
        this.jdbc = jdbc;
        this.mapper = mapper;
        this.cleanupQueue = cleanupQueue;
        this.storageConfigService = storageConfigService;
        this.mediaCleanupService = mediaCleanupService;
        this.workflowRoot = Path.of(workflowRoot).toAbsolutePath().normalize();
        this.mediaRoot = Path.of(mediaRoot).toAbsolutePath().normalize();
    }

    @Transactional
    public void deleteProject(Long projectId) {
        lockProject(projectId);
        List<JobRow> jobs = loadJobs(projectId);
        rejectActiveJobs(jobs);

        List<String> conversations = loadConversationIds(projectId, jobs);
        List<RunRow> runs = loadRuns(projectId, conversations);
        Set<String> allConversations = new HashSet<>(conversations);
        runs.stream().map(RunRow::conversationId).filter(value -> value != null && !value.isBlank())
                .forEach(allConversations::add);
        conversations = new ArrayList<>(allConversations);
        lockCleanupTombstones(conversations);
        rejectActiveRuns(runs);
        rejectActiveGenerationTasks(projectId);

        List<ProjectMediaCleanupService.Descriptor> media = mediaCleanupService.collect(projectId);
        enqueueFiles(projectId, jobs, media);
        insertAgentStateTombstones(runs);
        deleteAgentData(conversations, runs);
        deleteGenerationData(projectId);
        deleteOutlineData(projectId, jobs);
        deleteProjectContent(projectId);
    }

    private void lockProject(Long projectId) {
        try {
            jdbc.queryForObject("SELECT id FROM afv_project WHERE id=? AND deleted=0 FOR UPDATE", Long.class, projectId);
        } catch (EmptyResultDataAccessException missing) {
            throw new BusinessException(404, "项目不存在: " + projectId);
        }
    }

    private List<JobRow> loadJobs(Long projectId) {
        return jdbc.query("SELECT id,user_id,status,payload_json FROM afv_outline_job WHERE project_id=? FOR UPDATE",
                (row, index) -> new JobRow(row.getString("id"), row.getLong("user_id"),
                        row.getString("status"), row.getString("payload_json")), projectId);
    }

    private void rejectActiveJobs(List<JobRow> jobs) {
        if (jobs.stream().anyMatch(job -> ACTIVE_JOB_STATUSES.contains(job.status()))) {
            throw new BusinessException(409, "项目还有正在处理的大纲任务，请先停止后再删除");
        }
    }

    private List<String> loadConversationIds(Long projectId, List<JobRow> jobs) {
        Set<String> ids = new HashSet<>(jdbc.queryForList(
                "SELECT conversation_id FROM afv_agent_conversation WHERE project_id=?", String.class, projectId));
        if (!jobs.isEmpty()) {
            String placeholders = placeholders(jobs.size());
            ids.addAll(jdbc.queryForList(
                    "SELECT DISTINCT conversation_id FROM afv_outline_step WHERE job_id IN (" + placeholders + ")",
                    String.class, jobs.stream().map(JobRow::id).toArray()));
        }
        if (!jobs.isEmpty()) {
            ids.addAll(jdbc.queryForList("SELECT conversation_id FROM afv_outline_agent_history_cleanup WHERE job_id IN ("
                    + placeholders(jobs.size()) + ")", String.class, jobs.stream().map(JobRow::id).toArray()));
        }
        ids.removeIf(value -> value == null || value.isBlank());
        return new ArrayList<>(ids);
    }

    private List<RunRow> loadRuns(Long projectId, List<String> conversations) {
        StringBuilder sql = new StringBuilder(
                "SELECT run_id,conversation_id,user_id,agent_state_session_id,status FROM afv_agent_run WHERE project_id=?");
        List<Object> args = new ArrayList<>();
        args.add(projectId);
        if (!conversations.isEmpty()) {
            sql.append(" OR conversation_id IN (").append(placeholders(conversations.size())).append(')');
            args.addAll(conversations);
        }
        sql.append(" FOR UPDATE");
        return jdbc.query(sql.toString(), (row, index) -> new RunRow(row.getString("run_id"),
                row.getString("conversation_id"), row.getLong("user_id"),
                row.getString("agent_state_session_id"),
                row.getString("status")), args.toArray());
    }

    private void lockCleanupTombstones(List<String> conversations) {
        for (String conversation : conversations) {
            jdbc.queryForList("SELECT conversation_id FROM afv_outline_agent_history_cleanup "
                    + "WHERE conversation_id=? FOR UPDATE", String.class, conversation);
        }
    }

    private void rejectActiveRuns(List<RunRow> runs) {
        if (runs.stream().anyMatch(run -> ACTIVE_AGENT_STATUSES.contains(run.status()))) {
            throw new BusinessException(409, "项目还有正在运行的 Agent 任务，请先停止后再删除");
        }
    }

    private void rejectActiveGenerationTasks(Long projectId) {
        Long images = jdbc.queryForObject(
                "SELECT COUNT(*) FROM afv_image_task WHERE project_id=? AND status IN (0,1)", Long.class, projectId);
        Long videos = jdbc.queryForObject(
                "SELECT COUNT(*) FROM afv_video_task WHERE project_id=? AND status IN (0,1)", Long.class, projectId);
        Long composing = jdbc.queryForObject("SELECT COUNT(*) FROM afv_storyboard_episode episode "
                + "JOIN afv_storyboard board ON board.id=episode.storyboard_id "
                + "WHERE board.project_id=? AND episode.compose_status=1", Long.class, projectId);
        if ((images != null && images > 0) || (videos != null && videos > 0)
                || (composing != null && composing > 0)) {
            throw new BusinessException(409, "项目还有正在生成的图片或视频任务，请先停止后再删除");
        }
    }

    private void insertAgentStateTombstones(List<RunRow> runs) {
        // The tombstone must be committed in the same transaction as project
        // deletion and before afv_agent_run is removed. It is deliberately a
        // tiny permanent row: a late SDK callback must never recreate state.
        for (RunRow run : runs) {
            if (run.sessionId() == null || run.sessionId().isBlank()) continue;
            jdbc.update("INSERT IGNORE INTO afv_outline_agent_state_tombstone(user_id,agent_state_session_id,conversation_id) "
                    + "SELECT user_id,?,conversation_id FROM afv_agent_run WHERE run_id=? LIMIT 1",
                    run.sessionId(), run.runId());
        }
    }

    private void deleteAgentData(List<String> conversations, List<RunRow> runs) {
        for (RunRow run : runs) {
            if (run.sessionId() != null && !run.sessionId().isBlank()) {
                // AgentScope prefixes the physical MySQL key with the runtime
                // user id (userId + ':' + sessionId). Remove both forms so
                // legacy rows written before the prefix change are reclaimed too.
                jdbc.update("DELETE FROM afv_agent_state WHERE session_id IN (?,?)",
                        run.sessionId(), run.userId() + ":" + run.sessionId());
            }
            jdbc.update("DELETE FROM afv_agent_event WHERE run_id=?", run.runId());
            jdbc.update("DELETE FROM afv_agent_model_call_usage WHERE run_id=?", run.runId());
        }
        for (String conversation : conversations) {
            jdbc.update("DELETE FROM afv_agent_message WHERE conversation_id=?", conversation);
        }
        for (RunRow run : runs) {
            jdbc.update("DELETE FROM afv_agent_run WHERE run_id=?", run.runId());
        }
        for (String conversation : conversations) {
            jdbc.update("DELETE FROM afv_agent_conversation WHERE conversation_id=?", conversation);
            // The cleanup queue is no longer needed after the project and its
            // Agent history are physically removed. The tombstone above is the
            // durable anti-recreation marker.
            jdbc.update("DELETE FROM afv_outline_agent_history_cleanup WHERE conversation_id=?", conversation);
        }
    }

    private void deleteGenerationData(Long projectId) {
        jdbc.update("DELETE item FROM afv_image_item item JOIN afv_image_task task ON task.id=item.task_id WHERE task.project_id=?", projectId);
        jdbc.update("DELETE item FROM afv_video_item item JOIN afv_video_task task ON task.id=item.task_id WHERE task.project_id=?", projectId);
        jdbc.update("DELETE FROM afv_image_task WHERE project_id=?", projectId);
        jdbc.update("DELETE FROM afv_video_task WHERE project_id=?", projectId);
    }

    private void deleteOutlineData(Long projectId, List<JobRow> jobs) {
        if (!jobs.isEmpty()) {
            String placeholders = placeholders(jobs.size());
            jdbc.update("DELETE FROM afv_outline_file_cleanup WHERE job_id IN (" + placeholders + ")",
                    jobs.stream().map(JobRow::id).toArray());
            jdbc.update("DELETE FROM afv_outline_step WHERE job_id IN (" + placeholders + ")",
                    jobs.stream().map(JobRow::id).toArray());
        }
        jdbc.update("DELETE FROM afv_outline_workflow WHERE project_id=?", projectId);
        jdbc.update("DELETE FROM afv_outline_job WHERE project_id=?", projectId);
    }

    private void deleteProjectContent(Long projectId) {
        jdbc.update("DELETE item FROM afv_storyboard_item item JOIN afv_storyboard storyboard ON storyboard.id=item.storyboard_id WHERE storyboard.project_id=?", projectId);
        jdbc.update("DELETE scene FROM afv_storyboard_scene scene JOIN afv_storyboard storyboard ON storyboard.id=scene.storyboard_id WHERE storyboard.project_id=?", projectId);
        jdbc.update("DELETE episode FROM afv_storyboard_episode episode JOIN afv_storyboard storyboard ON storyboard.id=episode.storyboard_id WHERE storyboard.project_id=?", projectId);
        jdbc.update("DELETE FROM afv_storyboard WHERE project_id=?", projectId);
        jdbc.update("DELETE item FROM afv_script_scene_item item JOIN afv_script script ON script.id=item.script_id WHERE script.project_id=?", projectId);
        jdbc.update("DELETE episode FROM afv_script_episode episode JOIN afv_script script ON script.id=episode.script_id WHERE script.project_id=?", projectId);
        jdbc.update("DELETE FROM afv_script WHERE project_id=?", projectId);
        jdbc.update("DELETE item FROM afv_asset_item item JOIN afv_asset asset ON asset.id=item.asset_id WHERE asset.project_id=?", projectId);
        jdbc.update("DELETE FROM afv_asset WHERE project_id=?", projectId);
        jdbc.update("DELETE FROM afv_project_member WHERE project_id=?", projectId);
        jdbc.update("DELETE FROM afv_project WHERE id=?", projectId);
    }

    private void enqueueFiles(Long projectId, List<JobRow> jobs,
                              List<ProjectMediaCleanupService.Descriptor> media) {
        List<ProjectFileCleanupQueue.Directory> directories = new ArrayList<>();
        List<String> codexJobs = new ArrayList<>();
        Map<String, String> runnerRoutes = new LinkedHashMap<>();
        for (JobRow job : jobs) {
            if (!job.id().matches("[A-Za-z0-9_-]{1,64}")) {
                throw new BusinessException(409, "项目任务目录标识无效，无法安全删除");
            }
            directories.add(new ProjectFileCleanupQueue.Directory(workflowRoot.toString(), job.id()));
            JsonNode payload = parse(job.payloadJson());
            // Completed jobs compact their payload after registering the task
            // cleanup plan. Keep the runner identity in that compact metadata
            // so deleting a project before the asynchronous task cleanup runs
            // still fences every Codex revision.
            if (OutlineCodexNativeVideoProfile.hasValidFrozenSnapshot(payload)
                    && ("codex-v1".equals(payload.path("executionEngine").asText())
                    || payload.path("cleanup").path("runnerJobId").asText().matches("[A-Za-z0-9_-]{1,64}"))) {
                codexJobs.add(job.id());
                runnerRoutes.put(job.id(), OutlineCodexNativeVideoProfile.route(payload));
            }
        }
        Set<Path> roots = new HashSet<>();
        roots.add(mediaRoot);
        StorageConfig config = storageConfigService.getDefaultConfig();
        if (config != null && !StorageTypes.isS3Like(config.getType())
                && config.getBasePath() != null && !config.getBasePath().isBlank()) {
            roots.add(Path.of(config.getBasePath()).toAbsolutePath().normalize());
        }
        for (Path root : roots) {
            Path outlineRoot = root.resolve("outline");
            Set<String> users = new HashSet<>();
            jobs.forEach(job -> users.add(Long.toString(job.userId())));
            if (Files.isDirectory(outlineRoot)) {
                try (Stream<Path> entries = Files.list(outlineRoot)) {
                    entries.map(path -> path.getFileName().toString())
                            .filter(name -> name.matches("[0-9]+"))
                            .forEach(users::add);
                } catch (IOException failure) {
                    throw new BusinessException(503, "无法读取项目媒体目录，请稍后重试删除");
                }
            }
            for (String user : users) {
                directories.add(new ProjectFileCleanupQueue.Directory(root.toString(),
                        "outline/" + user + "/" + projectId));
            }
        }
        cleanupQueue.enqueue(projectId, new ProjectFileCleanupQueue.Plan(codexJobs, directories, media, runnerRoutes));
    }

    private JsonNode parse(String value) {
        if (value == null || value.isBlank()) return mapper.createObjectNode();
        try {
            JsonNode payload = mapper.readTree(value);
            if (payload == null || !payload.isObject())
                throw new BusinessException(409, "大纲任务输入不是有效对象，项目与源文件已保留，请先恢复任务数据");
            return payload;
        } catch (IOException exception) {
            // A malformed non-empty payload cannot safely identify the owning runner.
            throw new BusinessException(409, "大纲任务输入无法解析，项目与源文件已保留，请先恢复任务数据");
        }
    }

    private String placeholders(int size) {
        return String.join(",", Collections.nCopies(size, "?"));
    }

    private record JobRow(String id, long userId, String status, String payloadJson) { }

    private record RunRow(String runId, String conversationId, long userId, String sessionId, String status) { }

}
