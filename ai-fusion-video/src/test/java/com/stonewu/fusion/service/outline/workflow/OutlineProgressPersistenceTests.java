package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.project.ProjectService;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;
import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class OutlineProgressPersistenceTests {
    private final ObjectMapper mapper = new ObjectMapper();
    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final PlatformTransactionManager manager = mock(PlatformTransactionManager.class);
    private final OutlineWorkflowStore store = new OutlineWorkflowStore(jdbc, new TransactionTemplate(manager),
            mapper, mock(ProjectService.class), mock(OutlineWorkflowFiles.class));
    private final AtomicReference<String> progress = new AtomicReference<>();
    private final AtomicReference<JsonNode> saved = new AtomicReference<>();

    OutlineProgressPersistenceTests() {
        when(manager.getTransaction(any())).thenReturn(new SimpleTransactionStatus());
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET payload_json=?"), any(Object[].class)))
                .thenAnswer(call -> {
                    String value = call.getArgument(3);
                    assertThat(value.codePointCount(0, value.length())).isLessThanOrEqualTo(500);
                    progress.set(value); saved.set(mapper.readTree(call.getArgument(1, String.class))); return 1;
                });
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET progress=?"), anyString(), anyString(), anyString()))
                .thenAnswer(call -> { progress.set(call.getArgument(1)); return 1; });
    }
    @SuppressWarnings("unchecked")
    private OutlineJob current(String status, String previous) {
        OutlineJob job = new OutlineJob("job", 11, 7, "original", status, previous, null, null, 3L,
                mapper.createObjectNode(), null, null, null, "owner", LocalDateTime.now());
        when(jdbc.query(eq("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE"), any(RowMapper.class), eq("job")))
                .thenReturn(List.of(job));
        return job;
    }
    @Test void manyEpisodeFailuresPersistTerminalProofWithoutOverflowingProgress() {
        String error = "第40集视频读取接口返回 HTTP 502，上游暂时不可用；".repeat(80);
        ObjectNode execution = mapper.createObjectNode().put("runId", "original-run");
        execution.putObject("lastState").put("status", "failed").put("quiescent", true)
                .putArray("issues").addObject().put("code", "DESKTOP_BODY_INCOMPLETE").put("message", error);
        store.saveCodexState(current("running", "处理中"), execution, null, error);
        assertThat(progress.get()).hasSize(500).endsWith("…");
        assertThat(saved.get().path("codexExecution")).isEqualTo(execution);
    }
    @Test void ordinaryMessagesAndNullProgressPreserveExistingBehavior() {
        OutlineJob job = current("running", "已有进度");
        store.saveCodexState(job, mapper.createObjectNode(), null, null);
        assertThat(progress.get()).isEqualTo("已有进度");
        store.progress(job, "后台任务正在处理");
        assertThat(progress.get()).isEqualTo("后台任务正在处理");
    }
    @Test void supplementaryCharactersRemainWellFormedAtTheDatabaseBoundary() {
        String emoji = new String(Character.toChars(0x1F4D6));
        store.progress(current("running", ""), emoji.repeat(600));
        assertThat(progress.get().codePointCount(0, progress.get().length())).isEqualTo(500);
        assertThat(progress.get()).isEqualTo(emoji.repeat(499) + "…");
    }
    @Test void userStopStillRejectsLateTerminalWrite() {
        OutlineJob job = current("stopping", "正在停止");
        assertThatThrownBy(() -> store.saveCodexState(job, mapper.createObjectNode(), null, "故障".repeat(900)))
                .isInstanceOf(BusinessException.class).hasMessageContaining("执行权已变更");
        assertThat(saved.get()).isNull();
    }
}
