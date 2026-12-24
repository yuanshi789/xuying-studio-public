package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.service.project.ProjectService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.startsWith;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class OutlineCodexPreviewIdentityTests {
    @TempDir Path root;
    private final ObjectMapper mapper = new ObjectMapper();
    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final PlatformTransactionManager manager = mock(PlatformTransactionManager.class);
    private final OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
    private final OutlineWorkflowStore store = new OutlineWorkflowStore(jdbc, new TransactionTemplate(manager),
            mapper, mock(ProjectService.class), files);

    @BeforeEach
    void persistCheckpointsInTemporaryDirectory() {
        when(manager.getTransaction(any())).thenReturn(new SimpleTransactionStatus());
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET payload_json=?"), any(Object[].class))).thenReturn(1);
        when(files.path(anyString())).thenAnswer(call -> root.resolve((String) call.getArgument(0)));
        doAnswer(call -> {
            Path target = root.resolve((String) call.getArgument(0));
            Files.createDirectories(target.getParent());
            Files.writeString(target, ((JsonNode) call.getArgument(1)).toString());
            return null;
        }).when(files).writeJson(anyString(), any());
    }

    @Test
    void identicalBodyInNewRevisionGetsItsOwnIdentityAndPreservesHistoricalFile() throws Exception {
        ObjectNode preview = preview("已保存正文");
        OutlineJob current = current(1, "a", preview);
        Path historical = root.resolve(reference(0));
        Files.createDirectories(historical.getParent());
        Files.writeString(historical, "previous run remains unchanged");

        store.saveCodexState(current, execution("b"), preview, "保存分集稿");

        verify(files).writeJson(eq(reference(1)), any());
        JsonNode checkpoint = mapper.readTree(Files.readString(root.resolve(reference(1))));
        assertThat(checkpoint.path("identity").path("runId").asText()).isEqualTo("b".repeat(32));
        assertThat(checkpoint.path("result")).isEqualTo(preview);
        assertThat(Files.readString(historical)).isEqualTo("previous run remains unchanged");
    }

    @Test
    void unchangedBodyIsRegisteredWhenCurrentRunCheckpointIsMissing() throws Exception {
        ObjectNode preview = preview("已保存正文");
        OutlineJob current = current(1, "b", preview);

        store.saveCodexState(current, execution("b"), preview, "保存分集稿");

        verify(files).writeJson(eq(reference(1)), any());
        assertThat(mapper.readTree(Files.readString(root.resolve(reference(1))))
                .path("identity").path("runId").asText()).isEqualTo("b".repeat(32));
    }

    @Test
    void repeatedPreviewInSameRunDoesNotRewriteSavedCheckpoint() throws Exception {
        ObjectNode preview = preview("已保存正文");
        OutlineJob current = current(1, "b", preview);
        Path target = root.resolve(reference(1));
        Files.createDirectories(target.getParent());
        Files.writeString(target, "same run checkpoint");

        store.saveCodexState(current, execution("b"), preview, "其他集处理中");

        verify(files, never()).writeJson(anyString(), any());
        assertThat(Files.readString(target)).isEqualTo("same run checkpoint");
    }

    @Test
    void newRunInSameRevisionReplacesTheIdentityEvenWhenBodyIsUnchanged() throws Exception {
        ObjectNode preview = preview("已保存正文");
        OutlineJob current = current(1, "a", preview);
        Path target = root.resolve(reference(1));
        Files.createDirectories(target.getParent());
        Files.writeString(target, "stale run identity");

        store.saveCodexState(current, execution("b"), preview, "保存分集稿");

        verify(files).writeJson(eq(reference(1)), any());
        assertThat(mapper.readTree(Files.readString(target)).path("identity").path("runId").asText())
                .isEqualTo("b".repeat(32));
    }

    @Test
    void changedBodyIsSavedInTheSameRun() throws Exception {
        OutlineJob current = current(1, "b", preview("旧正文"));

        store.saveCodexState(current, execution("b"), preview("修订正文"), "保存修订稿");

        verify(files).writeJson(eq(reference(1)), any());
        assertThat(mapper.readTree(Files.readString(root.resolve(reference(1))))
                .path("result").path("episodes").get(0).path("content").asText()).isEqualTo("修订正文");
    }

    private OutlineJob current(int revision, String run, JsonNode result) {
        ObjectNode payload = mapper.createObjectNode().put("executionEngine", "codex-v1").put("codexRevision", revision);
        payload.set("codexExecution", execution(run));
        OutlineJob job = new OutlineJob("job", 11, 7, "original", "running", "", null, null, 3L,
                payload, result, null, null, "worker-fixture", LocalDateTime.now());
        when(jdbc.query(eq("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE"), anyJobMapper(), eq("job")))
                .thenReturn(List.of(job));
        return job;
    }

    private ObjectNode execution(String run) {
        ObjectNode execution = mapper.createObjectNode().put("runId", run.repeat(32));
        execution.putObject("request").put("inputFingerprint", "c".repeat(64));
        return execution;
    }

    private ObjectNode preview(String text) {
        ObjectNode result = mapper.createObjectNode().put("kind", "original").put("title", "测试剧");
        result.putArray("episodes").addObject().put("episode", 1).put("summary", text).put("synopsis", text).put("content", text);
        result.putArray("events"); result.putArray("characters"); result.putArray("notes");
        return result;
    }

    private String reference(int revision) {
        return "job/whole-episode-final-1-" + "c".repeat(64) + "-r" + revision + "-codex-preview.json";
    }

    @SuppressWarnings("unchecked")
    private static RowMapper<OutlineJob> anyJobMapper() { return any(RowMapper.class); }
}
