package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.service.project.ProjectMediaCleanupService;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.sql.ResultSet;
import java.sql.SQLException;
import java.io.IOException;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Set;

/**
 * Durable, job-scoped cleanup for completed or explicitly discarded outline workflows.
 *
 * <p>The final outline stays in {@code afv_outline_job.result_json} and its
 * workbook stays at {@code file_url}. Original/replacement/template workbooks
 * remain available. Video inputs and intermediate runner artifacts are eligible
 * only after the job has been completed or discarded for at least 24 hours; a daily sweep
 * rechecks the live state before removing them.
 * A failed physical delete leaves the complete plan in this queue for retry.</p>
 */
@Service
@Slf4j
public class OutlineFileCleanupQueue {
    private final JdbcTemplate jdbc;
    private final ObjectMapper mapper;
    private final OutlineCodexClient codex;
    private final OutlineWorkflowFiles files;
    private final ProjectMediaCleanupService media;
    private final TransactionTemplate transactions;
    @Value("${app.outline.file-cleanup-enabled:true}")
    private boolean enabled = true;

    public OutlineFileCleanupQueue(JdbcTemplate jdbc, ObjectMapper mapper, OutlineCodexClient codex,
            OutlineWorkflowFiles files, ProjectMediaCleanupService media,
            PlatformTransactionManager manager) {
        this.jdbc = jdbc;
        this.mapper = mapper;
        this.codex = codex;
        this.files = files;
        this.media = media;
        this.transactions = new TransactionTemplate(manager);
        this.transactions.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
        // See references committed while the runner is being quiesced, not an older MySQL snapshot.
        this.transactions.setIsolationLevel(TransactionDefinition.ISOLATION_READ_COMMITTED);
    }

    /** JSON-safe cleanup description. The plan contains no credentials. */
    public record Plan(String jobId, Long projectId, List<String> runnerJobIds,
            List<ProjectMediaCleanupService.Descriptor> media,
            List<ProjectMediaCleanupService.Descriptor> checkpointMedia, Map<String, String> runnerRoutes) {
        /** Compatibility constructor for plans written by the first queue version. */
        public Plan(String jobId, List<String> runnerJobIds,
                List<ProjectMediaCleanupService.Descriptor> media) {
            this(jobId, null, runnerJobIds, media, List.of(), null);
        }

        /** Compatibility constructor for plans written before executor routes were persisted. */
        public Plan(String jobId, Long projectId, List<String> runnerJobIds,
                List<ProjectMediaCleanupService.Descriptor> media,
                List<ProjectMediaCleanupService.Descriptor> checkpointMedia) {
            this(jobId, projectId, runnerJobIds, media, checkpointMedia, null);
        }

        public Plan {
            runnerJobIds = runnerJobIds == null ? List.of() : List.copyOf(runnerJobIds);
            media = media == null ? List.of() : List.copyOf(media);
            checkpointMedia = checkpointMedia == null ? List.of() : List.copyOf(checkpointMedia);
            if (runnerRoutes == null) {
                // Plans written before native routing existed belong to the legacy runner.
                Map<String, String> legacy = new LinkedHashMap<>();
                runnerJobIds.forEach(id -> legacy.put(id, "legacy"));
                runnerRoutes = legacy;
            }
            runnerRoutes = Map.copyOf(runnerRoutes);
            if (!runnerRoutes.keySet().equals(Set.copyOf(runnerJobIds)))
                throw new IllegalArgumentException("Outline cleanup runner routes do not match the job identities");
            runnerRoutes.values().forEach(OutlineCodexNativeVideoProfile::validateRoute);
        }
    }

    /**
     * Registers cleanup in the transaction that publishes a completed job.
     * The caller must invoke this before that transaction commits.
     */
    public void enqueue(OutlineJob job) {
        if (!TransactionSynchronizationManager.isActualTransactionActive()) {
            throw new IllegalStateException("Outline cleanup must be registered in a transaction");
        }
        if (job == null || job.id() == null || job.id().isBlank()) {
            throw new IllegalArgumentException("Outline cleanup requires a job");
        }
        if (!List.of("completed", "cancelled").contains(job.status()))
            throw new IllegalArgumentException("Only completed or discarded outline jobs can enter daily cleanup");
        if (job.payload() != null && job.payload().path("cleanup").hasNonNull("completedAt")) return;
        if (exists(job.id())) return;

        Plan plan = plan(job);
        try {
            jdbc.update("INSERT INTO afv_outline_file_cleanup(job_id,plan_json,next_attempt_at) "
                            + "VALUES (?,?,DATE_ADD(?,INTERVAL 1 DAY))",
                    job.id(), mapper.writeValueAsString(plan), job.updatedAt());
        } catch (JsonProcessingException failure) {
            throw new IllegalStateException("Cannot serialize outline cleanup plan", failure);
        }
    }

    private boolean exists(String jobId) {
        Integer count = jdbc.queryForObject("SELECT COUNT(*) FROM afv_outline_file_cleanup WHERE job_id=?", Integer.class, jobId);
        return count != null && count > 0;
    }

    private Plan plan(OutlineJob job) {
        List<String> runnerIds = OutlineCodexClient.enabled(job)
                && OutlineCodexNativeVideoProfile.hasValidFrozenSnapshot(job.payload()) ? List.of(job.id()) : List.of();
        // Payload URLs are process inputs. Checkpoints additionally contain
        // evidence frames/audio/transcripts which are removed from the task
        // directory before the database retains only the finished outline.
        List<ProjectMediaCleanupService.Descriptor> payloadMedia = withoutRetainedFile(
                media.collectDescriptors(job.payload()), job.fileUrl());
        List<ProjectMediaCleanupService.Descriptor> checkpointMedia = withoutRetainedFile(
                checkpointMedia(job.id()), job.fileUrl());
        Map<String, String> routes = runnerIds.isEmpty() ? Map.of()
                : Map.of(job.id(), OutlineCodexNativeVideoProfile.route(job.payload()));
        return new Plan(job.id(), job.projectId(), runnerIds, payloadMedia, checkpointMedia, routes);
    }

    private List<ProjectMediaCleanupService.Descriptor> checkpointMedia(String jobId) {
        List<ProjectMediaCleanupService.Descriptor> descriptors = new ArrayList<>();
        try {
            for (JsonNode document : files.readJsonDocuments(jobId)) {
                descriptors.addAll(media.collectDescriptors(document));
            }
        } catch (IOException failure) {
            throw new IllegalStateException("Cannot read outline cleanup checkpoints: " + jobId, failure);
        }
        return deduplicate(descriptors);
    }

    private List<ProjectMediaCleanupService.Descriptor> withoutRetainedFile(
            List<ProjectMediaCleanupService.Descriptor> descriptors, String retainedUrl) {
        return deduplicate(descriptors.stream()
                .filter(descriptor -> !retainedWorkbook(descriptor) && !Objects.equals(retainedUrl, descriptor.url()))
                .toList());
    }

    private List<ProjectMediaCleanupService.Descriptor> deduplicate(
            List<ProjectMediaCleanupService.Descriptor> descriptors) {
        Map<String, ProjectMediaCleanupService.Descriptor> unique = new LinkedHashMap<>();
        for (ProjectMediaCleanupService.Descriptor descriptor : descriptors) {
            unique.putIfAbsent(descriptorKey(descriptor), descriptor);
        }
        return List.copyOf(unique.values());
    }

    private String descriptorKey(ProjectMediaCleanupService.Descriptor descriptor) {
        String storage = descriptor.localBasePath() == null
                ? "s3:" + descriptor.configId()
                : "local:" + descriptor.localBasePath();
        return storage + "\n" + descriptor.key();
    }

    /** Keep lightweight upload metadata for the details page, while removing file references. */
    private ObjectNode sanitizedPayload(JsonNode payload, Plan plan) {
        ObjectNode cleaned = payload != null && payload.isObject()
                ? (ObjectNode) payload.deepCopy() : mapper.createObjectNode();
        cleaned.remove("codexExecution");
        cleaned.remove(List.of("codexResumeFromRunId", "codexPreviousInputFingerprint"));
        JsonNode videos = cleaned.get("videos");
        if (videos != null && videos.isObject()) {
            videos.fields().forEachRemaining(entry -> {
                if (entry.getValue().isObject()) {
                    ObjectNode video = (ObjectNode) entry.getValue();
                    video.remove(List.of("path", "url", "sourceProbe"));
                }
            });
        }
        ObjectNode cleanup = cleaned.with("cleanup");
        if (!plan.runnerJobIds().isEmpty()) cleanup.put("runnerJobId", plan.runnerJobIds().getFirst());
        return cleaned;
    }

    /** Local video retention is completion based, never a file-mtime sweep. */
    @Scheduled(cron = "${app.outline.file-cleanup-cron:0 0 9 * * *}",
            zone = "${app.outline.file-cleanup-zone:Asia/Shanghai}")
    public void retryPending() {
        if (!enabled) return;
        backfillCompleted();
        List<String> jobs = jdbc.queryForList("SELECT c.job_id FROM afv_outline_file_cleanup c "
                + "LEFT JOIN afv_outline_job j ON j.id=c.job_id "
                + "WHERE c.next_attempt_at<=CURRENT_TIMESTAMP(3) "
                + "AND ((j.status IN ('completed','cancelled') AND j.updated_at<=DATE_SUB(CURRENT_TIMESTAMP(3),INTERVAL 1 DAY)) "
                + "OR (j.id IS NULL AND c.created_at<=DATE_SUB(CURRENT_TIMESTAMP(3),INTERVAL 1 DAY))) "
                + "ORDER BY c.next_attempt_at", String.class);
        jobs.forEach(this::process);
    }

    /** Also discovers discarded uploads; discard never creates a runner task or a retry path. */
    public void backfillCompleted() {
        if (!enabled) return;
        List<String> ids = jdbc.queryForList("SELECT j.id FROM afv_outline_job j "
                + "LEFT JOIN afv_outline_file_cleanup c ON c.job_id=j.id "
                + "WHERE j.status IN ('completed','cancelled') AND c.job_id IS NULL "
                + "AND JSON_EXTRACT(j.payload_json,'$.cleanup.completedAt') IS NULL "
                + "ORDER BY j.updated_at", String.class);
        for (String id : ids) {
            try {
                transactions.executeWithoutResult(ignored -> {
                    List<OutlineJob> jobs = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, id);
                    if (!jobs.isEmpty() && List.of("completed", "cancelled").contains(jobs.getFirst().status())) enqueue(jobs.getFirst());
                });
            } catch (RuntimeException failure) {
                log.warn("大纲历史完成任务清理登记失败 [job={}, type={}]", id, failure.getClass().getSimpleName());
            }
        }
    }

    void process(String jobId) {
        if (!enabled) return;
        try {
            transactions.executeWithoutResult(ignored -> {
                List<String> plans = jdbc.queryForList("SELECT plan_json FROM afv_outline_file_cleanup "
                        + "WHERE job_id=? AND next_attempt_at<=CURRENT_TIMESTAMP(3) FOR UPDATE SKIP LOCKED",
                        String.class, jobId);
                if (plans.isEmpty()) return;
                try {
                    Plan plan = mapper.readValue(plans.getFirst(), Plan.class);
                    if (!Objects.equals(plan.jobId(), jobId)) {
                        throw new IllegalStateException("Outline cleanup plan job mismatch: " + jobId);
                    }
                    List<OutlineJob> currentRows = jdbc.query(
                            "SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, jobId);
                    OutlineJob current = currentRows.isEmpty() ? null : currentRows.getFirst();
                    // A queued plan never overrides a later stop/retry or a recent completion.
                    if (current != null) {
                        if (!List.of("completed", "cancelled").contains(current.status())) return;
                        Integer oldEnough = jdbc.queryForObject("SELECT COUNT(*) FROM afv_outline_job "
                                + "WHERE id=? AND status IN ('completed','cancelled') "
                                + "AND updated_at<=DATE_SUB(CURRENT_TIMESTAMP(3),INTERVAL 1 DAY)",
                                Integer.class, jobId);
                        if (oldEnough == null || oldEnough != 1) return;
                    }
                    String retainedUrl = current == null ? null : current.fileUrl();
                    for (String runnerJob : plan.runnerJobIds()) codex.deleteJob(runnerJob, plan.runnerRoutes().get(runnerJob));
                    if (current != null) {
                        // Clear only expiring inputs after the runner confirms quiescence.
                        // Keep the completion timestamp stable for ordering and retention.
                        jdbc.update("UPDATE afv_outline_job SET payload_json=?,updated_at=updated_at "
                                        + "WHERE id=? AND status IN ('completed','cancelled')",
                                json(sanitizedPayload(current.payload(), plan)), jobId);
                    }
                    for (ProjectMediaCleanupService.Descriptor descriptor : plan.media()) {
                        deletePayloadMedia(descriptor, retainedUrl);
                    }
                    List<ProjectMediaCleanupService.Descriptor> checkpointMedia = new ArrayList<>(plan.checkpointMedia());
                    checkpointMedia.addAll(checkpointMedia(plan.jobId()));
                    for (ProjectMediaCleanupService.Descriptor descriptor : deduplicate(checkpointMedia)) {
                        deleteCheckpointMedia(descriptor, retainedUrl);
                    }
                    // The project may already have a new upload in progress. Only this plan's
                    // exact references are eligible; never sweep the whole project's media.
                    files.deleteJobArtifactsExceptWorkbooks(plan.jobId());
                    if (current != null) {
                        ObjectNode cleaned = sanitizedPayload(current.payload(), plan);
                        cleaned.with("cleanup").put("completedAt", Instant.now().toString())
                                .put("policy", "terminal-24h-daily-v1");
                        jdbc.update("UPDATE afv_outline_job SET payload_json=?,updated_at=updated_at "
                                        + "WHERE id=? AND status IN ('completed','cancelled')",
                                json(cleaned), jobId);
                    }
                    jdbc.update("DELETE FROM afv_outline_file_cleanup WHERE job_id=?", jobId);
                } catch (Exception failure) {
                    jdbc.update("UPDATE afv_outline_file_cleanup SET attempts=attempts+1, "
                                    + "next_attempt_at=DATE_ADD(CURRENT_TIMESTAMP(3),INTERVAL 1 DAY),last_error=? WHERE job_id=?",
                            failure.getClass().getSimpleName(), jobId);
                    log.warn("大纲任务文件清理待重试 [job={}, type={}]", jobId, failure.getClass().getSimpleName());
                }
            });
        } catch (RuntimeException failure) {
            log.error("大纲任务文件清理队列暂不可用 [job={}]", jobId, failure);
        }
    }

    private void deletePayloadMedia(ProjectMediaCleanupService.Descriptor descriptor, String retainedUrl) {
        if (retainedWorkbook(descriptor) || Objects.equals(retainedUrl, descriptor.url())) return;
        if (media.deleteIfUnreferenced(descriptor)) return;
        // Payload inputs can still be shared by another live row. They are safe
        // to retain; an invalid/unowned target remains a durable retry failure.
        if (media.isReferenced(descriptor)) return;
        throw new IllegalStateException("Payload media could not be deleted: " + descriptor.url());
    }

    private void deleteCheckpointMedia(ProjectMediaCleanupService.Descriptor descriptor, String retainedUrl) {
        if (retainedWorkbook(descriptor) || Objects.equals(retainedUrl, descriptor.url())) return;
        if (media.deleteIfUnreferenced(descriptor)) return;
        // Checkpoint evidence can be referenced by Agent history for a short
        // period after completion. Keep the queue row until that reference is gone.
        throw new IllegalStateException("Checkpoint media could not be deleted: " + descriptor.url());
    }

    private boolean retainedWorkbook(ProjectMediaCleanupService.Descriptor descriptor) {
        String key = descriptor.key().toLowerCase(Locale.ROOT);
        return key.endsWith(".xlsx") || key.endsWith(".xls") || key.endsWith(".csv") || key.endsWith(".tsv");
    }

    private OutlineJob job(ResultSet row, int index) throws SQLException {
        return new OutlineJob(row.getString("id"), row.getLong("project_id"), row.getLong("user_id"),
                row.getString("kind"), row.getString("status"), row.getString("progress"), row.getString("error"),
                row.getString("source_job_id"), row.getObject("model_id", Long.class),
                node(row.getString("payload_json")), node(row.getString("result_json")),
                node(row.getString("mapping_json")), row.getString("file_url"),
                row.getString("worker_token"), row.getTimestamp("updated_at").toLocalDateTime());
    }

    private JsonNode node(String value) {
        if (value == null) return null;
        try { return mapper.readTree(value); }
        catch (Exception failure) { throw new IllegalStateException("大纲任务持久数据无法解析", failure); }
    }

    private String json(JsonNode value) { return value == null ? null : value.toString(); }
}
