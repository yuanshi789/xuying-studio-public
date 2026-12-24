package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.controller.ai.vo.AiChatStreamRespVO;
import com.stonewu.fusion.controller.outline.vo.OutlineWorkbookRespVO;
import com.stonewu.fusion.mapper.ai.AgentRunMapper;
import com.stonewu.fusion.service.ai.agentscope.AgentScopePipelineRunService;
import com.stonewu.fusion.service.ai.run.AgentRunQueryService;
import com.stonewu.fusion.service.ai.run.AgentRunReplayService;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import com.stonewu.fusion.service.outline.OutlineVideoEvidenceProcessor;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient;
import com.stonewu.fusion.service.outline.OutlineSubtitleFrameProcessor;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.test.util.ReflectionTestUtils;
import reactor.core.publisher.Flux;

import java.time.LocalDateTime;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.AdditionalAnswers.returnsArgAt;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

/** 实际 Worker、修正器、ModelRunner 联测，模型传输在最外层替换，覆盖跨阶段缓存互操作。 */
class OutlineWorkflowRetryTests {
    private final ObjectMapper mapper = new ObjectMapper();

    @Test
    void reviewedReplacementReplaysWithoutRegenerationAndDoesNotTrustLegacyUnboundDrafts() throws Exception {
        OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
        OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
        AgentScopePipelineRunService pipelines = mock(AgentScopePipelineRunService.class);
        when(pipelines.configurationFingerprint(any(), eq(7L))).thenReturn("test-effective-configuration");
        when(pipelines.start(any(), eq(7L), eq("test-effective-configuration"))).thenAnswer(invocation ->
                pipelines.start(invocation.getArgument(0), invocation.getArgument(1, Long.class)));
        AgentRunQueryService queries = mock(AgentRunQueryService.class);
        AgentRunReplayService replay = mock(AgentRunReplayService.class);
        OutlinePipelineFixture fixture = new OutlinePipelineFixture(pipelines, queries, replay);
        OutlineWorkflowModelRunner models = new OutlineWorkflowModelRunner(store, pipelines, mock(AgentRunMapper.class),
                queries, replay, mapper, new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class)));
        OutlineWorkflowDocuments documents = new OutlineWorkflowDocuments();
        OutlineVideoEvidenceProcessor evidence = mock(OutlineVideoEvidenceProcessor.class);
        OutlineWorkbookProcessor workbooks = mock(OutlineWorkbookProcessor.class);
        MediaStorageService storage = mock(MediaStorageService.class);
        ProjectService projects = mock(ProjectService.class);
        OutlineWorkflowQuality quality = mock(OutlineWorkflowQuality.class);
        OutlineEvidenceParallelism parallelism = new OutlineEvidenceParallelism(1);
        OutlineWorkflowWorker worker = new OutlineWorkflowWorker(store, files, documents, models, parallelism,
                new OutlineWorkflowLengthRepair(models, mapper), evidence, workbooks, storage, projects, mapper, mock(OutlineWorkflowCancellation.class),
                new OutlineEpisodePipeline(mock(OutlineWorkflowCancellation.class)), quality, mock(OutlineSubtitleClient.class),
                mock(OutlineSubtitleFrameProcessor.class), mock(OutlineActionGapReview.class, returnsArgAt(2)), new OutlineEpisodeConcurrency(1));
        ReflectionTestUtils.setField(worker, "replacementWorkflow", new OutlineReplacementWorkflow(store, files, documents,
                models, workbooks, new OutlineReplacementQuality(models, documents, store)));
        try {
            ObjectNode raw = draft("replacement", "原", 173, 445);
            ObjectNode previous = draft("replacement", "保", 185, 448);
            JsonNode rawBefore = raw.deepCopy(), previousBefore = previous.deepCopy();
            ObjectNode payload = mapper.createObjectNode().put("title", "验收剧").put("tolerancePercent", 10)
                    .put("revision", 0).put("lengthRevision", 1).put("template", "template.xlsx")
                    .put("replacementPath", "replacement.xlsx");
            payload.putArray("expectedEpisodes").add(7);
            JsonNode mapping = mapping();
            OutlineJob job = new OutlineJob("job", 11, 7, "replacement", "running", "", null,
                    "source", 3L, payload, previous, mapping, null, "lease", LocalDateTime.now());
            when(projects.canAccessProject(11L, 7L)).thenReturn(true);
            when(store.get("job")).thenReturn(job);

            Map<String, OutlineWorkflowStore.Step> checkpoints = new HashMap<>();
            checkpoints.put("replacement-7-v0", new OutlineWorkflowStore.Step("raw", "completed", raw));
            checkpoints.put("consolidate-v0-length-r0", new OutlineWorkflowStore.Step("stale", "completed", previous));
            when(store.step(eq("job"), anyString())).thenAnswer(invocation -> checkpoints.get(invocation.getArgument(1, String.class)));
            doAnswer(invocation -> {
                String key = invocation.getArgument(1), conversation = invocation.getArgument(2), status = invocation.getArgument(3);
                JsonNode value = invocation.getArgument(4);
                checkpoints.put(key, new OutlineWorkflowStore.Step(conversation, status, value == null ? null : value.deepCopy()));
                return null;
            }).when(store).saveStep(eq(job), anyString(), anyString(), anyString(), any());

            OutlineJob source = new OutlineJob("source", 11, 7, "original", "completed", "", null,
                    null, 3L, mapper.createObjectNode(), draft("original", "旧", 200, 500), null, "/source.xlsx", null, LocalDateTime.now());
            when(store.get("source")).thenReturn(source);
            when(files.read("replacement.xlsx")).thenReturn(new byte[]{1});
            when(workbooks.parse(any())).thenReturn(List.of(new OutlineWorkbookRespVO.Sheet("替换表",
                    List.of(new OutlineWorkbookRespVO.Row(3, List.of("第7集", "已确认的新规则"))), List.of())));
            fixture.respond(request -> {
                String title = request.getTitle(), prompt = request.getMessage();
                ObjectNode response;
                if (title.contains("replacement-generate-")) {
                    // 旧稿没有来源/规则绑定凭证，必须重新生成，再独审当前稿。
                    response = draft("replacement", "新", 185, 448);
                } else if (title.contains("replacement-review-") || title.contains("replacement-final-review-")) {
                    response = OutlineReplacementReviewFixtures.fromPrompt(prompt);
                } else if (title.contains("replacement-repair-")) {
                    String fields = prompt.substring(prompt.indexOf("authorizedFields：\n"), prompt.indexOf("context：\n"));
                    assertThat(fields).contains("/episodes/0/content").doesNotContain("/synopsis", "/summary");
                    assertThat(prompt).contains("新".repeat(185), "448");
                    response = mapper.createObjectNode().put("kind", "replacement_quality_repair");
                    response.putArray("patches").addObject().put("field", "/episodes/0/content").put("value", "修".repeat(451));
                } else {
                    assertThat(title).contains("replacement-consolidate-");
                    assertThat(prompt).contains("新".repeat(185), "修".repeat(451));
                    response = mapper.createObjectNode().put("kind", "consolidation").put("title", "验收剧");
                    response.putArray("events"); response.putArray("characters"); response.putArray("notes");
                }
                return Flux.just(new AiChatStreamRespVO().setOutputType("CONTENT").setContent(response.toString()),
                        new AiChatStreamRespVO().setOutputType("DONE"));
            });
            when(files.read("template.xlsx")).thenReturn(new byte[]{2});
            when(workbooks.export(any(), any())).thenReturn(new byte[]{3});
            when(storage.storeBytes(any(), anyString(), eq("xlsx"))).thenReturn("/final.xlsx");

            worker.execute(job);
            // 同一新版本续跑：生成、独审、修订、复审、汇总、终审均重放真实检查点。
            worker.execute(job);

            ArgumentCaptor<JsonNode> saved = ArgumentCaptor.forClass(JsonNode.class);
            verify(store, times(2)).finish(eq(job), eq("completed"), isNull(), saved.capture(), eq(mapping), eq("/final.xlsx"));
            for (JsonNode result : saved.getAllValues()) {
                assertThat(row(result).path("synopsis").asText()).isEqualTo("新".repeat(185));
                assertThat(row(result).path("content").asText()).isEqualTo("修".repeat(451));
                assertThat(row(result).get("summary")).isEqualTo(row(raw).get("summary"));
                assertThat(OutlineReplacementQuality.passed(result, true)).isTrue();
                assertThat(result.path("replacementEpisodeReceipts")).hasSize(1);
                JsonNode certificate = result.path("replacementEpisodeReceipts").get(0);
                assertThat(certificate.path("receipt").path("passed").asBoolean()).isTrue();
                assertThat(certificate.path("draft").path("episodes").get(0).path("episode").asInt()).isEqualTo(7);
            }
            assertThat(saved.getAllValues().get(0)).isEqualTo(saved.getAllValues().get(1));
            verify(pipelines, times(6)).start(any(), eq(7L));
            verifyNoInteractions(evidence, quality);
            assertThat(raw).isEqualTo(rawBefore);
            assertThat(previous).isEqualTo(previousBefore);
            OutlineWorkflowStore.Step consolidated = checkpoints.entrySet().stream()
                    .filter(entry -> entry.getKey().startsWith("replacement-consolidate-"))
                    .map(Map.Entry::getValue).findFirst().orElseThrow();
            assertThat(consolidated.result().path("episodes")).isEqualTo(saved.getValue().path("episodes"));
        } finally { worker.close(); parallelism.close(); }
    }

    private ObjectNode draft(String kind, String letter, int synopsis, int content) {
        ObjectNode result = mapper.createObjectNode().put("kind", kind).put("title", "验收剧");
        result.putArray("episodes").addObject().put("episode", 7).put("summary", "简".repeat(48))
                .put("synopsis", letter.repeat(synopsis)).put("content", letter.repeat(content));
        result.putArray("events"); result.putArray("characters"); result.putArray("notes");
        return result;
    }

    private ObjectNode row(JsonNode result) { return (ObjectNode) result.path("episodes").get(0); }

    private JsonNode mapping() {
        ObjectNode result = mapper.createObjectNode().put("kind", "mapping");
        result.putArray("rows").addObject().put("sheetName", "替换表").put("rowNumber", 3)
                .put("type", "rule").put("confidence", "clear").put("reason", "第7集事件明确对应").putArray("episodes").add(7);
        result.putArray("notes");
        return result;
    }
}
