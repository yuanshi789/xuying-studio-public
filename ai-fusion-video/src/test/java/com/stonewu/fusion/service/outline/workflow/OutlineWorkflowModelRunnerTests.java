package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.config.AgentScopeV2Properties;
import com.stonewu.fusion.config.ai.AiAgentRegistry;
import com.stonewu.fusion.controller.ai.vo.AiChatReqVO;
import com.stonewu.fusion.controller.ai.vo.AiChatStreamRespVO;
import com.stonewu.fusion.entity.ai.AgentRun;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.mapper.ai.AgentRunMapper;
import com.stonewu.fusion.service.ai.agentscope.AgentScopePipelineRunService;
import com.stonewu.fusion.service.ai.AiAgentService;
import com.stonewu.fusion.service.ai.AiToolConfigService;
import com.stonewu.fusion.service.ai.agentscope.AgentScopeModelFactory;
import com.stonewu.fusion.service.ai.agentscope.kernel.AgentKernelSpecFactory;
import com.stonewu.fusion.service.ai.agentscope.mcp.AgentScopeMcpRegistry;
import com.stonewu.fusion.service.ai.run.AgentRunQueryService;
import com.stonewu.fusion.service.ai.run.AgentRunReplayService;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import com.stonewu.fusion.service.ai.run.model.CommittedAgentEvent;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

import java.time.LocalDateTime;
import java.nio.charset.StandardCharsets;
import java.sql.SQLException;
import java.io.IOException;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.Mockito.inOrder;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doCallRealMethod;
import static org.mockito.Mockito.doNothing;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.spy;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineWorkflowModelRunnerTests {
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final AgentScopePipelineRunService pipelines = mock(AgentScopePipelineRunService.class);
    private final AgentRunMapper runs = mock(AgentRunMapper.class);
    private final AgentRunQueryService queries = mock(AgentRunQueryService.class);
    private final AgentRunReplayService replay = mock(AgentRunReplayService.class);
    private final OutlineWorkflowModelRunner runner = spy(new OutlineWorkflowModelRunner(store, pipelines, runs, queries, replay, mapper, new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class))));
    private final OutlinePipelineFixture fixture = new OutlinePipelineFixture(pipelines, queries, replay);
    private final OutlineJob job = new OutlineJob("job", 11, 7, "original", "running", "", null,
            null, 3L, mapper.createObjectNode().put("title", "测试剧"), null, null, null, "lease", LocalDateTime.now());

    @BeforeEach
    void skipRealBackoffForStageTests() {
        doNothing().when(runner).pauseBeforeRetry(any(), anyInt());
    }

    @ParameterizedTest
    @ValueSource(strings = {"project-video-extract-1-hash", "quality-1-hash", "narrative-quality-1-hash"})
    void frameWriterAndReviewRequestsUseBound32ImageAdmission(String key) {
        ((ObjectNode) job.payload()).put("executionEngine", OutlineProjectVideoExtraction.ENGINE)
                .put("projectVideoVersion", OutlineProjectVideoExtraction.FRAME_VERSION);
        var inputs = OutlineProjectVideoExtractionTests.images(32);
        runner.bindConfiguration(job, "frame-config");
        when(pipelines.configurationFingerprint(any(), eq(7L))).thenReturn("frame-config");
        fixture.respond(Flux.just(event("CONTENT", "{\"kind\":\"fixture\"}"), event("DONE", null)));
        when(pipelines.startOutlineWholeEpisode(any(), eq(7L), eq("frame-config"))).thenAnswer(invocation ->
                pipelines.start(invocation.getArgument(0, AiChatReqVO.class), 7L));
        try {
            assertThat(runner.run(job, key, "prompt", inputs, UnaryOperator.identity()).path("kind").asText())
                    .isEqualTo("fixture");
        } finally {
            runner.releaseConfiguration(job, "frame-config");
        }
        ArgumentCaptor<AiChatReqVO> request = ArgumentCaptor.forClass(AiChatReqVO.class);
        verify(pipelines).startOutlineWholeEpisode(request.capture(), eq(7L), eq("frame-config"));
        assertThat(request.getValue().getMultimodalInputs()).containsExactlyElementsOf(inputs);
        verify(pipelines, never()).start(any(), eq(7L), anyString());
    }

    @Test
    void fingerprintUsesTheSameModelAndFixedSkillsAsActualOutlineRequests() {
        when(pipelines.configurationFingerprint(any(), eq(7L))).thenReturn("effective-config");
        assertThat(runner.configurationFingerprint(job)).isEqualTo("effective-config");
        ArgumentCaptor<AiChatReqVO> request = ArgumentCaptor.forClass(AiChatReqVO.class);
        verify(pipelines).configurationFingerprint(request.capture(), eq(7L));
        assertThat(request.getValue().getModelId()).isEqualTo(3L);
        assertThat(request.getValue().getProjectId()).isEqualTo(11L);
        assertThat(request.getValue().getEnabledSkills()).containsExactly("video-outline-workflow", "video-outline-extract");
        assertThat(request.getValue().getAgentType()).isEqualTo("video_outline");
        assertThat(request.getValue().getCategory()).isEqualTo("outline-workflow");
        verifyNoInteractions(store, runs, queries, replay);
    }

    @Test
    void changedConfigurationCannotReadOldStageCacheAndScopeCanBeReleasedForTheNextExecution() {
        runner.bindConfiguration(job, "config-a");
        when(pipelines.configurationFingerprint(any(), eq(7L))).thenReturn("config-b");
        assertThatThrownBy(() -> runner.run(job, "original-1-config-a", "unused", List.of(), value -> value))
                .hasMessageContaining("配置已变更");
        verify(store, never()).step(anyString(), anyString());
        runner.releaseConfiguration(job, "config-a");
        ObjectNode cached = mapper.createObjectNode().put("kind", "original");
        when(store.step("job", "ordinary-step")).thenReturn(new OutlineWorkflowStore.Step("prior", "completed", cached));
        assertThat(runner.run(job, "ordinary-step", "unused", List.of(), value -> value)).isEqualTo(cached);
    }

    @Test
    void boundFingerprintIsPassedToActualAdmissionAndCheckedBeforePersistingModelOutput() {
        runner.bindConfiguration(job, "config-a");
        when(pipelines.configurationFingerprint(any(), eq(7L))).thenReturn("config-a");
        fixture.respond(Flux.defer(() -> {
            when(pipelines.configurationFingerprint(any(), eq(7L))).thenReturn("config-b");
            return Flux.just(event("CONTENT", "{\"kind\":\"original\"}"), event("DONE", null));
        }));
        when(pipelines.start(any(), eq(7L), eq("config-a"))).thenAnswer(invocation ->
                pipelines.start(invocation.getArgument(0, AiChatReqVO.class), 7L));
        try {
            assertThatThrownBy(() -> runner.run(job, "original-1-config-a", "处理材料", List.of(), value -> value))
                    .hasMessageContaining("配置已变更");
            verify(pipelines).start(any(), eq(7L), eq("config-a"));
            verify(store, never()).saveStep(eq(job), anyString(), anyString(), eq("completed"), any());
        } finally { runner.releaseConfiguration(job, "config-a"); }
    }

    @Test
    void completedCheckpointReturnsAnIndependentValidatedResultWithoutTransformingTwice() {
        ObjectNode stored = mapper.createObjectNode().put("kind", "original");
        when(store.step("job", "consolidate-v0")).thenReturn(new OutlineWorkflowStore.Step("prior", "completed", stored));
        JsonNode result = runner.run(job, "consolidate-v0", "unused", List.of(), value -> {
            throw new AssertionError("A normalized consolidation checkpoint must not be treated as raw model output");
        }, saved -> {
            assertThat(saved.path("kind").asText()).isEqualTo("original");
            return saved;
        });
        assertThat(result).isEqualTo(stored).isNotSameAs(stored);
        ((ObjectNode) result).put("title", "changed");
        assertThat(stored.has("title")).isFalse();
        verifyNoInteractions(pipelines, runs, queries, replay);
    }

    @Test
    void completedCheckpointMustPassTheCurrentValidatorWithoutStartingAnotherRun() {
        ObjectNode legacy = mapper.createObjectNode().put("kind", "evidence");
        when(store.step("job", "evidence-1-1")).thenReturn(new OutlineWorkflowStore.Step("prior", "completed", legacy));

        assertThatThrownBy(() -> runner.run(job, "evidence-1-1", "unused", List.of(), saved -> {
            throw new BusinessException(502, "旧事实缺少回顾分类");
        })).isInstanceOf(BusinessException.class).hasMessageContaining("回顾分类");

        verifyNoInteractions(pipelines, runs, queries, replay);
        verify(store, never()).saveStep(any(), anyString(), anyString(), anyString(), any());
    }

    @Test
    void ignoresChildOutputAndChildDoneWhilePersistingConversationBeforeLaunching() {
        fixture.respond(Flux.just(
                event("CONTENT", "unrelated child output").setParentToolCallId("child"),
                event("DONE", null).setParentToolCallId("child"),
                event("CONTENT", "{\"kind\":"), event("CONTENT", "\"evidence\"}"), event("DONE", null)));
        JsonNode result = runner.run(job, "evidence-1-1", "prompt", List.of(), UnaryOperator.identity());
        assertThat(result.path("kind").asText()).isEqualTo("evidence");
        var order = inOrder(store, pipelines);
        ArgumentCaptor<String> conversation = ArgumentCaptor.forClass(String.class);
        order.verify(store).saveStep(eq(job), eq("evidence-1-1"), conversation.capture(), eq("running"), isNull());
        ArgumentCaptor<AiChatReqVO> request = ArgumentCaptor.forClass(AiChatReqVO.class);
        order.verify(pipelines).start(request.capture(), eq(7L));
        assertThat(request.getValue().getConversationId()).isEqualTo(conversation.getValue());
        assertThat(request.getValue().getProjectId()).isEqualTo(11L);
        assertThat(request.getValue().getModelId()).isEqualTo(3L);
        assertThat(request.getValue().getEnabledMcpTools()).isNull();
        verify(store).saveStep(job, "evidence-1-1", conversation.getValue(), "completed", result);
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void sdkRetryReplacesTheTruncatedReplyForFreshAndDurableRuns(boolean durableReplay) {
        Flux<AiChatStreamRespVO> events = Flux.just(
                event("CONTENT", "{\"kind\":\"truncated").setReplyId("attempt-1"),
                event("CONTENT", "{\"kind\":").setReplyId("attempt-2").setBlockId("block-1"),
                event("CONTENT", "unrelated child text").setReplyId("child-reply").setParentToolCallId("child"),
                event("DONE", null).setReplyId("child-reply").setParentToolCallId("child"),
                event("CONTENT", "\"consolidation\"}").setReplyId("attempt-2").setBlockId("block-2"),
                event("DONE", null));
        if (durableReplay) {
            AgentRun completed = run("COMPLETED");
            when(store.step("job", "consolidate-v0"))
                    .thenReturn(new OutlineWorkflowStore.Step("existing", "running", null));
            when(runs.selectAuthorizedPreferredRootByConversation("existing", 7L)).thenReturn(completed);
            when(queries.requireAuthorizedRun("run-1", 7L)).thenReturn(Mono.just(completed));
            when(replay.replayThenLive("run-1", 0)).thenReturn(events.map(value -> {
                CommittedAgentEvent committed = mock(CommittedAgentEvent.class);
                when(queries.project(completed, committed)).thenReturn(Mono.just(value));
                return committed;
            }));
        } else {
            fixture.respond(events);
        }

        JsonNode result = runner.run(job, "consolidate-v0", "prompt", List.of(), UnaryOperator.identity());

        assertThat(result.path("kind").asText()).isEqualTo("consolidation");
        verify(store).saveStep(eq(job), eq("consolidate-v0"), anyString(), eq("completed"), eq(result));
        if (durableReplay) verifyNoInteractions(pipelines);
    }

    @Test
    void replyWithoutIdentityDoesNotInventANewAttemptBetweenKnownChunks() {
        fixture.respond(Flux.just(
                event("CONTENT", "{\"kind\":").setReplyId("attempt-1"),
                event("CONTENT", "\"original\""),
                event("CONTENT", "}").setReplyId("attempt-1"), event("DONE", null)));

        assertThat(runner.run(job, "original-1-v0", "prompt", List.of(), UnaryOperator.identity())
                .path("kind").asText()).isEqualTo("original");
    }

    @ParameterizedTest
    @ValueSource(strings = {"{\"kind\":", "{\"kind\":\"new\"} {\"extra\":true}"})
    void invalidFinalReplyNeverFallsBackToAnEarlierValidReply(String finalReply) {
        fixture.respond(Flux.just(
                event("CONTENT", "{\"kind\":\"old\"}").setReplyId("attempt-1"),
                event("CONTENT", finalReply).setReplyId("attempt-2"), event("DONE", null)));

        assertThatThrownBy(() -> runner.run(job, "original-1-v0", "prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("无效JSON");

        verify(store, never()).saveStep(eq(job), anyString(), anyString(), eq("completed"), any());
        verify(store, times(3)).saveStep(eq(job), eq("original-1-v0"), anyString(), eq("failed"), isNull());
    }

    @Test
    void explicitNewReplyWithoutContentDoesNotReuseTheEarlierValidReply() {
        fixture.respond(Flux.just(
                event("CONTENT", "{\"kind\":\"old\"}").setReplyId("attempt-1"),
                event("REASONING", null).setReplyId("attempt-2").setReasoningContent("new attempt"),
                event("DONE", null)));

        assertThatThrownBy(() -> runner.run(job, "original-1-v0", "prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("完整结果");

        verify(store, never()).saveStep(eq(job), anyString(), anyString(), eq("completed"), any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"ERROR", "CANCELLED"})
    void terminalFailureOfTheLastReplyCannotReuseAnEarlierCompleteJson(String terminalType) {
        fixture.respond(Flux.just(
                event("CONTENT", "{\"kind\":\"old\"}").setReplyId("attempt-1"),
                event("CONTENT", "{\"kind\":\"new\"}").setReplyId("attempt-2"),
                event(terminalType, null)));

        assertThatThrownBy(() -> runner.run(job, "original-1-v0", "prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("未完成");

        verify(store, never()).saveStep(eq(job), anyString(), anyString(), eq("completed"), any());
    }

    @Test
    void generatedRequestBuildsTheRealToolDisabledKernelWithoutRequestingMcpTools() {
        AiAgentRegistry registry = new AiAgentRegistry();
        AgentScopeModelFactory modelFactory = mock(AgentScopeModelFactory.class);
        AiModel model = AiModel.builder().id(3L).name("fixture").code("fixture")
                .modelProtocol("openai").status(1).config("{}").build();
        when(modelFactory.modelConfigFingerprint(model)).thenReturn("a".repeat(64));
        AgentKernelSpecFactory factory = new AgentKernelSpecFactory(new AiAgentService(registry),
                new AiToolConfigService(List.of(), registry), modelFactory, new AgentScopeV2Properties(),
                mapper, mock(AgentScopeMcpRegistry.class));
        fixture.respond(request -> {
            var kernel = factory.createRoot(request, model, "test outline system prompt", 7L);
            assertThat(kernel.toolWhitelist()).isEmpty();
            assertThat(kernel.toolManifest()).isEmpty();
            assertThat(kernel.agentDefinitionStableKey()).isEqualTo("video_outline");
            return Flux.just(event("CONTENT", "{\"kind\":\"evidence\"}"), event("DONE", null));
        });
        assertThat(runner.run(job, "evidence-1-1", "prompt", List.of(), UnaryOperator.identity())
                .path("kind").asText()).isEqualTo("evidence");
    }

    @ParameterizedTest
    @CsvSource({
            "original,evidence-1-1,video-outline-extract",
            "original,original-1-v0,video-outline-extract",
            "original,original-1-v0-length-10-r0-1,video-outline-extract",
            "original,consolidate-v0,video-outline-extract",
            "replacement,mapping,video-outline-replace",
            "replacement,replacement-3-v0,video-outline-replace",
            "replacement,replacement-3-v0-length-10-r0-1,video-outline-replace",
            "replacement,consolidate-v0,video-outline-replace"
    })
    void activatesOnlyTheTaskSkillAcrossEveryStage(String kind, String step, String expectedSkill) {
        OutlineJob current = new OutlineJob(job.id(), job.projectId(), job.userId(), kind, job.status(),
                job.progress(), job.error(), job.sourceJobId(), job.modelId(), job.payload(), job.result(),
                job.mapping(), job.fileUrl(), job.workerToken(), job.updatedAt());
        fixture.respond(Flux.just(
                event("CONTENT", "{\"kind\":\"fixture\"}"), event("DONE", null)));

        runner.run(current, step, "prompt", List.of(), UnaryOperator.identity());

        ArgumentCaptor<AiChatReqVO> request = ArgumentCaptor.forClass(AiChatReqVO.class);
        verify(pipelines).start(request.capture(), eq(7L));
        assertThat(request.getValue().getEnabledSkills()).containsExactly("video-outline-workflow", expectedSkill);
    }

    @Test
    void activeInterruptedStreamKeepsConversationForReplayAndDoesNotLaunchAnotherRun() {
        AgentRun active = run("RUNNING");
        when(store.step("job", "original-1-v0")).thenReturn(new OutlineWorkflowStore.Step("existing", "running", null));
        when(runs.selectAuthorizedPreferredRootByConversation("existing", 7L)).thenReturn(active);
        when(queries.requireAuthorizedRun("run-1", 7L)).thenReturn(Mono.just(active));
        CommittedAgentEvent partial = mock(CommittedAgentEvent.class);
        when(replay.replayThenLive("run-1", 0)).thenReturn(Flux.just(partial));
        when(queries.project(active, partial)).thenReturn(Mono.just(event("CONTENT", "{\"kind\":")));
        assertThatThrownBy(() -> runner.run(job, "original-1-v0", "prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("完整结果");
        verify(store, never()).saveStep(eq(job), anyString(), anyString(), eq("failed"), any());
        verifyNoInteractions(pipelines);
    }

    @Test
    void completedDurableRunIsReplayedWhenTheWorkflowCheckpointWasInterrupted() {
        AgentRun completed = run("COMPLETED");
        when(store.step("job", "original-1-v0")).thenReturn(new OutlineWorkflowStore.Step("existing", "running", null));
        when(runs.selectAuthorizedPreferredRootByConversation("existing", 7L)).thenReturn(completed);
        when(queries.requireAuthorizedRun("run-1", 7L)).thenReturn(Mono.just(completed));
        CommittedAgentEvent content = mock(CommittedAgentEvent.class), done = mock(CommittedAgentEvent.class);
        when(replay.replayThenLive("run-1", 0)).thenReturn(Flux.just(content, done));
        when(queries.project(completed, content)).thenReturn(Mono.just(event("CONTENT", "{\"kind\":\"original\"}")));
        when(queries.project(completed, done)).thenReturn(Mono.just(event("DONE", null)));
        JsonNode result = runner.run(job, "original-1-v0", "prompt", List.of(), UnaryOperator.identity());
        assertThat(result.path("kind").asText()).isEqualTo("original");
        verify(store).saveStep(job, "original-1-v0", "existing", "completed", result);
        verifyNoInteractions(pipelines);
    }

    @ParameterizedTest
    @ValueSource(strings = {"FAILED", "CANCELLED"})
    void interruptedCheckpointWithTerminalFailedRunRetriesOnlyThatStage(String status) {
        when(store.step("job", "evidence-2-3")).thenReturn(new OutlineWorkflowStore.Step("existing", "running", null));
        when(runs.selectAuthorizedPreferredRootByConversation("existing", 7L)).thenReturn(run(status));
        fixture.respond(Flux.just(
                event("CONTENT", "{\"kind\":\"evidence\"}"), event("DONE", null)));
        assertThat(runner.run(job, "evidence-2-3", "prompt", List.of(), UnaryOperator.identity())
                .path("kind").asText()).isEqualTo("evidence");
        ArgumentCaptor<AiChatReqVO> request = ArgumentCaptor.forClass(AiChatReqVO.class);
        verify(pipelines).start(request.capture(), eq(7L));
        assertThat(request.getValue().getConversationId()).isNotEqualTo("existing");
        assertThat(request.getValue().getModelId()).isEqualTo(3L);
        verify(store).saveStep(eq(job), eq("evidence-2-3"), eq(request.getValue().getConversationId()), eq("completed"), any());
    }

    @Test
    void shutdownBetweenDurableCompletionAndReadingTheResultPreservesTheConversationForReplay() {
        AgentRun completed = run("COMPLETED");
        when(store.step("job", "original-1-v0")).thenReturn(new OutlineWorkflowStore.Step("existing", "running", null));
        when(runs.selectAuthorizedPreferredRootByConversation("existing", 7L)).thenReturn(completed);
        when(queries.requireAuthorizedRun("run-1", 7L)).thenReturn(Mono.just(completed));
        when(replay.replayThenLive("run-1", 0)).thenReturn(Flux.error(new InterruptedException("maintenance")));

        assertThatThrownBy(() -> runner.run(job, "original-1-v0", "prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("执行失败");

        verify(store, never()).saveStep(eq(job), anyString(), anyString(), eq("failed"), any());
        verifyNoInteractions(pipelines);
    }

    @Test
    void invalidCompletedDurableOutputRetriesWithAFreshConversationInsteadOfReplayingBadContentForever() {
        AgentRun completed = run("COMPLETED");
        AtomicReference<OutlineWorkflowStore.Step> step = new AtomicReference<>(new OutlineWorkflowStore.Step("existing", "running", null));
        when(store.step("job", "original-1-v0")).thenAnswer(ignored -> step.get());
        doAnswer(invocation -> {
            step.set(new OutlineWorkflowStore.Step(invocation.getArgument(2), invocation.getArgument(3), invocation.getArgument(4)));
            return null;
        }).when(store).saveStep(eq(job), eq("original-1-v0"), anyString(), anyString(), any());
        when(runs.selectAuthorizedPreferredRootByConversation("existing", 7L)).thenReturn(completed);
        when(queries.requireAuthorizedRun("run-1", 7L)).thenReturn(Mono.just(completed));
        CommittedAgentEvent content = mock(CommittedAgentEvent.class), done = mock(CommittedAgentEvent.class);
        when(replay.replayThenLive("run-1", 0)).thenReturn(Flux.just(content, done));
        when(queries.project(completed, content)).thenReturn(Mono.just(event("CONTENT", "invalid json")));
        when(queries.project(completed, done)).thenReturn(Mono.just(event("DONE", null)));

        fixture.respond(Flux.just(event("CONTENT", "{\"kind\":\"original\"}"), event("DONE", null)));

        assertThat(runner.run(job, "original-1-v0", "prompt", List.of(), UnaryOperator.identity())
                .path("kind").asText()).isEqualTo("original");

        verify(store).saveStep(job, "original-1-v0", "existing", "failed", null);
        verify(replay).replayThenLive("run-1", 0);
        ArgumentCaptor<AiChatReqVO> request = ArgumentCaptor.forClass(AiChatReqVO.class);
        verify(pipelines).start(request.capture(), eq(7L));
        assertThat(request.getValue().getConversationId()).isNotEqualTo("existing");
    }

    @Test
    void rejectsTrailingJsonAndMarksTheTerminalAttemptFailed() {
        fixture.respond(Flux.just(
                event("CONTENT", "{\"kind\":\"original\"} {\"other\":true}"), event("DONE", null)));
        assertThatThrownBy(() -> runner.run(job, "original-1-v0", "prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("无效JSON");
        verify(store, times(3)).saveStep(eq(job), eq("original-1-v0"), anyString(), eq("failed"), isNull());
    }

    @Test
    void malformedQualityPatchReceivesFormatFeedbackWithoutAcceptingItsValidPrefix() {
        String malformed = "{\"kind\":\"quality_repair\",\"episode\":4,\"fields\":{\"content\":\"原事实\"},\"events\":[]},\"notes\":[]}";
        String corrected = "{\"kind\":\"quality_repair\",\"episode\":4,\"fields\":{\"content\":\"原事实\",\"events\":[]},\"notes\":[]}";
        AtomicInteger calls = new AtomicInteger();
        fixture.respond(request -> Flux.just(event("CONTENT", calls.incrementAndGet() == 1 ? malformed : corrected),
                event("DONE", null)));

        JsonNode result = runner.run(job, "quality-repair-4", "original evidence and contract", List.of(), UnaryOperator.identity());

        assertThat(result.path("fields").has("events")).isTrue();
        assertThat(result.has("events")).isFalse();
        ArgumentCaptor<AiChatReqVO> requests = ArgumentCaptor.forClass(AiChatReqVO.class);
        verify(pipelines, times(2)).start(requests.capture(), eq(7L));
        assertThat(requests.getAllValues().get(0).getMessage()).isEqualTo("original evidence and contract");
        assertThat(requests.getAllValues().get(1).getMessage()).startsWith("original evidence and contract")
                .contains("JSON格式纠错重试", "不得在根对象结束后追加notes", "均放入fields");
        verify(store).saveStep(eq(job), eq("quality-repair-4"), anyString(), eq("failed"), isNull());
        verify(store, times(1)).saveStep(eq(job), eq("quality-repair-4"), anyString(), eq("completed"), eq(result));
    }

    @Test
    void validJsonWithWrongFieldQuoteIsRejectedAndRetryReceivesGroundingFeedback() {
        ObjectNode draft = mapper.createObjectNode();
        draft.putArray("episodes").addObject().put("episode", 3)
                .put("summary", "云初认出身旁男子并非旧识").put("synopsis", "后院传出有贼闯入的消息");
        String mistaken = "{\"kind\":\"quality_review\",\"episode\":3,\"issues\":[{\"field\":\"summary\",\"code\":\"identity\",\"draftQuote\":\"后院传出有贼闯入的消息\",\"detail\":\"人物需核对\",\"evidence\":\"后院字幕\"}]}";
        String corrected = "{\"kind\":\"quality_review\",\"episode\":3,\"issues\":[]}";
        AtomicInteger calls = new AtomicInteger();
        fixture.respond(request -> Flux.just(event("CONTENT", calls.incrementAndGet() == 1 ? mistaken : corrected),
                event("DONE", null)));

        JsonNode result = runner.run(job, "quality-3-quote", "当前稿和证据", List.of(),
                value -> OutlineQualityIssueGrounding.validate(OutlineWorkflowQuality.validateReview(value, 3), draft));

        assertThat(result.path("issues")).isEmpty();
        ArgumentCaptor<AiChatReqVO> requests = ArgumentCaptor.forClass(AiChatReqVO.class);
        verify(pipelines, times(2)).start(requests.capture(), eq(7L));
        assertThat(requests.getAllValues().get(1).getMessage()).contains("draftQuote", "不能借其他字段", "定位错误应重新审核",
                "应用字段校验反馈：质量审查原句未定位到当前summary字段");
        verify(store).saveStep(eq(job), eq("quality-3-quote"), anyString(), eq("failed"), isNull());
        verify(store).saveStep(eq(job), eq("quality-3-quote"), anyString(), eq("completed"), eq(result));
    }

    @Test
    void realEpisode56SplitFieldsAreRejectedThenRegeneratedWithoutMergingTheInvalidOutput() throws IOException {
        String malformed;
        try (var source = getClass().getResourceAsStream("/outline-workflow/episode56-split-fields.json")) {
            assertThat(source).isNotNull();
            malformed = new String(source.readAllBytes(), StandardCharsets.UTF_8);
        }
        JsonNode original = mapper.readTree(malformed);
        assertThat(original.path("episodes")).hasSize(2);
        assertThat(original.path("episodes").get(0).has("summary")).isFalse();
        OutlineWorkflowDocuments documents = new OutlineWorkflowDocuments();
        assertThatThrownBy(() -> documents.validateResult(original, List.of(56), "original"))
                .isInstanceOf(BusinessException.class).hasMessageContaining("summary必须是文本");
        // 新响应使用独立文本；不能从第一条失败结果拼接得到成功稿。
        String corrected = "{\"kind\":\"original\",\"title\":\"\",\"episodes\":[{\"episode\":56,"
                + "\"summary\":\"重新生成的摘要\",\"synopsis\":\"重新生成的梗概\",\"content\":\"重新生成的正文\"}],"
                + "\"events\":[],\"characters\":[],\"notes\":[]}";
        AtomicInteger attempts = new AtomicInteger();
        fixture.respond(request -> Flux.just(event("CONTENT", attempts.incrementAndGet() == 1 ? malformed : corrected),
                event("DONE", null)));

        JsonNode result = runner.run(job, "original-56-v0", "第56集原始材料", List.of(),
                value -> documents.validateResult(value, List.of(56), "original"));

        assertThat(result.path("episodes")).hasSize(1);
        assertThat(result.path("episodes").get(0).path("content").asText()).isEqualTo("重新生成的正文");
        assertThat(original).isEqualTo(mapper.readTree(malformed));
        ArgumentCaptor<AiChatReqVO> requests = ArgumentCaptor.forClass(AiChatReqVO.class);
        verify(pipelines, times(2)).start(requests.capture(), eq(7L));
        assertThat(requests.getAllValues()).extracting(AiChatReqVO::getConversationId).doesNotHaveDuplicates();
        assertThat(requests.getAllValues().get(1).getMessage()).contains("同一集只能有一个对象", "summary、synopsis、content",
                "不拼接上一错误响应", "应用字段校验反馈：第 56 集 summary必须是文本");
        verify(store).saveStep(eq(job), eq("original-56-v0"), anyString(), eq("failed"), isNull());
        verify(store).saveStep(eq(job), eq("original-56-v0"), anyString(), eq("completed"), eq(result));
    }

    @ParameterizedTest
    @ValueSource(ints = {400, 422})
    void onlyCompleteResponseSchemaFailuresUseTheBoundedAutomaticRetry(int code) {
        fixture.respond(Flux.just(event("CONTENT", "{\"kind\":\"original\"}"), event("DONE", null)));
        assertThatThrownBy(() -> runner.run(job, "original-56-v0", "材料", List.of(), value -> {
            throw new BusinessException(code, "输出字段缺失");
        })).isInstanceOf(BusinessException.class).hasMessageContaining("已自动重试2次");
        verify(pipelines, times(3)).start(any(), eq(7L));
        verify(store, never()).saveStep(eq(job), anyString(), anyString(), eq("completed"), any());
    }

    @Test
    void invalidCheckpointSchemaDoesNotTriggerRegeneration() {
        when(store.step("job", "original-56-v0")).thenReturn(new OutlineWorkflowStore.Step("saved", "completed",
                mapper.createObjectNode().put("kind", "original")));
        assertThatThrownBy(() -> runner.run(job, "original-56-v0", "材料", List.of(), value -> {
            throw new BusinessException(400, "缓存结构不符");
        })).hasMessage("缓存结构不符");
        verifyNoInteractions(pipelines);
        verify(runner, never()).pauseBeforeRetry(any(), anyInt());
    }

    @Test
    void anExplicitlyFailedAttemptUsesANewConversationAndTerminalErrorIsNotSuccess() {
        when(store.step("job", "original-1-v0")).thenReturn(new OutlineWorkflowStore.Step("old-failed", "failed", null));
        fixture.respond(Flux.just(event("ERROR", null)));
        assertThatThrownBy(() -> runner.run(job, "original-1-v0", "prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("未完成");
        ArgumentCaptor<AiChatReqVO> request = ArgumentCaptor.forClass(AiChatReqVO.class);
        verify(pipelines, times(3)).start(request.capture(), eq(7L));
        assertThat(request.getAllValues()).extracting(AiChatReqVO::getConversationId)
                .doesNotContain("old-failed").doesNotHaveDuplicates();
        verify(store, times(3)).saveStep(eq(job), eq("original-1-v0"), anyString(), eq("failed"), isNull());
    }

    @Test
    void databaseFailureReportsExecutionFailureAndLogsOnlySafeDiagnosticFields() {
        SQLException database = new SQLException("SQL with private prompt and provider-secret", "40001", 1213);
        RuntimeException wrapped = new RuntimeException("private request payload", database);
        fixture.respond(Flux.error(wrapped));
        assertThatThrownBy(() -> runner.run(job, "evidence-1-1", "private prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("执行失败").hasMessageNotContaining("无效JSON");
        assertThat(OutlineWorkflowModelRunner.safeFailureSummary(wrapped))
                .contains("RuntimeException", "SQLException", "sqlState=40001", "databaseCode=1213")
                .doesNotContain("private", "provider-secret", "payload");
        verify(pipelines).start(any(), eq(7L));
        verify(runner, never()).pauseBeforeRetry(any(), anyInt());
    }

    @Test
    void transientTerminalErrorAutomaticallyRetriesOnlyTheFailedStageThenCompletes() {
        AtomicInteger attempts = new AtomicInteger();
        fixture.respond(request -> attempts.incrementAndGet() == 1
                ? Flux.just(event("ERROR", null))
                : Flux.just(event("CONTENT", "{\"kind\":\"evidence\"}"), event("DONE", null)));

        JsonNode result = runner.run(job, "evidence-2-3", "prompt", List.of(), UnaryOperator.identity());

        assertThat(result.path("kind").asText()).isEqualTo("evidence");
        verify(pipelines, times(2)).start(any(), eq(7L));
        verify(store).saveStep(eq(job), eq("evidence-2-3"), anyString(), eq("failed"), isNull());
        verify(store).saveStep(eq(job), eq("evidence-2-3"), anyString(), eq("completed"), eq(result));
        verify(runner).pauseBeforeRetry(job, 1);
        verify(runner, never()).pauseBeforeRetry(job, 2);
    }

    @Test
    void invalidJsonUsesANewConversationAndDoesNotDiscardAnotherCompletedCheckpoint() {
        AtomicReference<OutlineWorkflowStore.Step> step = new AtomicReference<>();
        when(store.step("job", "evidence-2-3")).thenAnswer(ignored -> step.get());
        doAnswer(invocation -> {
            step.set(new OutlineWorkflowStore.Step(invocation.getArgument(2), invocation.getArgument(3), invocation.getArgument(4)));
            return null;
        }).when(store).saveStep(eq(job), eq("evidence-2-3"), anyString(), anyString(), any());
        ObjectNode completed = mapper.createObjectNode().put("kind", "evidence").put("episode", 1);
        when(store.step("job", "evidence-1-1"))
                .thenReturn(new OutlineWorkflowStore.Step("completed", "completed", completed));
        AtomicInteger attempts = new AtomicInteger();
        fixture.respond(request -> Flux.just(event("CONTENT", attempts.incrementAndGet() == 1
                ? "invalid json" : "{\"kind\":\"evidence\",\"episode\":2}"), event("DONE", null)));

        assertThat(runner.run(job, "evidence-2-3", "prompt", List.of(), UnaryOperator.identity())
                .path("episode").asInt()).isEqualTo(2);
        assertThat(runner.run(job, "evidence-1-1", "unused", List.of(), UnaryOperator.identity())).isEqualTo(completed);

        ArgumentCaptor<AiChatReqVO> requests = ArgumentCaptor.forClass(AiChatReqVO.class);
        verify(pipelines, times(2)).start(requests.capture(), eq(7L));
        assertThat(requests.getAllValues()).extracting(AiChatReqVO::getConversationId).doesNotHaveDuplicates();
        assertThat(step.get().status()).isEqualTo("completed");
        verify(store, never()).saveStep(eq(job), eq("evidence-1-1"), anyString(), anyString(), any());
    }

    @Test
    void disconnectedActiveRunIsReplayedWithoutStartingOrChargingAnotherModelRun() {
        AgentRun active = run("RUNNING");
        AtomicInteger subscriptions = new AtomicInteger();
        durableReplay("evidence-1-1", active, Flux.defer(() -> subscriptions.incrementAndGet() == 1
                ? Flux.error(new IOException("connection reset with private data"))
                : Flux.just(event("CONTENT", "{\"kind\":\"evidence\"}"), event("DONE", null))));

        JsonNode result = runner.run(job, "evidence-1-1", "prompt", List.of(), UnaryOperator.identity());

        assertThat(result.path("kind").asText()).isEqualTo("evidence");
        assertThat(subscriptions.get()).isEqualTo(2);
        verifyNoInteractions(pipelines);
        verify(store, never()).saveStep(eq(job), anyString(), anyString(), eq("failed"), any());
        verify(store).saveStep(job, "evidence-1-1", "existing", "completed", result);
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void completedRunWithInterruptedJournalReadIsReplayedWithoutAnotherModelRequest(boolean timeout) {
        AgentRun completed = run("COMPLETED");
        AtomicInteger subscriptions = new AtomicInteger();
        Throwable failure = timeout ? new TimeoutException("journal read timed out") : new IOException("journal disconnected");
        durableReplay("evidence-1-1", completed, Flux.defer(() -> subscriptions.incrementAndGet() == 1
                ? Flux.concat(Flux.just(event("CONTENT", "{\"kind\":")), Flux.error(failure))
                : Flux.just(event("CONTENT", "{\"kind\":\"evidence\"}"), event("DONE", null))));
        AtomicReference<OutlineWorkflowStore.Step> step = new AtomicReference<>(
                new OutlineWorkflowStore.Step("existing", "running", null));
        when(store.step("job", "evidence-1-1")).thenAnswer(ignored -> step.get());
        doAnswer(invocation -> {
            step.set(new OutlineWorkflowStore.Step(invocation.getArgument(2), invocation.getArgument(3), invocation.getArgument(4)));
            return null;
        }).when(store).saveStep(eq(job), eq("evidence-1-1"), anyString(), anyString(), any());

        JsonNode result = runner.run(job, "evidence-1-1", "prompt", List.of(), UnaryOperator.identity());

        assertThat(result.path("kind").asText()).isEqualTo("evidence");
        assertThat(subscriptions.get()).isEqualTo(2);
        assertThat(step.get().conversationId()).isEqualTo("existing");
        assertThat(step.get().status()).isEqualTo("completed");
        verifyNoInteractions(pipelines);
        verify(store, never()).saveStep(eq(job), anyString(), anyString(), eq("failed"), any());
        verify(store).saveStep(job, "evidence-1-1", "existing", "completed", result);
    }

    @ParameterizedTest
    @ValueSource(ints = {400, 401, 403, 404, 409, 422})
    void permissionsAndConfigurationErrorsAreNeverAutomaticallyRetried(int code) {
        fixture.respond(Flux.error(new BusinessException(code, "request is not allowed")));

        assertThatThrownBy(() -> runner.run(job, "evidence-1-1", "prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(BusinessException.class).hasMessage("request is not allowed");

        verify(pipelines).start(any(), eq(7L));
        verify(runner, never()).pauseBeforeRetry(any(), anyInt());
    }

    @ParameterizedTest
    @ValueSource(strings = {"MODEL_AUTH_FAILED", "MODEL_NOT_FOUND", "MODEL_PROTOCOL_ERROR", "RUN_CONFIG_UNAVAILABLE", "STATE_STORE_FAILED"})
    void persistentRunErrorCodesPreventRetryingPermanentFailures(String code) {
        AgentRun active = run("RUNNING");
        durableReplay("evidence-1-1", active, Flux.defer(() -> {
            active.setStatus("FAILED"); active.setErrorCode(code);
            return Flux.just(event("ERROR", null));
        }));

        assertThatThrownBy(() -> runner.run(job, "evidence-1-1", "prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("未完成");
        verify(runner, never()).pauseBeforeRetry(any(), anyInt());
        verifyNoInteractions(pipelines);
    }

    @Test
    void providerAuthenticationFailureWrappedAsInternalErrorIsNotRetriedOrExposed() {
        AgentRun active = run("RUNNING");
        durableReplay("evidence-1-1", active, Flux.defer(() -> {
            active.setStatus("FAILED"); active.setErrorCode("AGENTSCOPE_INTERNAL_ERROR");
            active.setErrorMessage("Error code: 401 - invalid_api_key private credential");
            return Flux.just(event("ERROR", null));
        }));

        assertThatThrownBy(() -> runner.run(job, "evidence-1-1", "prompt", List.of(), UnaryOperator.identity()))
                .hasMessageContaining("未完成").hasMessageNotContaining("private").hasMessageNotContaining("credential");
        verify(runner, never()).pauseBeforeRetry(any(), anyInt());
    }

    @Test
    void cancelledTerminalEventDoesNotRestartTheStage() {
        fixture.respond(Flux.just(event("CANCELLED", null)));

        assertThatThrownBy(() -> runner.run(job, "evidence-1-1", "prompt", List.of(), UnaryOperator.identity()))
                .hasMessageContaining("未完成");
        verify(pipelines).start(any(), eq(7L));
        verify(runner, never()).pauseBeforeRetry(any(), anyInt());
    }

    @Test
    void userStopDuringRetryBackoffPreventsAnotherModelRequest() {
        fixture.respond(Flux.just(event("ERROR", null)));
        doAnswer(ignored -> { throw new CancellationException("user stopped"); })
                .when(runner).pauseBeforeRetry(job, 1);

        assertThatThrownBy(() -> runner.run(job, "evidence-1-1", "prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(CancellationException.class);
        verify(pipelines).start(any(), eq(7L));
        verify(runner, never()).pauseBeforeRetry(job, 2);
    }

    @Test
    void retryBackoffRespondsToThreadInterruptionAndKeepsTheInterruptSignal() {
        doCallRealMethod().when(runner).pauseBeforeRetry(job, 1);
        Thread.currentThread().interrupt();
        try {
            assertThatThrownBy(() -> runner.pauseBeforeRetry(job, 1)).isInstanceOf(CancellationException.class);
            assertThat(Thread.currentThread().isInterrupted()).isTrue();
        } finally { Thread.interrupted(); }
        verifyNoInteractions(pipelines, runs, queries, replay);
    }

    @Test
    void repeatedTerminalFailuresStopAfterTwoAutomaticRetriesWithAnExplicitError() {
        fixture.respond(Flux.just(event("ERROR", null)));

        assertThatThrownBy(() -> runner.run(job, "evidence-1-1", "prompt", List.of(), UnaryOperator.identity()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("已自动重试2次").hasMessageContaining("进度已保留");
        verify(pipelines, times(3)).start(any(), eq(7L));
        verify(runner).pauseBeforeRetry(job, 1);
        verify(runner).pauseBeforeRetry(job, 2);
    }

    private void durableReplay(String key, AgentRun current, Flux<AiChatStreamRespVO> events) {
        when(store.step("job", key)).thenReturn(new OutlineWorkflowStore.Step("existing", "running", null));
        when(runs.selectAuthorizedPreferredRootByConversation("existing", 7L)).thenReturn(current);
        when(queries.requireAuthorizedRun("run-1", 7L)).thenReturn(Mono.just(current));
        when(replay.replayThenLive("run-1", 0)).thenReturn(events.map(value -> {
            CommittedAgentEvent committed = mock(CommittedAgentEvent.class);
            when(queries.project(current, committed)).thenReturn(Mono.just(value));
            return committed;
        }));
    }

    private AiChatStreamRespVO event(String type, String content) {
        return new AiChatStreamRespVO().setOutputType(type).setContent(content);
    }

    private AgentRun run(String status) {
        AgentRun value = new AgentRun();
        value.setRunId("run-1");
        value.setConversationId("existing");
        value.setUserId(7L);
        value.setStatus(status);
        return value;
    }
}
