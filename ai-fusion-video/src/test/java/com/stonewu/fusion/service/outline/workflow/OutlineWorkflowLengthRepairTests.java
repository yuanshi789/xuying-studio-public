package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.mapper.ai.AgentRunMapper;
import com.stonewu.fusion.service.ai.agentscope.AgentScopePipelineRunService;
import com.stonewu.fusion.service.ai.run.AgentRunQueryService;
import com.stonewu.fusion.service.ai.run.AgentRunReplayService;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;

import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineWorkflowLengthRepairTests {
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowModelRunner models = mock(OutlineWorkflowModelRunner.class);
    private final OutlineWorkflowLengthRepair repair = new OutlineWorkflowLengthRepair(models, mapper);
    private final JsonNode evidence = mapper.createObjectNode().put("fact", "本集已有且可回查的证据");

    @Test
    void countsUnicodeLettersAndNumbersPerCodePointWithoutCountingPunctuationOrWhitespace() {
        assertThat(OutlineWorkflowLengthRepair.count("甲A𝟘Ⅳ½，！ \n😀")).isEqualTo(5);
        assertThat(OutlineWorkflowLengthRepair.count("e\u0301")).isEqualTo(1);
    }

    @Test
    void acceptsBothToleranceEndpointsAndSkipsModelsForAlreadyValidDrafts() {
        ObjectNode minimum = draft(45, 180, 450);
        ObjectNode maximum = draft(55, 220, 550);
        assertThat(repair.repair(job(10), "original-7-v0", minimum, evidence)).isEqualTo(minimum).isNotSameAs(minimum);
        assertThat(repair.repair(job(10), "original-7-v0", maximum, evidence)).isEqualTo(maximum);
        assertThat(repair.repair(job(13), "original-7-v0", draft(50, 226, 500), evidence)).isNotNull();
        assertThat(repair.repair(job(18), "original-7-v0", draft(50, 200, 410), evidence)).isNotNull();
        verifyNoInteractions(models);
    }

    @Test
    void repairsOnlyRequestedBadFieldsAndPreservesAllOtherDataAndRawDraft() {
        ObjectNode raw = draft(50, 173, 445);
        JsonNode before = raw.deepCopy();
        ObjectNode response = response();
        response.withObject("fields").putArray("synopsis").add("修".repeat(185)).add("正".repeat(201));
        response.withObject("fields").putArray("content").add("证".repeat(449)).add("据".repeat(501));
        respond(response);

        JsonNode result = repair.repair(job(10), "original-7-v0", raw, evidence);

        assertThat(row(result).path("synopsis").asText()).isEqualTo("修".repeat(185));
        assertThat(row(result).path("content").asText()).isEqualTo("据".repeat(501));
        assertThat(row(result).path("summary")).isEqualTo(row(raw).path("summary"));
        assertThat(raw).isEqualTo(before);
        for (String key : List.of("kind", "title", "events", "characters", "notes")) assertThat(result.get(key)).isEqualTo(raw.get(key));
        assertThat(row(result).path("episode")).isEqualTo(row(raw).path("episode"));
        verify(models).run(any(), eq("original-7-v0-length-10-r0-1"), anyString(), eq(List.of()), any(), any());
    }

    @Test
    void validCandidateWinsEvenWhenInvalidCandidateAppearsFirst() {
        respond(candidates("summary", 44, 45));
        assertThat(row(repair.repair(job(10), "original-7-v0", draft(43, 200, 500), evidence))
                .path("summary").asText()).hasSize(45);
        verify(models, times(1)).run(any(), anyString(), anyString(), anyList(), any(), any());
    }

    @Test
    void overlongDraftUsesCompleteReplacementCandidateWithoutTruncatingTheOriginal() {
        ObjectNode raw = draft(70, 200, 500);
        respond(candidates("summary", 55, 50));
        JsonNode result = repair.repair(job(10), "original-7-v0", raw, evidence);
        assertThat(row(result).path("summary").asText()).isEqualTo("候".repeat(55));
        assertThat(row(raw).path("summary").asText()).isEqualTo("甲".repeat(70));
    }

    @Test
    void selectsCloserInvalidCandidateAndRechecksOnlyStillInvalidFieldsOnSecondRound() {
        ObjectNode first = response();
        first.withObject("fields").putArray("summary").add("甲".repeat(44)).add("甲".repeat(43));
        first.withObject("fields").putArray("content").add("乙".repeat(490)).add("乙".repeat(510));
        respond(first, candidates("summary", 50, 51));

        JsonNode result = repair.repair(job(10), "original-7-v0", draft(40, 200, 445), evidence);

        assertThat(row(result).path("summary").asText()).hasSize(50);
        assertThat(row(result).path("content").asText()).isEqualTo("乙".repeat(490));
        ArgumentCaptor<String> prompts = ArgumentCaptor.forClass(String.class);
        verify(models, times(2)).run(any(), anyString(), prompts.capture(), eq(List.of()), any(), any());
        assertThat(prompts.getAllValues().get(1)).contains("\"actualCount\":44");
        assertThat(prompts.getAllValues().get(1).split("currentDraft：", 2)[0]).doesNotContain("\"content\":[");
    }

    @Test
    void neverReplacesOriginalWithWorseCandidatesAndStopsAtTwoAttempts() {
        ObjectNode raw = draft(44, 200, 500);
        respond(candidates("summary", 40, 39), candidates("summary", 56, 60));

        JsonNode result = repair.repair(job(10), "original-7-v0", raw, evidence);

        assertThat(result).isEqualTo(raw);
        assertThat(OutlineWorkflowWorker.lengthWarnings(result, 10)).hasSize(1);
        verify(models, times(2)).run(any(), anyString(), anyString(), anyList(), any(), any());
    }

    @Test
    void retainsBestFactDraftAfterTwoRoundsWithoutClaimingSuccess() {
        respond(candidates("synopsis", 174, 175), candidates("synopsis", 178, 177));
        JsonNode result = repair.repair(job(10), "original-7-v0", draft(50, 173, 500), evidence);
        assertThat(row(result).path("synopsis").asText()).hasSize(178);
        assertThat(OutlineWorkflowWorker.lengthWarnings(result, 10)).hasSize(1);
        verify(models, times(2)).run(any(), anyString(), anyString(), anyList(), any(), any());
    }

    @Test
    void promptHasMachineCountsRangeExistingEvidenceAndReplacementConstraints() {
        respond(candidates("summary", 50, 51));
        ObjectNode raw = draft(44, 200, 500).put("kind", "replacement");
        repair.repair(job(10), "replacement-7-v0", raw, evidence);
        ArgumentCaptor<String> prompt = ArgumentCaptor.forClass(String.class);
        verify(models).run(any(), eq("replacement-7-v0-length-10-r0-1"), prompt.capture(), eq(List.of()), any(), any());
        assertThat(prompt.getValue()).contains("\"actualCount\":44", "\"minimum\":45", "\"maximum\":55", "\"target\":50",
                "本集已有且可回查的证据", "不能把新稿的人名", "未决结尾", "不添加新剧情", "actualCount", "currentDraft", "evidenceContext");
    }

    @Test
    void lengthRetryRevisionAndToleranceAreBothPartOfCheckpointIdentity() {
        OutlineJob job = job(0);
        ((ObjectNode) job.payload()).put("lengthRevision", 3);
        respond(candidates("summary", 50, 51));
        repair.repair(job, "original-7-v0", draft(49, 200, 500), evidence);
        verify(models).run(eq(job), eq("original-7-v0-length-0-r3-1"), anyString(), eq(List.of()), any(), any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"missingField", "extraField", "extraRoot", "wrongKind", "wrongEpisode", "fractionalEpisode",
            "stringEpisode", "overflowEpisode", "nonObjectFields", "oneCandidate", "threeCandidates", "blankCandidate", "numberCandidate"})
    void rejectsMalformedOrUnrequestedModelOutput(String flaw) {
        ObjectNode response = candidates("summary", 50, 51);
        switch (flaw) {
            case "missingField" -> response.withObject("fields").remove("summary");
            case "extraField" -> response.withObject("fields").putArray("content").add("不应修改").add("不应修改");
            case "extraRoot" -> response.putArray("notes");
            case "wrongKind" -> response.put("kind", "original");
            case "wrongEpisode" -> response.put("episode", 8);
            case "fractionalEpisode" -> response.put("episode", 7.5);
            case "stringEpisode" -> response.put("episode", "7");
            case "overflowEpisode" -> response.put("episode", 4_294_967_303L);
            case "nonObjectFields" -> response.putArray("fields");
            case "oneCandidate" -> response.withObject("fields").putArray("summary").add("甲");
            case "threeCandidates" -> response.withObject("fields").putArray("summary").add("甲").add("乙").add("丙");
            case "blankCandidate" -> response.withObject("fields").putArray("summary").add(" \n ").add("乙");
            case "numberCandidate" -> response.withObject("fields").putArray("summary").add(50).add("乙");
            default -> throw new AssertionError(flaw);
        }
        respond(response);
        ObjectNode raw = draft(44, 200, 500);
        JsonNode before = raw.deepCopy();
        assertThatThrownBy(() -> repair.repair(job(10), "original-7-v0", raw, evidence)).isInstanceOf(BusinessException.class);
        assertThat(raw).isEqualTo(before);
        verify(models, times(1)).run(any(), anyString(), anyString(), anyList(), any(), any());
    }

    @Test
    void persistedMergedCheckpointIsReusedWithoutAnotherModelRequestOrCandidateTransformation() {
        OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
        AgentScopePipelineRunService pipelines = mock(AgentScopePipelineRunService.class);
        AgentRunMapper runs = mock(AgentRunMapper.class);
        AgentRunQueryService queries = mock(AgentRunQueryService.class);
        AgentRunReplayService replay = mock(AgentRunReplayService.class);
        OutlineWorkflowModelRunner persisted = new OutlineWorkflowModelRunner(store, pipelines, runs, queries, replay, mapper, new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class)));
        ObjectNode corrected = draft(50, 200, 500);
        when(store.step("job", "original-7-v0-length-10-r0-1"))
                .thenReturn(new OutlineWorkflowStore.Step("saved", "completed", corrected));
        ObjectNode raw = draft(44, 200, 500);

        JsonNode result = new OutlineWorkflowLengthRepair(persisted, mapper).repair(job(10), "original-7-v0", raw, evidence);

        assertThat(result).isEqualTo(corrected).isNotSameAs(corrected);
        assertThat(row(raw).path("summary").asText()).hasSize(44);
        verifyNoInteractions(pipelines, runs, queries, replay);
    }

    @Test
    void rejectsWholeSeriesInputInsteadOfModifyingOnlyItsFirstEpisode() {
        ObjectNode raw = draft(44, 200, 500);
        raw.withArray("episodes").add(row(raw).deepCopy());
        assertThatThrownBy(() -> repair.repair(job(10), "original-7-v0", raw, evidence)).hasMessageContaining("只能处理一集");
        verifyNoInteractions(models);
    }

    private void respond(JsonNode... responses) {
        AtomicInteger index = new AtomicInteger();
        doAnswer(invocation -> {
            UnaryOperator<JsonNode> validator = invocation.getArgument(4);
            return validator.apply(responses[index.getAndIncrement()]);
        }).when(models).run(any(), anyString(), anyString(), anyList(), any(), any());
    }

    private ObjectNode response() {
        ObjectNode response = mapper.createObjectNode().put("kind", "length_repair").put("episode", 7);
        response.putObject("fields");
        return response;
    }

    private ObjectNode candidates(String field, int first, int second) {
        ObjectNode response = response();
        response.withObject("fields").putArray(field).add("候".repeat(first)).add("选".repeat(second));
        return response;
    }

    private JsonNode row(JsonNode result) { return result.path("episodes").get(0); }

    private ObjectNode draft(int summary, int synopsis, int content) {
        ObjectNode result = mapper.createObjectNode().put("kind", "original").put("title", "测试剧");
        result.putArray("episodes").addObject().put("episode", 7).put("summary", "甲".repeat(summary))
                .put("synopsis", "乙".repeat(synopsis)).put("content", "丙".repeat(content));
        result.putArray("events").addObject().put("id", 1).put("event", "只保留本集事件").put("episodes", "第7集");
        result.putArray("characters").addObject().put("id", 1).put("name", "小雅");
        result.putArray("notes").add("结尾尚未说明结果，不补造后续。");
        return result;
    }

    private OutlineJob job(int tolerance) {
        return new OutlineJob("job", 11, 7, "original", "running", "", null, null, 3L,
                mapper.createObjectNode().put("title", "测试剧").put("tolerancePercent", tolerance),
                null, null, null, "lease", LocalDateTime.now());
    }
}
