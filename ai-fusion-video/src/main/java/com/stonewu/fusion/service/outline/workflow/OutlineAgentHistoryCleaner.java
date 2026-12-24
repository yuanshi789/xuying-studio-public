package com.stonewu.fusion.service.outline.workflow;

import com.stonewu.fusion.service.ai.agentscope.state.AgentStatePreflight;
import com.stonewu.fusion.service.ai.run.OwnedExecutionRegistry;
import jakarta.annotation.PreDestroy;
import lombok.extern.slf4j.Slf4j;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.Duration;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Objects;
import java.util.Set;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.stream.Collectors;

/** 清理已经被业务检查点取代的内部模型历史；正式结果不参与清理。 */
@Component
@ConditionalOnProperty(prefix = "app.outline.agent-history", name = "cleanup-enabled",
        havingValue = "true", matchIfMissing = true)
@Slf4j
public class OutlineAgentHistoryCleaner {
    private static final int ROW_BATCH_SIZE = 500;
    private static final Set<String> TERMINAL = Set.of("COMPLETED", "FAILED", "CANCELLED");
    private final JdbcTemplate jdbc;
    private final TransactionTemplate transactions;
    private final AgentStatePreflight states;
    private final OwnedExecutionRegistry executions;
    private final AtomicBoolean cleaning = new AtomicBoolean();
    private final ThreadPoolExecutor worker = new ThreadPoolExecutor(1, 1, 0, TimeUnit.SECONDS,
            new ArrayBlockingQueue<>(1), task -> {
                Thread thread = new Thread(task, "outline-history-cleanup");
                thread.setDaemon(true);
                return thread;
            });

    public OutlineAgentHistoryCleaner(JdbcTemplate jdbc, TransactionTemplate transactions,
            AgentStatePreflight states, OwnedExecutionRegistry executions) {
        this.jdbc = jdbc;
        this.transactions = transactions;
        this.states = states;
        this.executions = executions;
    }

    @Scheduled(initialDelayString = "${app.outline.agent-history.initial-delay-ms:60000}",
            fixedDelayString = "${app.outline.agent-history.cleanup-delay-ms:60000}")
    public void scheduledCleanup() {
        if (!cleaning.compareAndSet(false, true)) return;
        try {
            worker.execute(() -> {
                try {
                    int cleaned = cleanBatch(20);
                    if (cleaned > 0) log.info("Outline temporary Agent history cleaned [conversations={}]", cleaned);
                } catch (RuntimeException failure) {
                    log.warn("Outline Agent history cleanup pending [failure={}]", failure.getClass().getSimpleName());
                } finally {
                    cleaning.set(false);
                }
            });
        } catch (RuntimeException rejected) {
            cleaning.set(false);
            log.warn("Outline Agent history cleanup not scheduled [failure={}]", rejected.getClass().getSimpleName());
        }
    }

    @PreDestroy
    public void close() {
        worker.shutdownNow();
    }

    /** 每个会话每轮只清有限行；失败留在持久队列，下轮继续，不影响已保存大纲。 */
    public int cleanBatch(int limit) {
        if (limit < 1 || limit > 100) throw new IllegalArgumentException("limit must be between 1 and 100");
        List<String> candidates = jdbc.queryForList("""
                SELECT conversation_id FROM afv_outline_agent_history_cleanup
                WHERE requested_at IS NOT NULL AND cleaned_at IS NULL
                  AND next_attempt_at <= UTC_TIMESTAMP(3)
                ORDER BY next_attempt_at, conversation_id LIMIT ?
                """, String.class, limit);
        int cleaned = 0;
        for (String conversation : candidates) {
            if (Thread.currentThread().isInterrupted()) break;
            try {
                Plan plan = transactions.execute(ignored -> seal(conversation));
                if (plan == null) continue;
                for (String session : plan.runs().stream().map(Run::sessionId).distinct().toList()) {
                    states.deleteSession(Long.toString(plan.request().userId()), session).block(Duration.ofSeconds(30));
                }
                if (Boolean.TRUE.equals(transactions.execute(ignored -> deleteBatch(plan)))) cleaned++;
            } catch (RuntimeException failure) {
                log.warn("Outline Agent history cleanup pending [conversation={}, failure={}]",
                        conversation, failure.getClass().getSimpleName());
            }
        }
        return cleaned;
    }

    private Plan seal(String conversation) {
        List<Request> requests = jdbc.query("""
                SELECT conversation_id, job_id, step_key, user_id, cleanup_started_at
                FROM afv_outline_agent_history_cleanup
                WHERE conversation_id=? AND requested_at IS NOT NULL AND cleaned_at IS NULL
                  AND next_attempt_at <= UTC_TIMESTAMP(3)
                FOR UPDATE SKIP LOCKED
                """, (row, index) -> new Request(row.getString("conversation_id"), row.getString("job_id"),
                        row.getString("step_key"), row.getLong("user_id"),
                        row.getObject("cleanup_started_at", LocalDateTime.class)), conversation);
        if (requests.isEmpty()) return null;
        Request request = requests.getFirst();
        jdbc.update("""
                UPDATE afv_outline_agent_history_cleanup
                SET next_attempt_at=TIMESTAMPADD(SECOND,60,UTC_TIMESTAMP(3)) WHERE conversation_id=?
                """, conversation);
        if (!checkpointReplacedHistory(request)) return null;

        // 与新运行的入场共用会话锁；seal 提交后该内部会话不可再入场或写状态。
        List<Long> owners = jdbc.queryForList("""
                SELECT user_id FROM afv_agent_conversation WHERE conversation_id=? FOR UPDATE
                """, Long.class, conversation);
        if (owners.size() != 1 || owners.getFirst() != request.userId()) return null;
        List<Run> runs = jdbc.query("""
                SELECT run_id, user_id, agent_state_session_id, status, terminal_sequence,
                       projected_through_sequence, projection_completed_at
                FROM afv_agent_run WHERE conversation_id=? ORDER BY id FOR UPDATE NOWAIT
                """, (row, index) -> new Run(row.getString("run_id"), row.getLong("user_id"),
                        row.getString("agent_state_session_id"), row.getString("status"),
                        row.getObject("terminal_sequence", Long.class), row.getLong("projected_through_sequence"),
                        row.getObject("projection_completed_at", LocalDateTime.class)), conversation);
        if (runs.isEmpty() || runs.stream().anyMatch(run -> !ready(run, request.userId()))) return null;
        Set<String> live = executions.snapshot().stream().map(handle -> handle.runId()).collect(Collectors.toSet());
        if (runs.stream().anyMatch(run -> live.contains(run.runId()))) return null;
        for (Run run : runs) {
            Long claimed = jdbc.queryForObject("""
                    SELECT COUNT(*) FROM afv_agent_event
                    WHERE run_id=? AND publish_status='CLAIMED' AND publish_claim_until>UTC_TIMESTAMP(3)
                    """, Long.class, run.runId());
            if (claimed == null || claimed > 0) return null;
        }
        if (request.sealedAt() == null) {
            jdbc.update("""
                    UPDATE afv_outline_agent_history_cleanup SET cleanup_started_at=UTC_TIMESTAMP(3)
                    WHERE conversation_id=? AND cleanup_started_at IS NULL
                    """, conversation);
            jdbc.update("""
                    UPDATE afv_agent_conversation SET deleted=1, update_time=UTC_TIMESTAMP(3)
                    WHERE conversation_id=? AND user_id=?
                    """, conversation, request.userId());
        }
        return new Plan(request, runs);
    }

    private boolean checkpointReplacedHistory(Request request) {
        List<Checkpoint> checkpoints = jdbc.query("""
                SELECT s.conversation_id,s.status,s.result_json IS NOT NULL AS result_saved
                FROM afv_outline_step s JOIN afv_outline_job j ON j.id=s.job_id
                WHERE s.job_id=? AND s.step_key=? AND j.user_id=?
                """, (row, index) -> new Checkpoint(row.getString("conversation_id"),
                        row.getString("status"), row.getBoolean("result_saved")),
                request.jobId(), request.stepKey(), request.userId());
        if (checkpoints.size() != 1) return false;
        Checkpoint checkpoint = checkpoints.getFirst();
        return !Objects.equals(checkpoint.conversationId(), request.conversationId())
                || ("completed".equals(checkpoint.status()) && checkpoint.resultSaved());
    }

    private boolean ready(Run run, long userId) {
        return run.userId() == userId && TERMINAL.contains(run.status()) && run.sessionId() != null
                && !run.sessionId().isBlank() && run.terminalSequence() != null
                && run.projectedThrough() >= run.terminalSequence() && run.projectedAt() != null;
    }

    private boolean deleteBatch(Plan plan) {
        String conversation = plan.request().conversationId();
        List<String> locked = jdbc.queryForList("""
                SELECT conversation_id FROM afv_outline_agent_history_cleanup
                WHERE conversation_id=? AND cleanup_started_at IS NOT NULL AND cleaned_at IS NULL FOR UPDATE
                """, String.class, conversation);
        if (locked.isEmpty()) return false;
        for (Run run : plan.runs()) {
            // 发布者在 seal 前后抢占事件也不会被删除；过期认领可安全回收。
            jdbc.update("""
                    DELETE FROM afv_agent_event WHERE run_id=?
                      AND (publish_status<>'CLAIMED' OR publish_claim_until<=UTC_TIMESTAMP(3))
                    ORDER BY id LIMIT ?
                    """, run.runId(), ROW_BATCH_SIZE);
        }
        jdbc.update("DELETE FROM afv_agent_message WHERE conversation_id=? ORDER BY id LIMIT ?",
                conversation, ROW_BATCH_SIZE);
        Long messages = jdbc.queryForObject("SELECT COUNT(*) FROM afv_agent_message WHERE conversation_id=?",
                Long.class, conversation);
        if (messages == null || messages > 0) return false;
        for (Run run : plan.runs()) {
            Long events = jdbc.queryForObject("SELECT COUNT(*) FROM afv_agent_event WHERE run_id=?", Long.class, run.runId());
            if (events == null || events > 0) return false;
        }
        jdbc.update("""
                UPDATE afv_agent_run SET agent_definition_snapshot_json='{}'
                WHERE conversation_id=? AND user_id=?
                """, conversation, plan.request().userId());
        jdbc.update("""
                UPDATE afv_agent_conversation SET message_count=0,agent_state_expired_at=UTC_TIMESTAMP(3),
                    update_time=UTC_TIMESTAMP(3) WHERE conversation_id=? AND user_id=?
                """, conversation, plan.request().userId());
        jdbc.update("""
                UPDATE afv_outline_agent_history_cleanup SET cleaned_at=UTC_TIMESTAMP(3) WHERE conversation_id=?
                """, conversation);
        return true;
    }

    record Request(String conversationId, String jobId, String stepKey, long userId, LocalDateTime sealedAt) { }
    record Run(String runId, long userId, String sessionId, String status, Long terminalSequence,
               long projectedThrough, LocalDateTime projectedAt) { }
    record Checkpoint(String conversationId, String status, boolean resultSaved) { }
    private record Plan(Request request, List<Run> runs) { }
}
