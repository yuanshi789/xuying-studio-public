package com.stonewu.fusion.service.outline.workflow;

import com.stonewu.fusion.service.ai.agentscope.state.AgentStatePreflight;
import com.stonewu.fusion.service.ai.run.AgentExecutionHandle;
import com.stonewu.fusion.service.ai.run.OwnedExecutionRegistry;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;
import reactor.core.publisher.Mono;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class OutlineAgentHistoryCleanerTests {
    private static final LocalDateTime NOW = LocalDateTime.of(2026, 9, 29, 12, 0);
    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final PlatformTransactionManager manager = mock(PlatformTransactionManager.class);
    private final AgentStatePreflight states = mock(AgentStatePreflight.class);
    private final OwnedExecutionRegistry executions = mock(OwnedExecutionRegistry.class);
    private final OutlineAgentHistoryCleaner cleaner = new OutlineAgentHistoryCleaner(
            jdbc, new TransactionTemplate(manager), states, executions);
    private final List<String> mutations = new ArrayList<>();
    private List<OutlineAgentHistoryCleaner.Run> runs = List.of(completedRun());
    private OutlineAgentHistoryCleaner.Checkpoint checkpoint =
            new OutlineAgentHistoryCleaner.Checkpoint("conversation", "completed", true);
    private long claimedEvents;
    private long remainingEvents;
    private long remainingMessages;
    private boolean sealed;
    private boolean cleaned;
    private boolean missingQueue;
    private boolean wrongOwner;

    @BeforeEach
    void arrange() {
        when(manager.getTransaction(any())).thenAnswer(ignored -> new SimpleTransactionStatus());
        when(executions.snapshot()).thenReturn(List.of());
        when(states.deleteSession("7", "session")).thenReturn(Mono.empty());
        doAnswer(invocation -> {
            String sql = invocation.getArgument(0);
            if (sql.contains("FROM afv_outline_agent_history_cleanup")) {
                if (sql.contains("LIMIT ?")) return cleaned || missingQueue ? List.of() : List.of("conversation");
                return cleaned ? List.of() : List.of("conversation");
            }
            if (sql.contains("FROM afv_agent_conversation")) return List.of(wrongOwner ? 8L : 7L);
            throw new AssertionError("Unexpected list query: " + sql);
        }).when(jdbc).queryForList(anyString(), any(Class.class), any(Object[].class));
        doAnswer(invocation -> {
            String sql = invocation.getArgument(0);
            if (sql.contains("FROM afv_outline_agent_history_cleanup")) {
                return List.of(new OutlineAgentHistoryCleaner.Request(
                        "conversation", "job", "step", 7L, sealed ? NOW : null));
            }
            if (sql.contains("FROM afv_outline_step")) return checkpoint == null ? List.of() : List.of(checkpoint);
            if (sql.contains("FROM afv_agent_run")) return runs;
            throw new AssertionError("Unexpected row query: " + sql);
        }).when(jdbc).query(anyString(), anyRowMapper(), any(Object[].class));
        when(jdbc.queryForObject(anyString(), eq(Long.class), any(Object[].class))).thenAnswer(invocation -> {
            String sql = invocation.getArgument(0);
            if (sql.contains("publish_status='CLAIMED'")) return claimedEvents;
            if (sql.contains("FROM afv_agent_message")) return remainingMessages;
            if (sql.contains("FROM afv_agent_event")) return remainingEvents;
            throw new AssertionError("Unexpected count query: " + sql);
        });
        when(jdbc.update(anyString(), any(Object[].class))).thenAnswer(invocation -> {
            String sql = invocation.getArgument(0);
            mutations.add(sql);
            if (sql.contains("SET cleanup_started_at=")) sealed = true;
            if (sql.contains("SET cleaned_at=")) cleaned = true;
            return 1;
        });
    }

    @Test
    void completedCheckpointRemovesTemporaryHistoryButPreservesBusinessResultsAndUsage() {
        assertThat(cleaner.cleanBatch(20)).isEqualTo(1);

        verify(states).deleteSession("7", "session");
        assertThat(mutations).anyMatch(sql -> sql.startsWith("DELETE FROM afv_agent_event"));
        assertThat(mutations).anyMatch(sql -> sql.startsWith("DELETE FROM afv_agent_message"));
        assertThat(mutations).anyMatch(sql -> sql.contains("agent_definition_snapshot_json='{}'"));
        assertThat(mutations).noneMatch(sql -> sql.contains("UPDATE afv_outline_step")
                || sql.contains("DELETE FROM afv_outline_") || sql.contains("UPDATE afv_outline_job")
                || sql.contains("afv_agent_model_call_usage") || sql.contains("DELETE FROM afv_agent_run"));
        assertThat(mutations).noneMatch(sql -> sql.contains("terminal_sequence=")
                || sql.contains("projected_through_sequence=") || sql.contains("usage_settled="));
        assertThat(mutations.indexOf(mutations.stream().filter(sql -> sql.contains("SET cleanup_started_at="))
                .findFirst().orElseThrow())).isLessThan(mutations.indexOf(mutations.stream()
                .filter(sql -> sql.startsWith("DELETE FROM afv_agent_event")).findFirst().orElseThrow()));
    }

    @Test
    void completedCleanupIsIdempotent() {
        assertThat(cleaner.cleanBatch(20)).isEqualTo(1);
        int afterFirst = mutations.size();
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertThat(mutations).hasSize(afterFirst);
        verify(states, times(1)).deleteSession("7", "session");
    }

    @Test
    void conversationsWithoutNewQueueRegistrationAreNeverTouched() {
        missingQueue = true;
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertUntouched();
    }

    @ParameterizedTest
    @ValueSource(strings = {"running", "failed"})
    void incompleteCheckpointKeepsReplayAndRetryHistory(String status) {
        checkpoint = new OutlineAgentHistoryCleaner.Checkpoint("conversation", status, false);
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertUntouched();
    }

    @Test
    void completedCheckpointWithoutSavedResultIsProtected() {
        checkpoint = new OutlineAgentHistoryCleaner.Checkpoint("conversation", "completed", false);
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertUntouched();
    }

    @Test
    void missingBusinessCheckpointIsProtected() {
        checkpoint = null;
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertUntouched();
    }

    @Test
    void supersededFailedAttemptCanBeCleanedWhileReplacementIsRunning() {
        checkpoint = new OutlineAgentHistoryCleaner.Checkpoint("replacement-conversation", "running", false);
        runs = List.of(new OutlineAgentHistoryCleaner.Run("run", 7L, "session", "FAILED", 8L, 8L, NOW));
        assertThat(cleaner.cleanBatch(20)).isEqualTo(1);
        verify(states).deleteSession("7", "session");
    }

    @ParameterizedTest
    @ValueSource(strings = {"RUNNING", "WAITING_CONFIRMATION", "WAITING_EXTERNAL", "CANCEL_REQUESTED"})
    void activeOrWaitingRunProtectsWholeConversation(String status) {
        runs = List.of(completedRun(), new OutlineAgentHistoryCleaner.Run(
                "child", 7L, "child-session", status, null, 0L, null));
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertUntouched();
    }

    @Test
    void terminalRunWithUnfinishedProjectionIsProtected() {
        runs = List.of(new OutlineAgentHistoryCleaner.Run("run", 7L, "session", "COMPLETED", 8L, 7L, NOW));
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertUntouched();
    }

    @Test
    void completedCursorWithoutProjectionCompletionIsProtected() {
        runs = List.of(new OutlineAgentHistoryCleaner.Run("run", 7L, "session", "COMPLETED", 8L, 8L, null));
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertUntouched();
    }

    @Test
    void liveExecutionAfterTerminalCommitPreventsEarlyStateDeletion() {
        AgentExecutionHandle handle = mock(AgentExecutionHandle.class);
        when(handle.runId()).thenReturn("run");
        when(executions.snapshot()).thenReturn(List.of(handle));
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertUntouched();
    }

    @Test
    void unexpiredPublisherClaimPreventsSealing() {
        claimedEvents = 1;
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertUntouched();
    }

    @Test
    void remainingEventsKeepQueuePendingAndNeverCompactRun() {
        remainingEvents = 1;
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertThat(sealed).isTrue();
        assertThat(cleaned).isFalse();
        assertThat(mutations).anyMatch(sql -> sql.contains("publish_status<>'CLAIMED'"));
        assertThat(mutations).noneMatch(sql -> sql.contains("agent_definition_snapshot_json='{}'"));
        remainingEvents = 0;
        assertThat(cleaner.cleanBatch(20)).isEqualTo(1);
    }

    @Test
    void remainingMessagesKeepQueuePending() {
        remainingMessages = 1;
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertThat(cleaned).isFalse();
        assertThat(mutations).noneMatch(sql -> sql.contains("agent_definition_snapshot_json='{}'"));
    }

    @Test
    void stateDeletionFailureKeepsSealAndRetriesWithoutDeletingJournal() {
        when(states.deleteSession("7", "session"))
                .thenReturn(Mono.error(new IllegalStateException("store unavailable")), Mono.empty());
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertThat(sealed).isTrue();
        assertThat(cleaned).isFalse();
        assertThat(mutations).noneMatch(sql -> sql.startsWith("DELETE"));
        assertThat(cleaner.cleanBatch(20)).isEqualTo(1);
        verify(states, times(2)).deleteSession("7", "session");
    }

    @Test
    void differentConversationOwnerIsProtected() {
        wrongOwner = true;
        assertThat(cleaner.cleanBatch(20)).isZero();
        assertUntouched();
    }

    @Test
    void schedulerReturnsWhileDedicatedWorkerIsBlockedAndDoesNotQueueDuplicateCycles() throws Exception {
        CountDownLatch started = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        CountDownLatch finished = new CountDownLatch(1);
        doAnswer(invocation -> {
            started.countDown();
            try {
                if (!release.await(5, TimeUnit.SECONDS)) throw new IllegalStateException("Test did not release worker");
            } finally {
                finished.countDown();
            }
            return List.of();
        }).when(jdbc).queryForList(anyString(), eq(String.class), eq(20));
        try (var scheduledThread = Executors.newSingleThreadExecutor()) {
            scheduledThread.submit(cleaner::scheduledCleanup).get(1, TimeUnit.SECONDS);
            assertThat(started.await(1, TimeUnit.SECONDS)).isTrue();
            scheduledThread.submit(cleaner::scheduledCleanup).get(1, TimeUnit.SECONDS);
            verify(jdbc, times(1)).queryForList(anyString(), eq(String.class), eq(20));
        } finally {
            release.countDown();
            assertThat(finished.await(1, TimeUnit.SECONDS)).isTrue();
            cleaner.close();
        }
    }

    private void assertUntouched() {
        assertThat(sealed).isFalse();
        assertThat(mutations).noneMatch(sql -> sql.startsWith("DELETE") || sql.contains("SET deleted=1"));
        verify(states, never()).deleteSession(anyString(), anyString());
    }

    private static OutlineAgentHistoryCleaner.Run completedRun() {
        return new OutlineAgentHistoryCleaner.Run("run", 7L, "session", "COMPLETED", 8L, 8L, NOW);
    }

    private static RowMapper<Object> anyRowMapper() {
        return any();
    }
}
