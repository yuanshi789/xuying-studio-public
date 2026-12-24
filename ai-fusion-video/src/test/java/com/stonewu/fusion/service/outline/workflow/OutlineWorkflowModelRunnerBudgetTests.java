package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiChatReqVO;
import com.stonewu.fusion.controller.ai.vo.AiChatStreamRespVO;
import com.stonewu.fusion.controller.ai.vo.AiMultimodalInputVO;
import com.stonewu.fusion.entity.ai.AgentRun;
import com.stonewu.fusion.mapper.ai.AgentRunMapper;
import com.stonewu.fusion.service.ai.agentscope.AgentScopePipelineRunService;
import com.stonewu.fusion.service.ai.run.AgentRunQueryService;
import com.stonewu.fusion.service.ai.run.AgentRunReplayService;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import com.stonewu.fusion.service.ai.run.model.CommittedAgentEvent;
import com.stonewu.fusion.service.ai.run.model.StartedAgentRun;
import org.junit.jupiter.api.Test;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;
import reactor.core.publisher.Sinks;

import java.io.IOException;
import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doNothing;
import static org.mockito.Mockito.doReturn;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.spy;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineWorkflowModelRunnerBudgetTests {
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final AgentScopePipelineRunService pipelines = mock(AgentScopePipelineRunService.class);
    private final AgentRunMapper runs = mock(AgentRunMapper.class);
    private final AgentRunQueryService queries = mock(AgentRunQueryService.class);
    private final AgentRunReplayService replay = mock(AgentRunReplayService.class);
    private final OutlineModelRequestBudget budget = spy(new OutlineModelRequestBudget(1));
    private final OutlineWorkflowModelRunner runner = spy(new OutlineWorkflowModelRunner(store, pipelines, runs,
            queries, replay, mapper, new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class)), budget));
    private final OutlinePipelineFixture fixture = new OutlinePipelineFixture(pipelines, queries, replay);
    private final OutlineJob job = job("lease", "original");

    @Test
    void completedCheckpointDoesNotWaitForOrConsumeAModelSlot() throws Exception {
        JsonNode saved = mapper.createObjectNode().put("kind", "original");
        when(store.step("job", "cached")).thenReturn(new OutlineWorkflowStore.Step("old", "completed", saved));
        try (var occupied = budget.acquire(() -> { })) {
            CompletableFuture<JsonNode> cached = CompletableFuture.supplyAsync(() ->
                    runner.run(job, "cached", "unused", List.of(), UnaryOperator.identity()));
            assertThat(cached.get(2, TimeUnit.SECONDS)).isEqualTo(saved);
            verify(budget, times(1)).acquire(any());
            verifyNoInteractions(pipelines);
        }
    }

    @Test
    void textAndVisualRequestsShareBudgetAndAbortDrainsOnlyAlreadyStartedWork() throws Exception {
        runner.bindConfiguration(job, "config");
        when(pipelines.configurationFingerprint(any(), eq(7L))).thenReturn("config");
        when(pipelines.start(any(), eq(7L), eq("config"))).thenAnswer(invocation ->
                pipelines.start(invocation.getArgument(0, AiChatReqVO.class), 7L));
        Sinks.Many<AiChatStreamRespVO> stream = Sinks.many().unicast().onBackpressureBuffer();
        CountDownLatch started = new CountDownLatch(1), waiting = new CountDownLatch(1);
        AtomicInteger acquires = new AtomicInteger();
        doAnswer(invocation -> {
            if (acquires.incrementAndGet() == 2) waiting.countDown();
            return invocation.callRealMethod();
        }).when(budget).acquire(any());
        fixture.respond(request -> { started.countDown(); return stream.asFlux(); });
        CompletableFuture<JsonNode> visual = CompletableFuture.supplyAsync(() -> runner.run(job, "visual", "frame",
                List.of(new AiMultimodalInputVO()), UnaryOperator.identity()));
        assertThat(started.await(2, TimeUnit.SECONDS)).isTrue();
        CompletableFuture<JsonNode> text = CompletableFuture.supplyAsync(() ->
                runner.run(job, "text", "write", List.of(), UnaryOperator.identity()));
        try {
            assertThat(waiting.await(2, TimeUnit.SECONDS)).isTrue();
            runner.abortSubmissions(job);
            assertThatThrownBy(() -> text.get(2, TimeUnit.SECONDS)).hasCauseInstanceOf(CancellationException.class);
            verify(pipelines, times(1)).start(any(), eq(7L), eq("config"));
            stream.tryEmitNext(event("CONTENT", "{\"kind\":\"evidence\"}"));
            stream.tryEmitNext(event("DONE", null));
            assertThat(visual.get(2, TimeUnit.SECONDS).path("kind").asText()).isEqualTo("evidence");
            verify(store).saveStep(eq(job), eq("visual"), anyString(), eq("completed"), any());
            verify(store, never()).saveStep(eq(job), eq("text"), anyString(), anyString(), any());
            runner.releaseConfiguration(job, "config");
            runner.bindConfiguration(job, "config");
            fixture.respond(Flux.just(event("CONTENT", "{\"kind\":\"original\"}"), event("DONE", null)));
            assertThat(runner.run(job, "next", "write", List.of(), UnaryOperator.identity())
                    .path("kind").asText()).isEqualTo("original");
        } finally {
            stream.tryEmitComplete();
            runner.releaseConfiguration(job, "config");
        }
    }

    @Test
    void abortIsScopedToTheBoundWorkerAndPreventsAutomaticResubmission() {
        runner.bindConfiguration(job, "config");
        when(pipelines.configurationFingerprint(any(), eq(7L))).thenReturn("config");
        when(pipelines.start(any(), eq(7L), eq("config"))).thenAnswer(invocation ->
                pipelines.start(invocation.getArgument(0, AiChatReqVO.class), 7L));
        fixture.respond(Flux.just(event("CONTENT", "{\"kind\":\"original\"}"), event("DONE", null)));
        assertThatThrownBy(() -> runner.run(job, "invalid", "material", List.of(), value -> {
            runner.abortSubmissions(job);
            throw new BusinessException(400, "invalid schema");
        })).isInstanceOf(CancellationException.class);
        verify(pipelines, times(1)).start(any(), eq(7L), eq("config"));
        verify(runner, never()).pauseBeforeRetry(any(), anyInt());
        OutlineJob nextLease = job("next-lease", "replacement");
        assertThat(runner.run(nextLease, "mapping", "material", List.of(), UnaryOperator.identity())
                .path("kind").asText()).isEqualTo("original");
        runner.releaseConfiguration(job, "config");
    }

    @Test
    void abortAfterAcquiringButBeforeAdmissionReturnsTheSlotWithoutStarting() throws Exception {
        runner.bindConfiguration(job, "config");
        when(pipelines.configurationFingerprint(any(), eq(7L))).thenReturn("config");
        AtomicInteger acquired = new AtomicInteger();
        doAnswer(invocation -> {
            Object permit = invocation.callRealMethod();
            if (acquired.incrementAndGet() == 1) runner.abortSubmissions(job);
            return permit;
        }).when(budget).acquire(any());
        assertThatThrownBy(() -> runner.run(job, "pending", "material", List.of(), UnaryOperator.identity()))
                .isInstanceOf(CancellationException.class);
        verify(pipelines, never()).start(any(), eq(7L), anyString());
        CompletableFuture<Boolean> available = CompletableFuture.supplyAsync(() -> {
            try (var permit = budget.acquire(() -> { })) { return true; }
        });
        assertThat(available.get(2, TimeUnit.SECONDS)).isTrue();
        runner.releaseConfiguration(job, "config");
    }

    @Test
    void disconnectedActiveRunKeepsItsSlotAcrossRetriesUntilTheOriginalRunTerminates() throws Exception {
        doNothing().when(runner).pauseBeforeRetry(any(), anyInt());
        AgentRun current = new AgentRun();
        current.setRunId("active-run"); current.setConversationId("existing"); current.setStatus("RUNNING");
        when(store.step("job", "existing-step")).thenReturn(new OutlineWorkflowStore.Step("existing", "running", null));
        when(runs.selectAuthorizedPreferredRootByConversation("existing", 7L)).thenReturn(current);
        when(queries.requireAuthorizedRun("active-run", 7L)).thenReturn(Mono.just(current));
        when(replay.replayThenLive("active-run", 0)).thenReturn(Flux.<CommittedAgentEvent>error(new IOException("stream lost")));
        assertThatThrownBy(() -> runner.run(job, "existing-step", "material", List.of(), UnaryOperator.identity()))
                .hasMessageContaining("已自动重试2次");
        verify(budget, times(1)).acquire(any());
        verifyNoInteractions(pipelines);
        CountDownLatch waiting = new CountDownLatch(1);
        CompletableFuture<Boolean> available = CompletableFuture.supplyAsync(() -> {
            try (var permit = budget.acquire(waiting::countDown)) { return true; }
        });
        assertThat(waiting.await(2, TimeUnit.SECONDS)).isTrue();
        assertThat(available.isDone()).isFalse();
        current.setStatus("COMPLETED");
        runner.reconcileModelBudget();
        assertThat(available.get(2, TimeUnit.SECONDS)).isTrue();
    }

    @Test
    void schemaRetriesAcquireTheSameSharedBudgetForEachNewModelRequest() throws Exception {
        doNothing().when(runner).pauseBeforeRetry(any(), anyInt());
        fixture.respond(Flux.just(event("CONTENT", "{\"kind\":\"original\"}"), event("DONE", null)));
        assertThatThrownBy(() -> runner.run(job, "invalid", "material", List.of(), value -> {
            throw new BusinessException(422, "schema mismatch");
        })).hasMessageContaining("已自动重试2次");
        verify(budget, times(3)).acquire(any());
        verify(pipelines, times(3)).start(any(), eq(7L));
        CompletableFuture<Integer> available = CompletableFuture.supplyAsync(() -> {
            try (var permit = budget.acquire(() -> { })) { return permit.activeAtAdmission(); }
        });
        assertThat(available.get(2, TimeUnit.SECONDS)).isEqualTo(1);
    }

    @Test
    void checkpointAndStatusReadFailuresDoNotReleaseAnAlreadyKnownActiveRun() throws Exception {
        AgentRun active = new AgentRun();
        active.setRunId("active-run"); active.setStatus("RUNNING");
        when(store.step("job", "database-failure"))
                .thenReturn(new OutlineWorkflowStore.Step("existing", "running", null));
        IllegalStateException unavailable = new IllegalStateException("database unavailable");
        when(runs.selectAuthorizedPreferredRootByConversation("existing", 7L))
                .thenReturn(active, active).thenThrow(unavailable);
        doThrow(unavailable).when(store).saveStep(eq(job), eq("database-failure"), eq("existing"), eq("running"), any());
        assertThatThrownBy(() -> runner.run(job, "database-failure", "material", List.of(), UnaryOperator.identity()))
                .isSameAs(unavailable);
        verifyNoInteractions(pipelines);
        doReturn(active).when(runs).selectAuthorizedPreferredRootByConversation("existing", 7L);
        CountDownLatch waiting = new CountDownLatch(1);
        CompletableFuture<Boolean> available = CompletableFuture.supplyAsync(() -> {
            try (var permit = budget.acquire(waiting::countDown)) { return true; }
        });
        assertThat(waiting.await(2, TimeUnit.SECONDS)).isTrue();
        runner.reconcileModelBudget();
        assertThat(available.isDone()).isFalse();
        active.setStatus("COMPLETED");
        runner.reconcileModelBudget();
        assertThat(available.get(2, TimeUnit.SECONDS)).isTrue();
    }

    @Test
    void readerInterruptionDuringAdmissionDoesNotStrandTheSlotAfterTheFutureFails() throws Exception {
        Sinks.One<StartedAgentRun> admission = Sinks.one();
        CountDownLatch entering = new CountDownLatch(1);
        when(pipelines.start(any(), eq(7L))).thenAnswer(ignored -> {
            entering.countDown();
            return admission.asMono();
        });
        AtomicReference<Throwable> failure = new AtomicReference<>();
        Thread reader = new Thread(() -> {
            try { runner.run(job, "admitting", "material", List.of(), UnaryOperator.identity()); }
            catch (Throwable thrown) { failure.set(thrown); }
        });
        reader.start();
        try {
            assertThat(entering.await(2, TimeUnit.SECONDS)).isTrue();
            reader.interrupt();
            reader.join(2000);
            assertThat(reader.isAlive()).isFalse();
            assertThat(failure.get()).isNotNull();
            CountDownLatch waiting = new CountDownLatch(1);
            CompletableFuture<Boolean> available = CompletableFuture.supplyAsync(() -> {
                try (var permit = budget.acquire(waiting::countDown)) { return true; }
            });
            assertThat(waiting.await(2, TimeUnit.SECONDS)).isTrue();
            assertThat(available.isDone()).isFalse();
            admission.tryEmitError(new BusinessException(503, "admission failed"));
            runner.reconcileModelBudget();
            assertThat(available.get(2, TimeUnit.SECONDS)).isTrue();
        } finally {
            reader.interrupt();
            admission.tryEmitError(new CancellationException("test cleanup"));
            reader.join(2000);
            runner.reconcileModelBudget();
        }
    }

    @Test
    void admissionCompletingAfterTheFailureQueryRetainsTheSlotAndTheOriginalCheckpoint() throws Exception {
        Sinks.One<StartedAgentRun> admission = Sinks.one();
        CountDownLatch entering = new CountDownLatch(1), failureQuery = new CountDownLatch(1);
        CompletableFuture<Void> finishFailureQuery = new CompletableFuture<>();
        AtomicReference<AgentRun> persisted = new AtomicReference<>();
        AtomicInteger lookups = new AtomicInteger();
        when(runs.selectAuthorizedPreferredRootByConversation(anyString(), eq(7L))).thenAnswer(ignored -> {
            AgentRun snapshot = persisted.get();
            if (lookups.incrementAndGet() == 2) {
                failureQuery.countDown();
                finishFailureQuery.join();
            }
            return snapshot;
        });
        when(pipelines.start(any(), eq(7L))).thenAnswer(ignored -> {
            entering.countDown();
            return admission.asMono();
        });
        AtomicReference<Throwable> failure = new AtomicReference<>();
        Thread reader = new Thread(() -> {
            try { runner.run(job, "admission-race", "material", List.of(), UnaryOperator.identity()); }
            catch (Throwable thrown) { failure.set(thrown); }
        });
        reader.start();
        try {
            assertThat(entering.await(2, TimeUnit.SECONDS)).isTrue();
            reader.interrupt();
            assertThat(failureQuery.await(2, TimeUnit.SECONDS)).isTrue();
            AgentRun active = new AgentRun();
            active.setRunId("late-admission"); active.setStatus("RUNNING");
            persisted.set(active);
            StartedAgentRun started = mock(StartedAgentRun.class);
            when(started.runId()).thenReturn("late-admission");
            admission.tryEmitValue(started);
            finishFailureQuery.complete(null);
            reader.join(2000);
            assertThat(reader.isAlive()).isFalse();
            assertThat(failure.get()).isNotNull();
            verify(store, never()).saveStep(eq(job), eq("admission-race"), anyString(), eq("failed"), any());
            verify(store, times(2)).saveStep(eq(job), eq("admission-race"), anyString(), eq("running"), any());
            CountDownLatch waiting = new CountDownLatch(1);
            CompletableFuture<Boolean> available = CompletableFuture.supplyAsync(() -> {
                try (var permit = budget.acquire(waiting::countDown)) { return true; }
            });
            assertThat(waiting.await(2, TimeUnit.SECONDS)).isTrue();
            runner.reconcileModelBudget();
            assertThat(available.isDone()).isFalse();
            active.setStatus("COMPLETED");
            runner.reconcileModelBudget();
            assertThat(available.get(2, TimeUnit.SECONDS)).isTrue();
        } finally {
            finishFailureQuery.complete(null);
            reader.interrupt();
            admission.tryEmitError(new CancellationException("test cleanup"));
            reader.join(2000);
            persisted.set(null);
            runner.reconcileModelBudget();
        }
    }

    private OutlineJob job(String token, String kind) {
        return new OutlineJob("job", 11, 7, kind, "running", "", null, null, 3L,
                mapper.createObjectNode().put("title", "测试剧"), null, null, null, token, LocalDateTime.now());
    }

    private AiChatStreamRespVO event(String type, String content) {
        return new AiChatStreamRespVO().setOutputType(type).setContent(content);
    }
}
