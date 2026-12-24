package com.stonewu.fusion.service.outline.workflow;

import com.stonewu.fusion.config.AgentScopeRuntimeProperties;
import com.stonewu.fusion.service.ai.agentscope.runtime.AgentRuntimeSchedulers;
import com.stonewu.fusion.service.ai.agentscope.state.AgentScopeStateStoreFactory;
import com.stonewu.fusion.service.ai.agentscope.state.AgentStatePreflight;
import com.stonewu.fusion.service.ai.agentscope.state.InMemoryStateStoreFailureGuard;
import com.stonewu.fusion.service.ai.run.OwnedExecutionRegistry;
import io.agentscope.core.state.AgentStateStore;
import io.agentscope.core.state.State;
import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfSystemProperty;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/** 仅连接显式提供的本机隔离测试库；每次建独立 schema，绝不清理已有数据库。 */
@EnabledIfSystemProperty(named = "history.mysql.url", matches = ".+")
class OutlineAgentHistoryCleanerMysqlTests {
    @Test
    void migratesAndCleansOnlyRetiredInternalHistoryWhileBlockingLateStateWrites() {
        String endpoint = System.getProperty("history.mysql.url");
        assertThat(endpoint).matches("jdbc:mysql://127\\.0\\.0\\.1:[0-9]+/");
        String schema = "history_cleanup_flyway_" + UUID.randomUUID().toString().replace("-", "").substring(0, 12);
        String username = System.getProperty("history.mysql.username", "root");
        String password = System.getProperty("history.mysql.password", "");
        JdbcTemplate admin = new JdbcTemplate(new DriverManagerDataSource(endpoint, username, password));
        admin.execute("CREATE DATABASE `" + schema + "` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci");
        DriverManagerDataSource dataSource = new DriverManagerDataSource(
                endpoint + schema + "?serverTimezone=UTC", username, password);
        Properties connectionProperties = new Properties();
        connectionProperties.setProperty("sessionVariables", "time_zone='+08:00'");
        dataSource.setConnectionProperties(connectionProperties);
        Flyway flyway = Flyway.configure().dataSource(dataSource).locations("classpath:db/migration").load();
        flyway.migrate();
        flyway.validate();
        JdbcTemplate jdbc = new JdbcTemplate(dataSource);
        InMemoryStateStoreFailureGuard failures = new InMemoryStateStoreFailureGuard();
        AgentStateStore states = new AgentScopeStateStoreFactory(failures)
                .createMysql(dataSource, schema, "afv_agent_state");
        AgentScopeRuntimeProperties properties = new AgentScopeRuntimeProperties();
        properties.setStateThreads(1);
        properties.setJournalThreads(1);
        properties.setModelThreads(1);
        properties.setToolThreads(1);
        try (AgentRuntimeSchedulers schedulers = new AgentRuntimeSchedulers(properties)) {
            OwnedExecutionRegistry executions = mock(OwnedExecutionRegistry.class);
            when(executions.snapshot()).thenReturn(List.of());
            OutlineAgentHistoryCleaner cleaner = new OutlineAgentHistoryCleaner(jdbc,
                    new TransactionTemplate(new DataSourceTransactionManager(dataSource)),
                    new AgentStatePreflight(states, failures, schedulers), executions);
            try {
                Fixture complete = insert(jdbc, states, "complete", "completed", "COMPLETED", true, true);
                Fixture superseded = insert(jdbc, states, "superseded", "running", "FAILED", true, true);
                jdbc.update("UPDATE afv_outline_step SET conversation_id='replacement' WHERE job_id=?", superseded.job());
                Fixture active = insert(jdbc, states, "active", "completed", "RUNNING", true, true);
                Fixture waiting = insert(jdbc, states, "waiting", "completed", "WAITING_EXTERNAL", true, true);
                Fixture incomplete = insert(jdbc, states, "incomplete", "running", "COMPLETED", true, true);
                Fixture unregistered = insert(jdbc, states, "legacy", "completed", "COMPLETED", false, false);
                Fixture unrequested = insert(jdbc, states, "new", "completed", "COMPLETED", true, false);
                Fixture projection = insert(jdbc, states, "projection", "completed", "COMPLETED", true, true);
                jdbc.update("UPDATE afv_agent_run SET projected_through_sequence=1,projection_completed_at=NULL WHERE run_id=?", projection.run());
                Fixture publisher = insert(jdbc, states, "publisher", "completed", "COMPLETED", true, true);
                jdbc.update("UPDATE afv_agent_event SET publish_status='CLAIMED',publish_claim_until=TIMESTAMPADD(MINUTE,5,UTC_TIMESTAMP(3)) WHERE run_id=?", publisher.run());
                List<Map<String, Object>> stepsBefore = jdbc.queryForList("SELECT * FROM afv_outline_step ORDER BY job_id");
                List<Map<String, Object>> jobsBefore = jdbc.queryForList("SELECT * FROM afv_outline_job ORDER BY id");
                List<Map<String, Object>> usageBefore = jdbc.queryForList("SELECT * FROM afv_agent_model_call_usage ORDER BY id");

                assertThat(cleaner.cleanBatch(20)).isEqualTo(2);
                for (Fixture fixture : List.of(complete, superseded)) {
                    assertThat(count(jdbc, "afv_agent_event", "run_id", fixture.run())).isZero();
                    assertThat(count(jdbc, "afv_agent_message", "conversation_id", fixture.conversation())).isZero();
                    assertThat(states.exists("7", fixture.session())).isFalse();
                    assertThat(jdbc.queryForObject("SELECT agent_definition_snapshot_json FROM afv_agent_run WHERE run_id=?",
                            String.class, fixture.run())).isEqualTo("{}");
                    assertThat(jdbc.queryForObject("SELECT terminal_sequence FROM afv_agent_run WHERE run_id=?",
                            Long.class, fixture.run())).isEqualTo(2L);
                    assertThat(jdbc.queryForObject("SELECT cleaned_at IS NOT NULL FROM afv_outline_agent_history_cleanup WHERE conversation_id=?",
                            Boolean.class, fixture.conversation())).isTrue();
                    // 两种 SDK save 重载在真正的 MySQL guard 下都不能复活已清理状态。
                    states.save("7", fixture.session(), "agent_state", new TestState("late write"));
                    states.save("7", fixture.session(), "memory_messages", List.of(new TestState("late list")));
                    assertThat(states.exists("7", fixture.session())).isFalse();
                }
                for (Fixture fixture : List.of(active, waiting, incomplete, unregistered, unrequested, projection, publisher)) {
                    assertThat(count(jdbc, "afv_agent_event", "run_id", fixture.run())).isEqualTo(2);
                    assertThat(count(jdbc, "afv_agent_message", "conversation_id", fixture.conversation())).isEqualTo(1);
                    assertThat(states.exists("7", fixture.session())).isTrue();
                }
                assertThat(jdbc.queryForList("SELECT * FROM afv_outline_step ORDER BY job_id")).isEqualTo(stepsBefore);
                assertThat(jdbc.queryForList("SELECT * FROM afv_outline_job ORDER BY id")).isEqualTo(jobsBefore);
                assertThat(jdbc.queryForList("SELECT * FROM afv_agent_model_call_usage ORDER BY id")).isEqualTo(usageBefore);
                assertThat(cleaner.cleanBatch(20)).isZero();
                flyway.validate();
            } finally {
                cleaner.close();
                states.close();
            }
        }
    }

    private Fixture insert(JdbcTemplate jdbc, AgentStateStore states, String prefix, String stepStatus,
            String runStatus, boolean registered, boolean requested) {
        String id = UUID.randomUUID().toString().replace("-", "");
        Fixture fixture = new Fixture(id, prefix + id, "run" + id, "session" + id);
        jdbc.update("""
                INSERT INTO afv_outline_job(id,project_id,user_id,kind,status,payload_json,result_json,file_url)
                VALUES (?,1,7,'original','running','{}','{"outline":"正式稿"}','/files/outline.xlsx')
                """, fixture.job());
        jdbc.update("""
                INSERT INTO afv_outline_step(job_id,step_key,conversation_id,status,result_json)
                VALUES (?,'stage',?,?,?)
                """, fixture.job(), fixture.conversation(), stepStatus,
                "completed".equals(stepStatus) ? "{\"checkpoint\":\"validated\"}" : null);
        jdbc.update("""
                INSERT INTO afv_agent_conversation(conversation_id,user_id,title,message_count,status)
                VALUES (?,7,'内部阶段',1,'closed')
                """, fixture.conversation());
        jdbc.update("""
                INSERT INTO afv_agent_run(run_id,conversation_id,user_id,kernel_fingerprint,agent_definition_snapshot_json,
                    agent_state_session_id,status,next_sequence,terminal_sequence,terminal_output_type,
                    deadline_at,started_at,finished_at,projected_through_sequence,projection_completed_at)
                VALUES (?,?,7,'fingerprint','{"largePrompt":"temporary"}',?,?,3,2,'DONE',
                    TIMESTAMPADD(HOUR,1,UTC_TIMESTAMP(3)),UTC_TIMESTAMP(3),UTC_TIMESTAMP(3),2,UTC_TIMESTAMP(3))
                """, fixture.run(), fixture.conversation(), fixture.session(), runStatus);
        for (int sequence = 1; sequence <= 2; sequence++) jdbc.update("""
                INSERT INTO afv_agent_event(run_id,sequence_no,raw_event_type,output_type,payload_json,
                    publish_required,publish_status) VALUES (?,?,'TEXT',?,'{"content":"temporary"}',1,'PENDING')
                """, fixture.run(), sequence, sequence == 1 ? "CONTENT" : "DONE");
        jdbc.update("""
                INSERT INTO afv_agent_message(conversation_id,role,content,message_order,run_id)
                VALUES (?,'assistant','temporary',1,?)
                """, fixture.conversation(), fixture.run());
        jdbc.update("""
                INSERT INTO afv_agent_model_call_usage(run_id,model_call_id,provider,model_code,status,
                    input_tokens,output_tokens,settlement_status,started_at)
                VALUES (?,'call','provider','model','COMPLETED',10,20,'PENDING',UTC_TIMESTAMP(3))
                """, fixture.run());
        if (registered) jdbc.update("""
                INSERT INTO afv_outline_agent_history_cleanup(conversation_id,job_id,step_key,user_id,requested_at,next_attempt_at)
                VALUES (?,?,'stage',7,IF(?,UTC_TIMESTAMP(3),NULL),UTC_TIMESTAMP(3))
                """, fixture.conversation(), fixture.job(), requested);
        states.save("7", fixture.session(), "agent_state", new TestState("temporary state"));
        assertThat(states.exists("7", fixture.session())).isTrue();
        return fixture;
    }

    private long count(JdbcTemplate jdbc, String table, String key, String value) {
        return jdbc.queryForObject("SELECT COUNT(*) FROM " + table + " WHERE " + key + "=?", Long.class, value);
    }

    private record Fixture(String job, String conversation, String run, String session) { }
    public record TestState(String value) implements State { }
}
