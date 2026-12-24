package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.project.ProjectService;
import org.springframework.beans.factory.annotation.Autowired;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.support.TransactionTemplate;

import java.io.IOException;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.nio.file.Files;
import java.time.Instant;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.concurrent.ConcurrentHashMap;
import java.util.List;
import java.util.Set;
import java.util.Map;
import java.util.Objects;
import java.util.UUID;
import java.util.function.Consumer;

/** 任务状态始终直读数据库；短事务锁项目行，模型调用和文件处理不持有数据库锁。 */
@Repository
@RequiredArgsConstructor
public class OutlineWorkflowStore {
    private static final int MAX_AUTOMATIC_RECOVERIES = 3;
    /**
     * A quality gate must never become a user-facing mapping task by default.
     * Give Codex a small, durable number of fresh revisions before marking the
     * job failed; a failed job remains retryable through the existing API.
     */
    // A quality-gate revision is deterministic and checkpointed. Allow a
    // few more bounded passes so a single difficult episode can be corrected
    // by the workflow itself without asking the user to resubmit the season.
    private static final int MAX_AUTOMATIC_REVIEW_RETRIES = 5;
    private final JdbcTemplate jdbc;
    private final TransactionTemplate transactions;
    private final ObjectMapper mapper;
    private final ProjectService projects;
    private final OutlineWorkflowFiles files;
    /** Optional only for legacy unit-test constructors; Spring always injects the queue. */
    @Autowired
    private OutlineFileCleanupQueue fileCleanup;
    /** Archives every upgrade before SQL commit. */
    @Autowired
    private OutlineCodexProofArchive proofArchive;
    @Autowired
    private OutlineCodexClient workbookRecoveryClient;
    @Value("${app.outline.agent-history.cleanup-enabled:true}")
    private boolean historyCleanupEnabled = true;
    @Autowired
    private OutlineWorkflowCapacity capacity;
    @Value(OutlineProjectVideoExtraction.MODE_SETTING)
    private String extractionEngine = "native";

    private boolean projectVideoMode() {
        return OutlineProjectVideoExtraction.isProjectMode(extractionEngine);
    }

    /** 自动调度只接续本环境的提取任务；替换任务有独立的引擎选择。 */
    private boolean acceptsExtraction(OutlineJob job) {
        if (!"original".equals(job.kind())) return true;
        return projectVideoMode() ? OutlineProjectVideoExtraction.currentVersion(job)
                : !OutlineProjectVideoExtraction.enabled(job);
    }

    @Value("${OUTLINE_CODEX_NATIVE_RUNTIME_FINGERPRINT:}")
    private String nativeRecoveryRuntimeFingerprint = "";
    @Value("${OUTLINE_CODEX_REPLACEMENT_NATIVE_RUNTIME_FINGERPRINT:}")
    private String replacementRecoveryRuntimeFingerprint = "";

    public OutlineJob get(String id) {
        return jdbc.query("SELECT * FROM afv_outline_job WHERE id=?", this::job, id).stream()
                .findFirst().orElseThrow(() -> new BusinessException(404, "大纲任务不存在"));
    }

    /** Read only dashboard fields without materialising the complete payload. */
    public OutlineJobSummary summary(String id) {
        String sql = "SELECT j.id,j.project_id,j.kind,j.status,j.progress,j.error,j.source_job_id,j.file_url,j.updated_at,"
                + "COALESCE(jt.project_model,jt.codex_model) AS codex_model,jt.codex_effort,jt.execution_engine,jt.workflow_profile,jt.source_model,"
                + "jt.pipeline_progress,jt.execution_manifest,jt.replacement_file,jt.first_started_at,jt.elapsed_before,"
                + "COALESCE(jt.created_at_root,jt.created_at_state) AS created_at "
                + "FROM afv_outline_job j JOIN JSON_TABLE(j.payload_json,'$' COLUMNS("
                + "codex_model VARCHAR(255) PATH '$.codexModel',"
                + "project_model VARCHAR(255) PATH '$.executionModel',"
                + "codex_effort VARCHAR(255) PATH '$.codexEffort',"
                + "execution_engine VARCHAR(255) PATH '$.executionEngine',"
                + "workflow_profile VARCHAR(255) PATH '$.codexNativeVideoProfile.id',"
                + "source_model VARCHAR(255) PATH '$.codexNativeVideoProfile.options.nativeSourceModel',"
                + "pipeline_progress JSON PATH '$.codexExecution.lastState.pipelineProgress',"
                + "execution_manifest JSON PATH '$.codexExecution.lastState.executionManifest',"
                + "replacement_file JSON PATH '$.replacementFile',"
                + "first_started_at VARCHAR(255) PATH '$.codexFirstStartedAt',"
                + "elapsed_before JSON PATH '$.codexRuntimeElapsedBeforeSeconds',"
                + "created_at_root JSON PATH '$.createdAt',"
                + "created_at_state JSON PATH '$.codexExecution.lastState.createdAt'"
                + ")) jt ON TRUE WHERE j.id=?";
        return jdbc.query(sql, (row, index) -> new OutlineJobSummary(
                row.getString("id"), row.getLong("project_id"), row.getString("kind"),
                row.getString("status"), row.getString("progress"), row.getString("error"),
                row.getString("source_job_id"), row.getString("file_url"),
                row.getTimestamp("updated_at").toLocalDateTime(), row.getString("codex_model"),
                row.getString("codex_effort"), row.getString("execution_engine"), row.getString("workflow_profile"),
                row.getString("source_model"), node(row.getString("pipeline_progress")),
                node(row.getString("execution_manifest")), node(row.getString("replacement_file")),
                row.getString("first_started_at"), elapsed(row.getString("elapsed_before")),
                node(row.getString("created_at"))), id)
                .stream().findFirst().orElseThrow(() -> new BusinessException(404, "大纲任务不存在"));
    }

    private Number elapsed(String value) {
        if (value == null || value.isBlank()) return null;
        JsonNode number = node(value);
        if (!number.isNumber() || !Double.isFinite(number.asDouble()) || number.asDouble() < 0)
            throw new IllegalStateException("工作流累计耗时数据无效");
        return number.numberValue();
    }

    public Map<String, Object> current(long projectId) {
        return jdbc.queryForList("SELECT * FROM afv_outline_workflow WHERE project_id=?", projectId)
                .stream().findFirst().orElse(Map.of());
    }

    public OutlineJob create(String id, long projectId, long userId, String kind, String sourceId,
            Long modelId, JsonNode payload, String status, JsonNode result, String fileUrl) {
        return transactions.execute(transaction -> {
            List<Long> owners = jdbc.queryForList("SELECT id FROM afv_project WHERE id=? AND deleted=0 FOR UPDATE", Long.class, projectId);
            if (owners.isEmpty()) throw new BusinessException(404, "项目不存在，不能创建大纲任务");
            jdbc.update("INSERT IGNORE INTO afv_outline_workflow(project_id) VALUES (?)", projectId);
            Map<String, Object> row = jdbc.queryForMap(
                    "SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE", projectId);
            if (row.get("active_job_id") != null) {
                throw new BusinessException(409, "项目已有待上传、排队或处理中的大纲任务");
            }
            if (sourceId != null && !Objects.equals(row.get("original_job_id"), sourceId)) {
                throw new BusinessException(409, "原稿版本已变化，请刷新后重新发起替换");
            }
            jdbc.update("INSERT INTO afv_outline_job(id,project_id,user_id,kind,status,progress,source_job_id,model_id,payload_json,result_json,file_url) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    id, projectId, userId, kind, status, status.equals("completed") ? "已完成" : "等待处理",
                    sourceId, modelId, json(payload), json(result), fileUrl);
            String column = kind.equals("original") ? "original_job_id" : "replacement_job_id";
            jdbc.update("UPDATE afv_outline_workflow SET " + column + "=?,active_job_id=?,updated_at=NOW(3) WHERE project_id=?",
                    id, status.equals("completed") ? null : id, projectId);
            if (kind.equals("original")) jdbc.update("UPDATE afv_outline_workflow SET replacement_job_id=NULL WHERE project_id=?", projectId);
            OutlineJob created = get(id);
            // Imports already arrive completed and do not pass through the worker.
            // Register their input files in the same transaction as the job row.
            if (status.equals("completed") && fileCleanup != null) fileCleanup.enqueue(created);
            return created;
        });
    }

    public OutlineJob draftUpdate(String id, Consumer<OutlineJob> operation) {
        return transactions.execute(transaction -> {
            OutlineJob job = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, id)
                    .stream().findFirst().orElseThrow(() -> new BusinessException(404, "任务不存在"));
            if (!job.status().equals("draft")) throw new BusinessException(409, "已开始的任务不能更换源视频");
            operation.accept(job);
            // 最后一集的持久引用与入队在同一事务提交，不依赖浏览器收到响应后再次 start。
            return enqueueCompleteDraft(get(id));
        });
    }

    public void savePayload(String id, JsonNode payload) {
        jdbc.update("UPDATE afv_outline_job SET payload_json=?,updated_at=NOW(3) WHERE id=?", json(payload), id);
    }

    public OutlineJob enqueue(String id, List<String> allowed, JsonNode mapping) {
        return transactions.execute(transaction -> {
            OutlineJob job = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, id).getFirst();
            return enqueueLocked(job, allowed, mapping, null);
        });
    }

    /** Recheck an authenticated retry under the same job and workflow locks as a normal retry. */
    OutlineJob retryWithProof(OutlineJob observed, JsonNode proof, JsonNode previousProof, Instant now, long actor) {
        return transactions.execute(transaction -> {
            OutlineJob job = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, observed.id())
                    .stream().findFirst().orElseThrow(() -> new BusinessException(404, "任务不存在"));
            if (!projects.canAccessProject(job.projectId(), actor)) throw new BusinessException(403, "无权重试此项目任务");
            if (List.of("queued", "running", "completed").contains(job.status())) return job;
            if (!job.equals(observed)) throw new BusinessException(409, "原任务在核验期间发生变化，本次没有重试");
            ObjectNode accounted = OutlineCodexRetryAccounting.payload(job, proof, previousProof, now);
            return enqueueLocked(job, List.of("failed", "needs_review", "stopped"), null, accounted);
        });
    }

    private OutlineJob enqueueLocked(OutlineJob job, List<String> allowed, JsonNode mapping, ObjectNode accounted) {
        String id = job.id();
        if (mapping == null && List.of("queued", "running", "completed").contains(job.status())) return job;
        if (!allowed.contains(job.status())) throw new BusinessException(409, "任务当前状态不能开始或重试");
        if (!acceptsExtraction(job)) throw new BusinessException(409, "当前提取模式不能接续该版本的原稿任务");
        Map<String, Object> row = jdbc.queryForMap("SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE", job.projectId());
        Object active = row.get("active_job_id");
        if (active != null && !id.equals(active)) throw new BusinessException(409, "项目正在处理其他任务");
        if (job.sourceJobId() != null && !job.sourceJobId().equals(row.get("original_job_id")))
            throw new BusinessException(409, "原稿版本已变化，旧任务不能写入当前替换稿");
        String current = job.kind().equals("original") ? "original_job_id" : "replacement_job_id";
        if (!id.equals(row.get(current))) throw new BusinessException(409, "请重试当前版本的任务");
        if (job.status().equals("draft") && (!hasCompleteUpload(job) || !projects.canAccessProject(job.projectId(), job.userId())))
            throw new BusinessException(409, "全集视频尚未完整保存或提交用户已无权访问项目");
        ObjectNode payload = accounted == null ? job.payload().deepCopy() : accounted;
        if (OutlineCodexClient.enabled(job)) proofArchive.verifyPointers(job.id(), payload);
        payload.remove("automaticRecoveries");
        // A foreground retry is an explicit new recovery window. The
        // scheduler's bounded failed-run attempts must not consume it,
        // while the durable lineage and completed checkpoints remain.
        payload.remove("automaticFailureRecovery");
        // A user initiated retry starts a fresh bounded review window.
        // Keep the immutable checkpoints and approved episodes, but do
        // not let failures from an older runner revision immediately
        // exhaust the new attempt budget.
        payload.remove("automaticReviewRetries");
        payload.remove("automaticReviewRetriesTotal");
        payload.remove("automaticReviewProgress");
        if (OutlineCodexClient.enabled(job)) {
            OutlineWorkbookDelivery.restoreMysqlNormalizedState(payload, workbookRecoveryClient, jdbc, mapper);
            prepareCodexRetry(payload);
        }
        if (OutlineProjectVideoExtraction.enabled(job) && job.result() != null
                && job.result().path("rejectedReviewRevision").asInt(-1) == payload.path("lengthRevision").asInt(0))
            payload.put("lengthRevision", payload.path("lengthRevision").asInt(0) + 1);
        else if (OutlineProjectReplacement.enabled(job)) OutlineProjectReplacement.prepareRetry(job, payload);
        else if (job.status().equals("needs_review") && job.result() != null)
            payload.put("lengthRevision", payload.path("lengthRevision").asInt(0) + 1);
        int changed = jdbc.update("UPDATE afv_outline_job SET status='queued',progress='等待后台处理',error=NULL,mapping_json=?,payload_json=?,worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=?",
                json(mapping == null ? job.mapping() : mapping), json(payload), id);
        if (accounted != null) requireChanged(changed);
        jdbc.update("UPDATE afv_outline_workflow SET active_job_id=? WHERE project_id=?", id, job.projectId());
        return get(id);
    }

    /** Atomic same-job upgrade after an authenticated, read-only terminal proof. */
    public OutlineJob upgradeRuntime(OutlineJob observed, JsonNode proof, String target, Instant now, long actor) {
        return upgradeRuntime(observed, proof, null, target, now, actor);
    }

    OutlineJob upgradeRuntime(OutlineJob observed, JsonNode proof, JsonNode previousProof, String target, Instant now, long actor) {
        return transactions.execute(transaction -> {
            OutlineJob job = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, observed.id())
                    .stream().findFirst().orElseThrow(() -> new BusinessException(404, "任务不存在"));
            if (!job.equals(observed))
                throw new BusinessException(409, "原任务在核验期间发生变化，本次没有升级");
            OutlineCodexRuntimeUpgrade.proof(job, proof);
            if (!projects.canAccessProject(job.projectId(), actor))
                throw new BusinessException(403, "无权升级此项目任务");
            Map<String, Object> row = jdbc.queryForMap(
                    "SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE", job.projectId());
            if (!job.id().equals(row.get("original_job_id")))
                throw new BusinessException(409, "只能升级当前版本的原文任务");
            if (row.get("active_job_id") != null && !job.id().equals(row.get("active_job_id")))
                throw new BusinessException(409, "项目正在处理其他任务");
            ObjectNode payload = OutlineCodexRuntimeUpgrade.payload(job, proof, previousProof, target, now);
            proofArchive.compactPayload(job.id(), payload);
            // Old partial drafts, approvals and failures survive in the upgrade history, never as new passes.
            requireChanged(jdbc.update("UPDATE afv_outline_job SET status='queued',progress='代码升级续跑，旧记录已保留',"
                            + "error=NULL,result_json=NULL,mapping_json=NULL,file_url=NULL,payload_json=?,"
                            + "worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=? AND status=?",
                    json(payload), job.id(), job.status()));
            jdbc.update("UPDATE afv_outline_workflow SET active_job_id=? WHERE project_id=?", job.id(), job.projectId());
            return get(job.id());
        });
    }

    /**
     * Requeue Codex quality-gate results without requiring the user to click a
     * review/continue action. This runs in the scheduler transaction and only
     * touches the current project version. Mapping-only failures clear the
     * ambiguous mapping so the next Codex revision performs a fresh analysis.
     */
    public int requeueAutomaticReviews() {
        return transactions.execute(transaction -> {
            List<OutlineJob> candidates = jdbc.query(
                    "SELECT j.* FROM afv_outline_job j WHERE j.status='needs_review' "
                            + "AND JSON_UNQUOTE(JSON_EXTRACT(j.payload_json,'$.executionEngine'))='codex-v1' "
                            + "AND JSON_UNQUOTE(JSON_EXTRACT(j.payload_json,'$.codexNativeVideoProfile.id')) IN ('original-gpt-media-desktop-v1','original-gemini-flash-desktop-v1','original-gemini-flash-writer-v1','original-gemini-4-writer-v1','original-native-mp4-gemini-gpt-evidence-flow-v1','replacement-native-canonical-hybrid-v1','replacement-gemini-3.8-writer-v1','replacement-gemini-4-writer-v1') "
                            + "AND EXISTS (SELECT 1 FROM afv_outline_workflow w WHERE w.project_id=j.project_id "
                            + "AND (w.active_job_id IS NULL OR w.active_job_id=j.id) "
                            + "AND ((j.kind='original' AND w.original_job_id=j.id) OR (j.kind='replacement' AND w.replacement_job_id=j.id)) "
                            + "AND (j.source_job_id IS NULL OR j.source_job_id=w.original_job_id)) "
                            + "ORDER BY j.updated_at,j.id LIMIT 8 FOR UPDATE SKIP LOCKED",
                    this::job);
            int changed = 0;
            for (OutlineJob job : candidates) {
                if (!acceptsExtraction(job) || !OutlineCodexClient.enabled(job)
                        || !OutlineCodexNativeVideoProfile.isRunnableNative(job.payload())) continue;
                Map<String, Object> workflow = jdbc.queryForMap(
                        "SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE", job.projectId());
                String currentColumn = job.kind().equals("original") ? "original_job_id" : "replacement_job_id";
                Object current = workflow.get(currentColumn);
                Object active = workflow.get("active_job_id");
                // The candidate query is only a first filter. A foreground
                // upload/retry can acquire the project before this row lock.
                if (active != null && !job.id().equals(active)) continue;
                if (!job.id().equals(current) || (job.sourceJobId() != null
                        && !job.sourceJobId().equals(workflow.get("original_job_id")))) continue;
                ObjectNode payload = job.payload().deepCopy();
                int attempts = OutlineCodexReviewRecovery.stalledAttempts(job, payload);
                if (attempts >= MAX_AUTOMATIC_REVIEW_RETRIES) {
                    String message = "自动修订已重试" + MAX_AUTOMATIC_REVIEW_RETRIES
                            + "次仍未通过，任务已停止；无需人工核对，请重新提交输入";
                    jdbc.update("UPDATE afv_outline_job SET status='failed',progress=?,error=?,payload_json=?,worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=? AND status='needs_review'",
                            "自动修订未通过，可重新提交", message, json(payload), job.id());
                    jdbc.update("UPDATE afv_outline_workflow SET active_job_id=NULL WHERE project_id=? AND active_job_id=?",
                            job.projectId(), job.id());
                    changed++;
                    continue;
                }
                OutlineCodexReviewRecovery.recordRetry(payload, attempts);
                prepareCodexRetry(payload);
                boolean clearMapping = job.kind().equals("replacement") && job.result() == null
                        && job.mapping() != null && OutlineWorkflowApplication.requiresReview(job.mapping());
                jdbc.update("UPDATE afv_outline_job SET status='queued',progress=?,error=NULL,mapping_json=?,payload_json=?,worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=? AND status='needs_review'",
                        "自动修订第" + (attempts + 1) + "/" + MAX_AUTOMATIC_REVIEW_RETRIES + "，后台重新处理",
                        clearMapping ? null : json(job.mapping()), json(payload), job.id());
                jdbc.update("UPDATE afv_outline_workflow SET active_job_id=? WHERE project_id=?", job.id(), job.projectId());
                changed++;
            }
            return changed;
        });
    }

    /**
     * Resume a failed native run when the failure is explicitly transient.
     *
     * <p>The worker has already quiesced the remote runner before publishing a
     * failed job. This method therefore reuses the immutable request and its
     * checkpoints through the same lineage path as the foreground retry. It
     * never retries a safety decision, input/authentication error or a stopped
     * task, and its attempt/cooldown state lives in the job payload so a
     * backend restart cannot reset the bound.</p>
     */
    public int requeueAutomaticFailures() {
        scheduleAutomaticFailureProbe();
        return transactions.execute(transaction -> {
            List<OutlineJob> candidates = jdbc.query(
                    "SELECT j.* FROM afv_outline_job j WHERE j.status='failed' "
                            + "AND JSON_UNQUOTE(JSON_EXTRACT(j.payload_json,'$.executionEngine'))='codex-v1' "
                            + "AND JSON_UNQUOTE(JSON_EXTRACT(j.payload_json,'$.codexExecution.request.expectedRuntimeFingerprint')) IN (?,?) "
                            + "AND COALESCE(JSON_EXTRACT(j.payload_json,'$.automaticFailureRecovery.attempts'),0)<3 "
                            + "AND EXISTS (SELECT 1 FROM afv_outline_workflow w WHERE w.project_id=j.project_id "
                            + "AND (w.active_job_id IS NULL OR w.active_job_id=j.id) "
                            + "AND ((j.kind='original' AND w.original_job_id=j.id) OR (j.kind='replacement' AND w.replacement_job_id=j.id)) "
                            + "AND (j.source_job_id IS NULL OR j.source_job_id=w.original_job_id)) "
                            + "ORDER BY j.updated_at,j.id LIMIT 8 FOR UPDATE SKIP LOCKED",
                    this::job, nativeRecoveryRuntimeFingerprint, replacementRecoveryRuntimeFingerprint);
            int changed = 0;
            Instant now = Instant.now();
            for (OutlineJob job : candidates) {
                if (!sameAutomaticRecoveryRuntime(job) || !OutlineAutomaticFailureRecovery.eligible(job)) continue;
                ObjectNode payload = job.payload().deepCopy();
                int attempts = OutlineAutomaticFailureRecovery.attempts(payload);
                if (attempts >= OutlineAutomaticFailureRecovery.MAX_RETRIES
                        || !OutlineAutomaticFailureRecovery.ready(payload, now)) continue;
                Map<String, Object> workflow = jdbc.queryForMap(
                        "SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE", job.projectId());
                String currentColumn = job.kind().equals("original") ? "original_job_id" : "replacement_job_id";
                Object current = workflow.get(currentColumn);
                Object active = workflow.get("active_job_id");
                if (!job.id().equals(current) || (active != null && !job.id().equals(active))
                        || (job.sourceJobId() != null && !job.sourceJobId().equals(workflow.get("original_job_id")))) continue;
                // The old runner has already been quiesced by Worker.run. Keep
                // this check explicit so a future caller cannot bypass it.
                if (!job.payload().path("codexExecution").path("lastState").path("quiescent").asBoolean(false)) continue;
                OutlineAutomaticFailureRecovery.record(payload, job, attempts + 1, now);
                prepareCodexRetry(payload);
                int updated = jdbc.update("UPDATE afv_outline_job SET status='queued',progress=?,error=NULL,payload_json=?,worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=? AND status='failed'",
                        "后台自动恢复第" + (attempts + 1) + "/" + OutlineAutomaticFailureRecovery.MAX_RETRIES + "次，已保存内容将继续处理",
                        json(payload), job.id());
                if (updated == 1) {
                    jdbc.update("UPDATE afv_outline_workflow SET active_job_id=? WHERE project_id=?", job.id(), job.projectId());
                    changed++;
                }
            }
            return changed;
        });
    }

    /** Existing deployment fingerprints are a safety gate: automatic recovery never upgrades a frozen run. */
    private boolean sameAutomaticRecoveryRuntime(OutlineJob job) {
        if (!acceptsExtraction(job)) return false;
        String configured = "replacement".equals(job.kind()) ? replacementRecoveryRuntimeFingerprint : nativeRecoveryRuntimeFingerprint;
        return configured.matches("[a-f0-9]{64}")
                && configured.equals(job.payload().path("codexExecution").path("request").path("expectedRuntimeFingerprint").asText());
    }

    private final Map<String, Instant> automaticFailureProbeTimes = new ConcurrentHashMap<>();
    private boolean automaticFailureProbeRunning;
    private Instant nextAutomaticFailureProbeAt = Instant.EPOCH;

    /** A stalled runner cannot block admission of other dramas. One read-only probe per minute, at most one in flight. */
    private synchronized void scheduleAutomaticFailureProbe() {
        Instant now = Instant.now();
        if (automaticFailureProbeRunning || now.isBefore(nextAutomaticFailureProbeAt)) return;
        automaticFailureProbeRunning = true;
        nextAutomaticFailureProbeAt = now.plusSeconds(60);
        Thread.ofVirtual().name("outline-terminal-probe").start(() -> {
            try { refreshAutomaticFailureStates(); }
            catch (RuntimeException unavailable) {
                System.getLogger(OutlineWorkflowStore.class.getName()).log(System.Logger.Level.WARNING,
                        "Outline recovery terminal probe deferred");
            } finally {
                synchronized (this) { automaticFailureProbeRunning = false; }
            }
        });
    }

    /** Repair old failed rows with stale running snapshots. Read-only runner I/O stays outside SQL transactions. */
    private void refreshAutomaticFailureStates() {
        List<OutlineJob> candidates = jdbc.query("SELECT j.* FROM afv_outline_job j WHERE j.status='failed' "
                + "AND JSON_UNQUOTE(JSON_EXTRACT(j.payload_json,'$.executionEngine'))='codex-v1' "
                            + "AND JSON_UNQUOTE(JSON_EXTRACT(j.payload_json,'$.codexExecution.request.expectedRuntimeFingerprint')) IN (?,?) "
                            + "AND COALESCE(JSON_EXTRACT(j.payload_json,'$.automaticFailureRecovery.attempts'),0)<3 "
                + "AND EXISTS (SELECT 1 FROM afv_outline_workflow w WHERE w.project_id=j.project_id "
                + "AND (w.active_job_id IS NULL OR w.active_job_id=j.id) "
                + "AND ((j.kind='original' AND w.original_job_id=j.id) OR (j.kind='replacement' AND w.replacement_job_id=j.id))) "
                + "ORDER BY j.updated_at,j.id LIMIT 8", this::job, nativeRecoveryRuntimeFingerprint, replacementRecoveryRuntimeFingerprint);
        candidates = candidates.stream().sorted(Comparator.comparing(job ->
                automaticFailureProbeTimes.getOrDefault(job.id(), Instant.EPOCH))).toList();
        for (OutlineJob job : candidates) {
            if (!sameAutomaticRecoveryRuntime(job) || !OutlineAutomaticFailureRecovery.retryable(job.error())
                    || !OutlineCodexNativeVideoProfile.isRunnableNative(job.payload())
                    || OutlineAutomaticFailureRecovery.eligible(job)
                    || !OutlineAutomaticFailureRecovery.ready(job.payload(), Instant.now())
                    || OutlineAutomaticFailureRecovery.attempts(job.payload()) >= OutlineAutomaticFailureRecovery.MAX_RETRIES) continue;
            JsonNode execution = job.payload().path("codexExecution");
            automaticFailureProbeTimes.put(job.id(), Instant.now());
            try {
                OutlineCodexNativeVideoProfile.verifyPersistedRequest(job.payload(), job.kind(), execution.path("request"));
                JsonNode terminal = workbookRecoveryClient.findControl(execution.path("request"));
                if (!OutlineAutomaticFailureRecovery.terminalMatches(execution.path("request"), terminal)) return;
                transactions.executeWithoutResult(transaction -> {
                    OutlineJob current = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, job.id()).getFirst();
                    // A user stop/retry or snapshot update wins over a delayed read-only probe.
                    if (!"failed".equals(current.status()) || !current.payload().equals(job.payload())
                            || !Objects.equals(current.error(), job.error())) return;
                    ObjectNode payload = current.payload().deepCopy();
                    payload.set("codexExecution", OutlineAutomaticFailureRecovery.observedExecution(execution, terminal));
                    jdbc.update("UPDATE afv_outline_job SET payload_json=?,updated_at=NOW(3) WHERE id=? AND status='failed'", json(payload), job.id());
                });
            } catch (RuntimeException unavailable) {
                System.getLogger(OutlineWorkflowStore.class.getName()).log(System.Logger.Level.WARNING,
                        "Outline recovery terminal probe pending [job={0}]", job.id());
            }
            return;
        }
    }

    private void prepareCodexRetry(ObjectNode payload) {
        if (OutlineWorkbookDelivery.prepareExplicitRetry(payload)) return;
        if (!"codex-v1".equals(payload.path("executionEngine").asText())) return;
        if (!payload.path("codexExecution").path("request").isObject()) return;
        JsonNode execution = payload.path("codexExecution");
        String previous = execution.path("runId").asText();
        if (previous.isBlank()) previous = OutlineCodexHashes.runId(execution.path("request"));
        payload.put("codexResumeFromRunId", previous)
                .put("codexPreviousInputFingerprint", execution.path("request").path("inputFingerprint").asText())
                .put("codexRevision", payload.path("codexRevision").asInt(0) + 1);
        payload.remove("codexExecution");
    }

    /** 行锁保证 stop 与 claim / finish / retry 只有一种顺序。已停止任务保留原数据。 */
    public OutlineJob stop(String id) {
        return transactions.execute(transaction -> {
            OutlineJob job = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, id).getFirst();
            if (List.of("stopping", "stopped", "completed").contains(job.status())) return job;
            if (!List.of("queued", "running", "needs_review", "failed").contains(job.status()))
                throw new BusinessException(409, "只有排队或处理中的任务可以停止");
            // needs_review was published only after execution was quiescent.
            // Persist stopped under the same job lock used by auto-requeue;
            // otherwise a user's stop could be silently reopened next tick.
            boolean queued = job.status().equals("failed")
                    && OutlineAutomaticFailureRecovery.terminalMatches(job.payload().path("codexExecution").path("request"),
                            job.payload().path("codexExecution").path("lastState")) || job.status().equals("needs_review") || job.status().equals("queued")
                    && !(OutlineCodexClient.enabled(job) && job.payload().path("codexExecution").path("request").isObject());
            jdbc.update("UPDATE afv_outline_job SET status=?,progress=?,error=NULL,updated_at=NOW(3) WHERE id=?",
                    queued ? "stopped" : "stopping", queued ? "已停止，已完成内容保留，可继续" : "正在停止当前处理，已完成内容会保留", id);
            if (queued) jdbc.update("UPDATE afv_outline_workflow SET active_job_id=NULL WHERE project_id=? AND active_job_id=?", job.projectId(), id);
            return get(id);
        });
    }

    public List<OutlineJob> stopping() {
        return jdbc.query("SELECT * FROM afv_outline_job WHERE status='stopping' ORDER BY updated_at", this::job);
    }

    /** 只选该任务持久会话的根运行，避免终止同项目中的其他 AI 操作。 */
    public List<String> activeRunIds(OutlineJob job) {
        return jdbc.queryForList("SELECT DISTINCT r.run_id FROM afv_agent_run r JOIN afv_outline_step s ON s.conversation_id=r.conversation_id "
                + "WHERE s.job_id=? AND r.user_id=? AND r.parent_run_id IS NULL AND r.status NOT IN ('COMPLETED','FAILED','CANCELLED')",
                String.class, job.id(), job.userId());
    }

    public void requireRunning(OutlineJob job) {
        OutlineJob current = get(job.id());
        if (!Objects.equals(current.workerToken(), job.workerToken()) || !current.status().equals("running"))
            throw new BusinessException(409, "后台任务已停止或执行权已变更");
    }

    /** 本实例已确认全部工作退出，或旧实例租约过期，才允许最终停止。 */
    public void finishStop(OutlineJob job, boolean locallyQuiescent) {
        transactions.executeWithoutResult(transaction -> {
            int changed = jdbc.update("UPDATE afv_outline_job SET status='stopped',progress='已停止，已完成内容保留，可继续',worker_token=NULL,lease_until=NULL,updated_at=NOW(3) "
                    + "WHERE id=? AND status='stopping' AND worker_token <=> ? AND (? OR lease_until IS NULL OR lease_until<NOW(3))",
                    job.id(), job.workerToken(), locallyQuiescent);
            if (changed == 1) jdbc.update("UPDATE afv_outline_workflow SET active_job_id=NULL WHERE project_id=? AND active_job_id=?", job.projectId(), job.id());
        });
    }

    /** 单实例领取锁；仍在运行或停止中的旧租约占用本类槽位，不能因服务重启超开。 */
    public OutlineJob claim(String kind) {
        return claim(kind, Set.of());
    }

    public synchronized OutlineJob claim(String kind, Set<String> localJobIds) {
        int slots = capacity.forKind(kind);
        return transactions.execute(transaction -> {
            // 此处有意限定为单 backend 实例；多实例需要独立的数据库调度槽锁。
            String localSlots = String.join(",", Collections.nCopies(localJobIds.size(), "?"));
            List<Object> arguments = new ArrayList<>();
            arguments.add(kind);
            arguments.addAll(localJobIds);
            // A locally draining worker still consumes a slot even if lease recovery
            // requeued its database row; count the union, never count it twice.
            String localBusy = localJobIds.isEmpty() ? "" : " OR id IN (" + localSlots + ")";
            Integer busy = jdbc.queryForObject("SELECT COUNT(*) FROM afv_outline_job WHERE kind=? AND (status IN ('running','stopping')" + localBusy + ")", Integer.class, arguments.toArray());
            if (busy == null || busy >= slots) return null;
            String excluded = localJobIds.isEmpty() ? "" : " AND id NOT IN (" + localSlots + ")";
            String eligible = "original".equals(kind) && projectVideoMode()
                    ? "JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.executionEngine'))='" + OutlineProjectVideoExtraction.ENGINE
                        + "' AND JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.projectVideoVersion')) IN ('"
                        + OutlineProjectVideoExtraction.VERSION + "','" + OutlineProjectVideoExtraction.FRAME_VERSION + "')"
                    : "(JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.executionEngine'))='codex-v1' AND "
                        + "JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.codexNativeVideoProfile.id')) IN ('original-gpt-media-desktop-v1','original-gemini-flash-desktop-v1','original-gemini-flash-writer-v1','original-gemini-4-writer-v1','original-native-mp4-gemini-gpt-evidence-flow-v1','replacement-native-canonical-hybrid-v1','replacement-gemini-3.8-writer-v1','replacement-gemini-4-writer-v1')) "
                        + "OR (kind='replacement' AND JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.executionEngine')) IN ('"
                        + OutlineAutomaticReplacement.ENGINE + "','" + OutlineProjectReplacement.MANUAL_ENGINE + "'))";
            List<OutlineJob> queued = jdbc.query("SELECT * FROM afv_outline_job WHERE kind=? AND status='queued' AND ("
                    + eligible + ")" + excluded
                    + " ORDER BY created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED", this::job, arguments.toArray());
            if (queued.isEmpty()) return null;
            String token = UUID.randomUUID().toString().replace("-", "");
            OutlineJob job = queued.getFirst();
            int changed = jdbc.update("UPDATE afv_outline_job SET status='running',worker_token=?,lease_until=DATE_ADD(NOW(3),INTERVAL 120 SECOND),progress='后台任务已开始' WHERE id=? AND status='queued'", token, job.id());
            return changed == 1 ? get(job.id()) : null;
        });
    }

    public boolean heartbeat(OutlineJob job) {
        return jdbc.update("UPDATE afv_outline_job SET lease_until=DATE_ADD(NOW(3),INTERVAL 120 SECOND) WHERE id=? AND status='running' AND worker_token=?", job.id(), job.workerToken()) == 1;
    }

    public void recoverExpired() {
        transactions.executeWithoutResult(transaction -> {
            // 锁住过期任务后再核对项目版本；停止和心跳若先获得锁，会让任务退出候选集。
            List<OutlineJob> expired = jdbc.query("SELECT * FROM afv_outline_job WHERE status='running' AND lease_until<NOW(3) FOR UPDATE SKIP LOCKED", this::job);
            for (OutlineJob job : expired) {
                if (!acceptsExtraction(job)) continue;
                Map<String, Object> workflow = jdbc.queryForMap("SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE", job.projectId());
                String current = job.kind().equals("original") ? "original_job_id" : "replacement_job_id";
                int attempts = job.payload().path("automaticRecoveries").asInt(0);
                boolean ownsCurrent = job.id().equals(workflow.get("active_job_id")) && job.id().equals(workflow.get(current))
                        && (job.sourceJobId() == null || job.sourceJobId().equals(workflow.get("original_job_id")));
                boolean projectReplacement = OutlineProjectReplacement.enabled(job);
                boolean projectVideo = OutlineProjectVideoExtraction.enabled(job);
                if (ownsCurrent && attempts >= 0 && attempts < MAX_AUTOMATIC_RECOVERIES
                        && (projectReplacement || projectVideo || OutlineCodexClient.enabled(job)
                        && OutlineCodexNativeVideoProfile.isRunnableNative(job.payload()))) {
                    ObjectNode payload = job.payload().deepCopy();
                    payload.put("automaticRecoveries", attempts + 1);
                    jdbc.update("UPDATE afv_outline_job SET status='queued',progress=?,error=NULL,payload_json=?,worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=? AND status='running' AND worker_token <=> ?",
                            "后台中断，正在自动接续（第" + (attempts + 1) + "/" + MAX_AUTOMATIC_RECOVERIES + "次）", json(payload), job.id(), job.workerToken());
                } else if (OutlineCodexClient.enabled(job)
                        && OutlineCodexNativeVideoProfile.hasValidFrozenSnapshot(job.payload())) {
                    // 远端进程可能仍活跃，必须由停止协调器确认退出后才释放项目。
                    jdbc.update("UPDATE afv_outline_job SET status='stopping',error=?,progress='正在结束中断的执行器',updated_at=NOW(3) WHERE id=? AND status='running' AND worker_token <=> ?",
                            ownsCurrent ? "后台连续中断，已达到自动接续上限，检查点已保留" : "项目版本已变化，正在结束旧执行器", job.id(), job.workerToken());
                } else {
                    jdbc.update("UPDATE afv_outline_job SET status='failed',error=?,progress='等待重试',worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=? AND status='running' AND worker_token <=> ?",
                            !projectReplacement && !projectVideo && !OutlineCodexNativeVideoProfile.isRunnableNative(job.payload())
                                    ? "历史旧执行器已停用，任务仅可查看，原文件和结果已保留"
                                    : ownsCurrent ? "后台连续中断，已达到自动接续上限，已完成阶段已保存"
                                    : "项目版本已变化，中断任务未自动接续，已完成阶段已保存", job.id(), job.workerToken());
                }
            }
        });
        releaseTerminalWorkflows();
        recoverCompleteDrafts();
    }

    /**
     * Select cleanup candidates without locking the status index. The expired
     * recovery transaction has already committed; each candidate then locks
     * exactly one job primary key before conditionally releasing its workflow.
     * This matches foreground job -> workflow lock order and avoids retaining
     * a status-index gap while waiting for another project's workflow row.
     */
    void releaseTerminalWorkflows() {
        List<OutlineJob> candidates = jdbc.query(
                "SELECT j.* FROM afv_outline_job j JOIN afv_outline_workflow w ON j.id=w.active_job_id "
                        + "WHERE j.status IN ('failed','completed','needs_review') ORDER BY j.id", this::job);
        for (OutlineJob candidate : candidates) {
            transactions.executeWithoutResult(transaction -> {
                List<OutlineJob> locked = jdbc.query(
                        "SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, candidate.id());
                if (locked.isEmpty()) return;
                OutlineJob current = locked.getFirst();
                if (!List.of("failed", "completed", "needs_review").contains(current.status())) return;
                // A retry can change the status between discovery and locking;
                // a new project version can change the pointer before this CAS.
                jdbc.update("UPDATE afv_outline_workflow SET active_job_id=NULL WHERE project_id=? AND active_job_id=?",
                        current.projectId(), current.id());
            });
        }
    }

    /** 调度器同时接续旧版已保存最后一集但尚未来得及 start 的任务；停止与放弃不在候选集。 */
    void recoverCompleteDrafts() {
        transactions.executeWithoutResult(transaction -> {
            List<OutlineJob> drafts = jdbc.query("SELECT * FROM afv_outline_job WHERE kind='original' AND status='draft' ORDER BY created_at FOR UPDATE SKIP LOCKED", this::job);
            for (OutlineJob job : drafts) enqueueCompleteDraft(job);
        });
    }

    /** 调用者已锁任务行；再次锁项目版本，与显式 start / discard 串行，保持幂等。 */
    private OutlineJob enqueueCompleteDraft(OutlineJob job) {
        if (!job.status().equals("draft") || !acceptsExtraction(job) || !hasCompleteUpload(job)
                || !(OutlineProjectVideoExtraction.enabled(job)
                    || OutlineCodexClient.enabled(job) && OutlineCodexNativeVideoProfile.isRunnableNative(job.payload()))) return job;
        Map<String, Object> workflow = jdbc.queryForMap("SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE", job.projectId());
        if (!job.id().equals(workflow.get("original_job_id")) || !job.id().equals(workflow.get("active_job_id"))
                || !projects.canAccessProject(job.projectId(), job.userId())) return job;
        jdbc.update("UPDATE afv_outline_job SET status='queued',progress='全集视频已上传，等待后台处理',error=NULL,worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=? AND kind='original' AND status='draft'",
                job.id());
        return get(job.id());
    }

    /** 清单必须是创建提取任务时确认的完整 1..N 集，不能把空表、重复集或占位引用当成上传成功。 */
    private boolean hasCompleteUpload(OutlineJob job) {
        if (!job.kind().equals("original") || job.sourceJobId() != null || job.modelId() == null || job.modelId() <= 0
                || job.payload() == null || !job.payload().isObject()) return false;
        JsonNode expected = job.payload().path("expectedEpisodes"), videos = job.payload().path("videos");
        if (!expected.isArray() || expected.isEmpty() || expected.size() > 200 || !videos.isObject()
                || videos.size() != expected.size()) return false;
        for (int index = 0; index < expected.size(); index++) {
            JsonNode episode = expected.get(index);
            if (!episode.isIntegralNumber() || !episode.canConvertToInt() || episode.asInt() != index + 1) return false;
            JsonNode video = videos.path(Integer.toString(episode.asInt()));
            JsonNode reference = video.path("path");
            if (!video.isObject() || !reference.isTextual() || !reference.asText().startsWith(job.id() + "/")) return false;
            try {
                if (OutlineProjectVideoExtraction.enabled(job)) {
                    OutlineProjectVideoExtraction.checkedPath(files, job, video);
                    continue;
                }
                var path = files.path(reference.asText());
                // 仅检查本任务内的真实持久源文件，不读视频内容，也不接受相对路径跳到其他任务。
                if (!path.startsWith(files.path(job.id())) || !Files.isRegularFile(path) || Files.size(path) <= 0) return false;
            } catch (BusinessException | IOException failure) { return false; }
        }
        return true;
    }

    public void progress(OutlineJob job, String message) {
        if (OutlineEpisodeProgress.publish(job, message)) return;
        requireChanged(jdbc.update("UPDATE afv_outline_job SET progress=?,updated_at=NOW(3) WHERE id=? AND status='running' AND worker_token=?", boundedProgress(message), job.id(), job.workerToken()));
    }

    /** Bound only the UI column; execution issues retain the complete failure proof. */
    private static String boundedProgress(String value) {
        if (value == null || value.codePointCount(0, value.length()) <= 500) return value;
        return value.substring(0, value.offsetByCodePoints(0, 499)) + "…";
    }

    /** 请求先在租约事务内持久化，再调用 runner；停止或旧 worker 均不能越过这道围栏。 */
    public void saveCodexState(OutlineJob job, JsonNode execution, JsonNode preview, String progress) {
        transactions.executeWithoutResult(transaction -> {
            OutlineJob current = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, job.id()).getFirst();
            if (!current.status().equals("running") || !Objects.equals(current.workerToken(), job.workerToken()))
                throw new BusinessException(409, "后台任务已停止或执行权已变更");
            ObjectNode payload = current.payload().deepCopy();
            payload.set("codexExecution", execution.deepCopy());
            if (preview != null && job.kind().equals("original")) {
                for (JsonNode row : preview.path("episodes")) {
                    int episode = row.path("episode").asInt();
                    // Progress and runner timestamps are deliberately excluded from the
                    // checkpoint identity.  A repeated preview for an already approved
                    // episode must not create another whole-episode file merely because
                    // the surrounding preview gained a new row or the runner was resumed.
                    String contentHash = OutlineCodexHashes.json(episodeContent(row));
                    String fingerprint = execution.path("request").path("inputFingerprint").asText();
                    String checkpointRef = job.id() + "/whole-episode-final-" + episode + "-" + fingerprint + "-r"
                            + payload.path("codexRevision").asInt(0) + "-codex-preview.json";
                    boolean unchanged = false;
                    if (current.result() != null)
                        for (JsonNode previous : current.result().path("episodes"))
                            if (previous.path("episode").asInt(-1) == episode
                                    && contentHash.equals(OutlineCodexHashes.json(episodeContent(previous)))) {
                                unchanged = true;
                                break;
                            }
                    // An identical body from a new revision still needs its
                    // own preview identity. Never make the UI borrow an old
                    // run's file to display the current run's saved draft.
                    boolean sameRun = execution.path("runId").asText().equals(
                            current.payload().path("codexExecution").path("runId").asText());
                    if (unchanged && sameRun && Files.isRegularFile(files.path(checkpointRef))) continue;
                    ObjectNode one = ((ObjectNode) preview).deepCopy();
                    one.putArray("episodes").add(row);
                    ObjectNode checkpoint = mapper.createObjectNode();
                    checkpoint.putObject("identity").put("episode", episode).put("engine", "codex-v1")
                            .put("runId", execution.path("runId").asText());
                    checkpoint.set("result", one);
                    files.writeJson(checkpointRef, checkpoint);
                }
            }
            requireChanged(jdbc.update("UPDATE afv_outline_job SET payload_json=?,result_json=?,progress=?,updated_at=NOW(3) WHERE id=? AND status='running' AND worker_token=?",
                    json(payload), json(preview == null ? current.result() : preview), boundedProgress(progress == null ? current.progress() : progress),
                    job.id(), job.workerToken()));
        });
    }

    /** Only user-visible episode prose participates in preview checkpoint identity. */
    private ObjectNode episodeContent(JsonNode row) {
        ObjectNode content = mapper.createObjectNode();
        for (String field : List.of("episode", "summary", "synopsis", "content")) {
            JsonNode value = row.get(field);
            if (value != null) content.set(field, value.deepCopy());
        }
        return content;
    }

    public void saveMapping(OutlineJob job, JsonNode mapping) {
        requireChanged(jdbc.update("UPDATE afv_outline_job SET mapping_json=?,updated_at=NOW(3) WHERE id=? AND status='running' AND worker_token=?",
                json(mapping), job.id(), job.workerToken()));
    }

    /** Freeze the model's validated rules and download link together, before any episode is written. */
    public void saveReplacementPlan(OutlineJob job, JsonNode plan, String url, JsonNode mapping) {
        ObjectNode payload = job.payload().deepCopy();
        payload.set("replacementPlan", plan);
        payload.putObject("replacementFile").put("name", "自动替换方案.xlsx").put("url", url);
        requireChanged(jdbc.update("UPDATE afv_outline_job SET payload_json=?,mapping_json=?,updated_at=NOW(3) "
                        + "WHERE id=? AND status='running' AND worker_token=? AND kind='replacement' "
                        + "AND JSON_EXTRACT(payload_json,'$.replacementPlan') IS NULL",
                json(payload), json(mapping), job.id(), job.workerToken()));
    }

    public OutlineJob discard(String id) {
        return transactions.execute(transaction -> {
            OutlineJob job = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, id).getFirst();
            if (job.status().equals("cancelled")) return job;
            if (!job.status().equals("draft")) throw new BusinessException(409, "只能放弃尚未开始的上传");
            jdbc.queryForMap("SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE", job.projectId());
            jdbc.update("UPDATE afv_outline_job SET status='cancelled',progress='已放弃上传，原文件保留' WHERE id=?", id);
            List<String> previous = jdbc.queryForList("SELECT id FROM afv_outline_job WHERE project_id=? AND kind='original' AND status='completed' ORDER BY created_at DESC LIMIT 1", String.class, job.projectId());
            jdbc.update("UPDATE afv_outline_workflow SET active_job_id=NULL,original_job_id=? WHERE project_id=? AND active_job_id=?",
                    previous.isEmpty() ? null : previous.getFirst(), job.projectId(), id);
            return get(id);
        });
    }

    public OutlineJob accept(String id) {
        return transactions.execute(transaction -> {
            OutlineJob job = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, id).getFirst();
            if (!job.status().equals("needs_review") || job.result() == null || job.fileUrl() == null)
                throw new BusinessException(409, "只有已生成且需要审阅的稿件可以接受");
            Map<String, Object> row = jdbc.queryForMap("SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE", job.projectId());
            String column = job.kind().equals("original") ? "original_job_id" : "replacement_job_id";
            if (!id.equals(row.get(column)) || row.get("active_job_id") != null
                    || job.sourceJobId() != null && !job.sourceJobId().equals(row.get("original_job_id")))
                throw new BusinessException(409, "项目版本已变化，请刷新后操作");
            jdbc.update("UPDATE afv_outline_job SET status='completed',progress='已审阅接受',error=NULL,updated_at=NOW(3) WHERE id=?", id);
            OutlineJob completed = get(id);
            if (fileCleanup != null) fileCleanup.enqueue(completed);
            return completed;
        });
    }

    public void finish(OutlineJob job, String status, String error, JsonNode result, JsonNode mapping, String fileUrl) {
        transactions.executeWithoutResult(transaction -> {
            requireChanged(jdbc.update("UPDATE afv_outline_job SET status=?,progress=?,error=?,result_json=?,mapping_json=?,file_url=?,worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=? AND status='running' AND worker_token=?",
                    status, finishProgress(job, status, error, result, mapping),
                    error, json(result), json(mapping), fileUrl, job.id(), job.workerToken()));
            jdbc.update("UPDATE afv_outline_workflow SET active_job_id=NULL WHERE project_id=? AND active_job_id=?", job.projectId(), job.id());
            if (status.equals("completed") && fileCleanup != null) fileCleanup.enqueue(get(job.id()));
        });
    }

    private String finishProgress(OutlineJob job, String status, String error, JsonNode result, JsonNode mapping) {
        if (status.equals("completed")) return "已完成";
        String operation = job.kind().equals("original") ? "原文提取" : "替换处理";
        if (error != null && (error.contains("超时") || error.contains("超过时间预算")
                || error.contains("达到时间预算") || error.contains("TURN_TIMEOUT")))
            return operation + "超时，可重试";
        if ("failed".equals(status) && OutlineProjectVideoExtraction.enabled(job) && result != null
                && result.path("rejectedReviewRevision").asInt(-1) == job.payload().path("lengthRevision").asInt(0))
            return "审校未通过，已保存分集稿，可重试";
        if (!status.equals("needs_review")) return operation + "失败，可重试";
        if (result != null && !result.isNull()) return "稿件内容需要审阅";
        // A missing draft can also mean a runner or review failure. Only the
        // mapping review stage may ask the user to fix replacement rules.
        if (job.kind().equals("replacement") && mapping != null && mapping.isObject()
                && OutlineWorkflowApplication.requiresReview(mapping) && error != null
                && error.startsWith("替换表存在无法明确对应的规则"))
            return "替换对应关系需要核对";
        return operation + "未完成，请查看问题后重试";
    }

    /** 只取本任务同集已经过局部编辑校验的收据；调用方仍需校验分集指纹。 */
    List<JsonNode> completedEpisodeEdits(String jobId, int episode) {
        return jdbc.query("SELECT result_json FROM afv_outline_step WHERE job_id=? AND status='completed' "
                        + "AND step_key LIKE ? ORDER BY updated_at DESC",
                (row, index) -> node(row.getString("result_json")), jobId, "quality-repair-" + episode + "-%");
    }

    public Step step(String jobId, String key) {
        return jdbc.query("SELECT * FROM afv_outline_step WHERE job_id=? AND step_key=?", (row, index) -> new Step(
                row.getString("conversation_id"), row.getString("status"), node(row.getString("result_json"))), jobId, key)
                .stream().findFirst().orElse(null);
    }

    public void saveStep(OutlineJob job, String key, String conversation, String status, JsonNode result) {
        transactions.executeWithoutResult(transaction -> {
            OutlineJob current = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, job.id()).getFirst();
            if (!Objects.equals(current.workerToken(), job.workerToken()) || !current.status().equals("running"))
                throw new BusinessException(409, "后台任务执行权已变更");
            Step previous = step(job.id(), key);
            jdbc.update("INSERT INTO afv_outline_step(job_id,step_key,conversation_id,status,result_json) VALUES (?,?,?,?,?) ON DUPLICATE KEY UPDATE conversation_id=VALUES(conversation_id),status=VALUES(status),result_json=VALUES(result_json),updated_at=NOW(3)",
                    job.id(), key, conversation, status, json(result));
            // 仅登记启用后新建的内部会话；完成检查点与清理资格在同一事务提交。
            if (historyCleanupEnabled && (previous == null || !previous.conversationId().equals(conversation))) {
                if (previous != null) requestHistoryCleanup(previous.conversationId());
                // State sessions are tombstoned only when their cleanup is sealed
                // (or when a project is physically deleted). Registering a
                // tombstone here would make a live session look retired and adds
                // one permanent row for every newly created conversation.
                jdbc.update("INSERT IGNORE INTO afv_outline_agent_history_cleanup(conversation_id,job_id,step_key,user_id) VALUES (?,?,?,?)",
                        conversation, job.id(), key, job.userId());
            }
            if (status.equals("completed") && result != null && !result.isNull()) requestHistoryCleanup(conversation);
        });
    }

    private void requestHistoryCleanup(String conversation) {
        jdbc.update("UPDATE afv_outline_agent_history_cleanup SET requested_at=COALESCE(requested_at,UTC_TIMESTAMP(3)),next_attempt_at=UTC_TIMESTAMP(3) WHERE conversation_id=? AND cleaned_at IS NULL",
                conversation);
    }

    /** 证据文件也在短行锁内发布，停止或旧 token 不能覆盖重试后的检查点。 */
    public void saveMediaCheckpoint(OutlineJob job, Runnable publish) {
        transactions.executeWithoutResult(transaction -> {
            OutlineJob current = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, job.id()).getFirst();
            if (!Objects.equals(current.workerToken(), job.workerToken()) || !current.status().equals("running"))
                throw new BusinessException(409, "后台任务执行权已变更");
            publish.run();
        });
    }

    private void requireChanged(int count) {
        if (count != 1) throw new BusinessException(409, "后台任务执行权已变更");
    }

    private OutlineJob job(ResultSet row, int index) throws SQLException {
        return new OutlineJob(row.getString("id"), row.getLong("project_id"), row.getLong("user_id"),
                row.getString("kind"), row.getString("status"), row.getString("progress"), row.getString("error"),
                row.getString("source_job_id"), row.getObject("model_id", Long.class), node(row.getString("payload_json")),
                node(row.getString("result_json")), node(row.getString("mapping_json")), row.getString("file_url"),
                row.getString("worker_token"), row.getTimestamp("updated_at").toLocalDateTime());
    }

    private JsonNode node(String value) {
        if (value == null) return null;
        try { return mapper.readTree(value); }
        catch (Exception exception) { throw new IllegalStateException("工作流持久数据无法解析", exception); }
    }

    private String json(JsonNode value) { return value == null ? null : value.toString(); }
    public record Step(String conversationId, String status, JsonNode result) { }

    public record OutlineJobSummary(String id, long projectId, String kind, String status,
            String progress, String error, String sourceJobId, String fileUrl,
            LocalDateTime updatedAt, String executionModel, String executionEffort, String executionEngine,
            String workflowProfile, String executionSourceModel, JsonNode pipelineProgress,
            JsonNode executionManifest, JsonNode replacementFile, String firstStartedAt,
            Number elapsedBefore, JsonNode createdAt) { }
    /** Resume an already prepared revision without incrementing it or rebuilding completed episodes. */
    public OutlineJob upgradePreparedRuntime(OutlineJob observed, JsonNode nextRequest, JsonNode proof,
            String target, Instant now, long actor) {
        return transactions.execute(transaction -> {
            OutlineJob job = jdbc.query("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE", this::job, observed.id())
                    .stream().findFirst().orElseThrow(() -> new BusinessException(404, "任务不存在"));
            if (!job.equals(observed)) throw new BusinessException(409, "任务在核验期间发生变化，本次没有续跑");
            if (!projects.canAccessProject(job.projectId(), actor)) throw new BusinessException(403, "无权续跑此项目任务");
            Map<String, Object> row = jdbc.queryForMap("SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE", job.projectId());
            if (!job.id().equals(row.get("original_job_id"))) throw new BusinessException(409, "只能续跑当前原文任务");
            if (row.get("active_job_id") != null && !job.id().equals(row.get("active_job_id")))
                throw new BusinessException(409, "项目正在处理其他任务");
            proofArchive.verifyPointers(job.id(), job.payload());
            ObjectNode payload = OutlineCodexRuntimeUpgrade.preparedPayload(job, nextRequest, proof, target, now);
            proofArchive.compactPayload(job.id(), payload);
            requireChanged(jdbc.update("UPDATE afv_outline_job SET status='queued',progress='继续未完成集，已完成内容保留',"
                            + "error=NULL,payload_json=?,worker_token=NULL,lease_until=NULL,updated_at=NOW(3) "
                            + "WHERE id=? AND status=? AND worker_token IS NULL", json(payload), job.id(), job.status()));
            jdbc.update("UPDATE afv_outline_workflow SET active_job_id=? WHERE project_id=?", job.id(), job.projectId());
            return get(job.id());
        });
    }


}
