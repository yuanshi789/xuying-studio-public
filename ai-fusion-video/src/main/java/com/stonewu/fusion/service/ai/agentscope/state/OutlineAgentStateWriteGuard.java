package com.stonewu.fusion.service.ai.agentscope.state;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;

import javax.sql.DataSource;
import java.util.List;
import java.util.Objects;
import java.util.concurrent.Semaphore;

/** Prevents SDK cleanup callbacks from recreating already retired outline state. */
public final class OutlineAgentStateWriteGuard implements AgentStateWriteGuard {

    private static final String FIND_CONVERSATION = """
            SELECT DISTINCT run.conversation_id FROM afv_agent_run run
            JOIN afv_outline_agent_history_cleanup cleanup
              ON cleanup.conversation_id = run.conversation_id
             AND cleanup.user_id = run.user_id
            WHERE run.user_id = ? AND run.agent_state_session_id = ?
            LIMIT 2
            """;
    private static final String FIND_TOMBSTONE = """
            SELECT tombstone.conversation_id
            FROM afv_outline_agent_state_tombstone tombstone
            WHERE tombstone.user_id = ? AND tombstone.agent_state_session_id = ?
            LIMIT 2
            """;
    private static final String LOCK_CLEANUP = """
            SELECT cleanup_started_at IS NOT NULL AS sealed
            FROM afv_outline_agent_history_cleanup
            WHERE conversation_id = ? AND user_id = ?
            FOR UPDATE
            """;

    private final JdbcTemplate jdbc;
    private final TransactionTemplate transaction;
    private final Semaphore writePermit = new Semaphore(1, true);

    public OutlineAgentStateWriteGuard(DataSource dataSource) {
        this(new JdbcTemplate(Objects.requireNonNull(dataSource, "dataSource must not be null")),
                new DataSourceTransactionManager(dataSource));
    }

    OutlineAgentStateWriteGuard(JdbcTemplate jdbc, PlatformTransactionManager transactions) {
        this.jdbc = Objects.requireNonNull(jdbc, "jdbc must not be null");
        this.transaction = new TransactionTemplate(
                Objects.requireNonNull(transactions, "transactions must not be null"));
        transaction.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
        transaction.setIsolationLevel(TransactionDefinition.ISOLATION_READ_COMMITTED);
    }

    @Override
    public void write(StateStoreSlot slot, Runnable save) {
        Objects.requireNonNull(slot, "slot must not be null");
        Objects.requireNonNull(save, "save must not be null");
        // The SDK adds userId + ':' only in its physical MySQL key. Run identity
        // stores the original sessionId supplied to RuntimeContext.
        // A tombstone is a durable retirement marker. Check it before the live
        // run lookup so deleting the cleanup queue row cannot reopen the session.
        List<String> tombstones = jdbc.queryForList(
                FIND_TOMBSTONE, String.class, slot.userId(), slot.sessionId());
        if (tombstones != null && !tombstones.isEmpty()) {
            return;
        }
        List<String> foundConversations = jdbc.queryForList(
                FIND_CONVERSATION, String.class, slot.userId(), slot.sessionId());
        List<String> conversations = foundConversations == null ? List.of() : foundConversations;
        if (conversations.isEmpty()) {
            // Deletion may commit between the first tombstone check and the run
            // lookup. A missing run alone must not turn a retired session into
            // an ordinary unguarded save.
            List<String> retired = jdbc.queryForList(
                    FIND_TOMBSTONE, String.class, slot.userId(), slot.sessionId());
            if (retired != null && !retired.isEmpty()) {
                return;
            }
            save.run();
            return;
        }
        if (conversations.size() != 1) {
            throw new IllegalStateException("Agent state session belongs to multiple conversations");
        }
        acquireWritePermit();
        try {
            transaction.executeWithoutResult(ignored -> {
                List<Boolean> sealed = jdbc.queryForList(
                        LOCK_CLEANUP, Boolean.class, conversations.getFirst(), slot.userId());
                // Queue rows are created before admission. Hold their lock until
                // the SDK's separate save transaction commits.
                if (sealed.isEmpty()) {
                    // Project deletion writes the durable tombstone before removing
                    // the queue row. Recheck it inside the transaction and treat a
                    // hit as a normal sealed-state rejection.
                    List<String> retired = jdbc.queryForList(
                            FIND_TOMBSTONE, String.class, slot.userId(), slot.sessionId());
                    if (retired != null && !retired.isEmpty()) {
                        return;
                    }
                    throw new IllegalStateException("Outline state cleanup registration disappeared");
                }
                if (!Boolean.TRUE.equals(sealed.getFirst())) {
                    save.run();
                }
            });
        } finally {
            writePermit.release();
        }
    }

    private void acquireWritePermit() {
        // The official SDK opens a second connection for save. Acquire before
        // opening the queue transaction so parallel saves cannot exhaust the pool.
        try {
            writePermit.acquire();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("Interrupted while waiting to save outline state", interrupted);
        }
    }
}
