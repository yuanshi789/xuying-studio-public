package com.stonewu.fusion.service.ai.agentscope.state;

import io.agentscope.core.state.State;
import io.agentscope.extensions.mysql.state.MysqlAgentStateStore;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfSystemProperty;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** Real InnoDB lock ordering against the explicitly supplied disposable fixture. */
@EnabledIfSystemProperty(named = "outline.history.guard.jdbc-url", matches = ".+")
class OutlineAgentStateWriteGuardIT {

    private static DriverManagerDataSource dataSource;
    private static JdbcTemplate jdbc;
    private static final StateStoreSlot SLOT = new StateStoreSlot("42", "afv:v2:outline:video_outline");

    @BeforeAll
    static void createFixtureTables() {
        dataSource = new DriverManagerDataSource(
                System.getProperty("outline.history.guard.jdbc-url"), "root", "");
        jdbc = new JdbcTemplate(dataSource);
        jdbc.execute("""
                CREATE TABLE IF NOT EXISTS afv_agent_run (
                  run_id VARCHAR(64) PRIMARY KEY, conversation_id VARCHAR(64) NOT NULL,
                  user_id BIGINT NOT NULL, agent_state_session_id VARCHAR(255) NOT NULL,
                  KEY idx_guard_session(user_id, agent_state_session_id)
                ) ENGINE=InnoDB
                """);
        jdbc.execute("""
                CREATE TABLE IF NOT EXISTS afv_outline_agent_history_cleanup (
                  conversation_id VARCHAR(64) PRIMARY KEY, user_id BIGINT NOT NULL,
                  cleanup_started_at DATETIME(3) NULL
                ) ENGINE=InnoDB
                """);
        jdbc.execute("""
                CREATE TABLE IF NOT EXISTS afv_outline_agent_state_tombstone (
                  user_id BIGINT NOT NULL,
                  agent_state_session_id VARCHAR(255) PRIMARY KEY,
                  conversation_id VARCHAR(64) NOT NULL
                ) ENGINE=InnoDB
                """);
        jdbc.execute("""
                CREATE TABLE IF NOT EXISTS afv_agent_state (
                  session_id VARCHAR(255) NOT NULL, state_key VARCHAR(255) NOT NULL,
                  item_index INT NOT NULL DEFAULT 0, state_data LONGTEXT NOT NULL,
                  PRIMARY KEY(session_id, state_key, item_index)
                ) ENGINE=InnoDB
                """);
    }

    @BeforeEach
    void registerOutlineBeforeAdmission() {
        jdbc.update("DELETE FROM afv_agent_state");
        jdbc.update("DELETE FROM afv_agent_run");
        jdbc.update("DELETE FROM afv_outline_agent_history_cleanup");
        jdbc.update("DELETE FROM afv_outline_agent_state_tombstone");
        jdbc.update("INSERT INTO afv_outline_agent_history_cleanup(conversation_id,user_id) VALUES('outline',42)");
        jdbc.update("INSERT INTO afv_agent_run VALUES('run','outline',42,?)", SLOT.sessionId());
    }

    @Test
    void ordinaryChatAndUnsealedOutlineKeepSdkUserScopedPhysicalKeys() {
        OutlineAgentStateWriteGuard guard = new OutlineAgentStateWriteGuard(dataSource);
        MysqlAgentStateStore sdk = sdkStore();
        StateStoreSlot chat = new StateStoreSlot("42", "afv:v2:chat:assistant");
        jdbc.update("INSERT INTO afv_agent_run VALUES('chat-run','chat',42,?)", chat.sessionId());
        guard.write(chat, () -> sdk.save(chat.userId(), chat.sessionId(), "agent_state", new TestState("chat")));
        guard.write(SLOT, () -> sdk.save(SLOT.userId(), SLOT.sessionId(), "agent_state", new TestState("outline")));
        assertThat(jdbc.queryForList("SELECT session_id FROM afv_agent_state ORDER BY session_id", String.class))
                .containsExactly("42:" + chat.sessionId(), "42:" + SLOT.sessionId());
    }

    @Test
    void cleanerWaitsForEarlierSdkSaveThenLateSingleAndListWritesAreSkipped() throws Exception {
        OutlineAgentStateWriteGuard guard = new OutlineAgentStateWriteGuard(dataSource);
        MysqlAgentStateStore sdk = sdkStore();
        CountDownLatch saveEntered = new CountDownLatch(1);
        CountDownLatch finishSave = new CountDownLatch(1);
        CountDownLatch sealAttempted = new CountDownLatch(1);
        try (var workers = Executors.newVirtualThreadPerTaskExecutor()) {
            var saving = workers.submit(() -> guard.write(SLOT, () -> {
                saveEntered.countDown();
                await(finishSave);
                sdk.save(SLOT.userId(), SLOT.sessionId(), "agent_state", new TestState("last"));
            }));
            assertThat(saveEntered.await(10, TimeUnit.SECONDS)).isTrue();
            var cleaning = workers.submit(() -> {
                sealAttempted.countDown();
                transaction().executeWithoutResult(ignored -> {
                    lockQueue();
                    jdbc.update("UPDATE afv_outline_agent_history_cleanup SET cleanup_started_at=NOW(3) WHERE conversation_id='outline'");
                });
                sdk.delete(SLOT.userId(), SLOT.sessionId());
            });
            assertThat(sealAttempted.await(10, TimeUnit.SECONDS)).isTrue();
            assertThatThrownBy(() -> cleaning.get(200, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            finishSave.countDown();
            saving.get(10, TimeUnit.SECONDS);
            cleaning.get(10, TimeUnit.SECONDS);
            guard.write(SLOT, () -> sdk.save(SLOT.userId(), SLOT.sessionId(), "agent_state", new TestState("late")));
            guard.write(SLOT, () -> sdk.save(SLOT.userId(), SLOT.sessionId(), "memory_messages", List.of(new TestState("late"))));
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM afv_agent_state", Long.class)).isZero();
        } finally {
            finishSave.countDown();
        }
    }

    @Test
    void saveWaitingBehindCleanerObservesCommittedSealWithoutRecreatingState() throws Exception {
        OutlineAgentStateWriteGuard guard = new OutlineAgentStateWriteGuard(dataSource);
        CountDownLatch sealLocked = new CountDownLatch(1);
        CountDownLatch commitSeal = new CountDownLatch(1);
        AtomicBoolean saved = new AtomicBoolean();
        try (var workers = Executors.newVirtualThreadPerTaskExecutor()) {
            var cleaning = workers.submit(() -> transaction().executeWithoutResult(ignored -> {
                lockQueue();
                jdbc.update("UPDATE afv_outline_agent_history_cleanup SET cleanup_started_at=NOW(3) WHERE conversation_id='outline'");
                sealLocked.countDown();
                await(commitSeal);
            }));
            assertThat(sealLocked.await(10, TimeUnit.SECONDS)).isTrue();
            var saving = workers.submit(() -> guard.write(SLOT, () -> saved.set(true)));
            assertThatThrownBy(() -> saving.get(200, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            commitSeal.countDown();
            cleaning.get(10, TimeUnit.SECONDS);
            saving.get(10, TimeUnit.SECONDS);
            assertThat(saved).isFalse();
        } finally {
            commitSeal.countDown();
        }
    }

    @Test
    void tombstoneBlocksLateWriteAfterProjectCleanupRemovesQueueRow() {
        OutlineAgentStateWriteGuard guard = new OutlineAgentStateWriteGuard(dataSource);
        MysqlAgentStateStore sdk = sdkStore();
        jdbc.update("INSERT INTO afv_outline_agent_state_tombstone(user_id,agent_state_session_id,conversation_id) VALUES(42,?, 'outline')",
                SLOT.sessionId());
        jdbc.update("DELETE FROM afv_outline_agent_history_cleanup WHERE conversation_id='outline'");

        guard.write(SLOT, () -> sdk.save(SLOT.userId(), SLOT.sessionId(), "agent_state", new TestState("late")));

        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM afv_agent_state", Long.class)).isZero();
    }

    private static void lockQueue() {
        jdbc.queryForList("SELECT conversation_id FROM afv_outline_agent_history_cleanup WHERE conversation_id='outline' FOR UPDATE");
    }

    private static TransactionTemplate transaction() {
        return new TransactionTemplate(new DataSourceTransactionManager(dataSource));
    }

    private static MysqlAgentStateStore sdkStore() {
        String database = jdbc.queryForObject("SELECT DATABASE()", String.class);
        return new MysqlAgentStateStore(dataSource, database, "afv_agent_state", false);
    }

    private static void await(CountDownLatch latch) {
        try {
            if (!latch.await(10, TimeUnit.SECONDS)) throw new IllegalStateException("fixture timed out");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("fixture interrupted", interrupted);
        }
    }

    private record TestState(String value) implements State { }
}
