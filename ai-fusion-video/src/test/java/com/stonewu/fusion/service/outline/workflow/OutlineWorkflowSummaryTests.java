package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.project.ProjectService;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.sql.ResultSet;
import java.sql.Timestamp;
import java.time.LocalDateTime;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/** The dashboard must remain usable even when an immutable audit payload is large. */
class OutlineWorkflowSummaryTests {
    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final OutlineWorkflowStore store = new OutlineWorkflowStore(jdbc,
            new TransactionTemplate(mock(PlatformTransactionManager.class)), new ObjectMapper(),
            mock(ProjectService.class), mock(OutlineWorkflowFiles.class));

    @Test
    @SuppressWarnings("unchecked")
    void returnsSavedProgressAndReplacementFileWithoutTransferringEvidenceOrResults() throws Exception {
        ResultSet row = mock(ResultSet.class);
        when(row.getString("id")).thenReturn("job");
        when(row.getLong("project_id")).thenReturn(36L);
        when(row.getString("kind")).thenReturn("original");
        when(row.getString("status")).thenReturn("failed");
        when(row.getString("progress")).thenReturn("原文提取失败，可重试");
        when(row.getString("execution_engine")).thenReturn("codex-v1");
        when(row.getString("codex_model")).thenReturn("gpt-6.1-sol");
        when(row.getString("codex_effort")).thenReturn("ultra");
        when(row.getString("workflow_profile")).thenReturn("original-native-gemini-identity-flow-v1");
        when(row.getString("source_model")).thenReturn("gemini-3.1-pro-low");
        when(row.getString("pipeline_progress")).thenReturn("{\"generatedCount\":8,\"totalEpisodes\":10,\"elapsedSeconds\":120}");
        when(row.getString("execution_manifest")).thenReturn("{\"roles\":{\"videoReader\":{\"model\":\"gemini-3.1-pro-low\"}}}");
        when(row.getString("replacement_file")).thenReturn("{\"name\":\"真实替换表.xlsx\",\"url\":\"/rules.xlsx\"}");
        when(row.getString("first_started_at")).thenReturn("2026-10-10T01:00:00Z");
        when(row.getString("elapsed_before")).thenReturn("801.272");
        when(row.getString("created_at")).thenReturn("\"2026-10-10T00:00:00Z\"");
        when(row.getTimestamp("updated_at")).thenReturn(Timestamp.valueOf(LocalDateTime.of(2026,10,11,4,33)));
        when(jdbc.query(anyString(), any(RowMapper.class), eq("job"))).thenAnswer(call -> {
            String sql = call.getArgument(0);
            // No complete payload or nested proof is selected into the JVM.
            assertThat(sql).doesNotContain("SELECT *", "$.codexRuntimeUpgrades", "$.codexExecution.lastState.receipt", "result_json", "mapping_json");
            RowMapper<OutlineWorkflowStore.OutlineJobSummary> mapping = call.getArgument(1);
            return List.of(mapping.mapRow(row, 0));
        });
        OutlineWorkflowStore.OutlineJobSummary summary = store.summary("job");
        assertThat(summary.pipelineProgress().path("generatedCount").asInt()).isEqualTo(8);
        assertThat(summary.pipelineProgress().path("totalEpisodes").asInt()).isEqualTo(10);
        assertThat(summary.elapsedBefore().doubleValue()).isEqualTo(801.272);
        assertThat(summary.firstStartedAt()).isEqualTo("2026-10-10T01:00:00Z");
        assertThat(summary.executionEffort()).isEqualTo("ultra");
        assertThat(summary.replacementFile().path("name").asText()).isEqualTo("真实替换表.xlsx");
        verify(row, never()).getString("payload_json");
        verify(row, never()).getString("result_json");
    }

    @Test
    void missingJobRetains404InsteadOfReturningAnEmptySuccess() {
        when(jdbc.query(anyString(), any(RowMapper.class), eq("job"))).thenReturn(List.of());
        assertThatThrownBy(() -> store.summary("job")).isInstanceOf(BusinessException.class)
                .hasMessageContaining("大纲任务不存在");
    }

}
