package com.stonewu.fusion.service.outline.workflow;

import com.stonewu.fusion.controller.ai.vo.AiChatReqVO;
import com.stonewu.fusion.controller.ai.vo.AiChatStreamRespVO;
import com.stonewu.fusion.entity.ai.AgentRun;
import com.stonewu.fusion.service.ai.agentscope.AgentScopePipelineRunService;
import com.stonewu.fusion.service.ai.run.AgentRunQueryService;
import com.stonewu.fusion.service.ai.run.AgentRunReplayService;
import com.stonewu.fusion.service.ai.run.model.CommittedAgentEvent;
import com.stonewu.fusion.service.ai.run.model.StartedAgentRun;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

import java.util.UUID;
import java.util.function.Function;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/** Fake model transport retaining the production admission → authorized replay boundary. */
final class OutlinePipelineFixture {
    private final AgentScopePipelineRunService pipelines;
    private final AgentRunQueryService queries;
    private final AgentRunReplayService replay;

    OutlinePipelineFixture(AgentScopePipelineRunService pipelines, AgentRunQueryService queries, AgentRunReplayService replay) {
        this.pipelines = pipelines; this.queries = queries; this.replay = replay;
    }

    void respond(Flux<AiChatStreamRespVO> events) { respond(request -> events); }

    void respond(Function<AiChatReqVO, Flux<AiChatStreamRespVO>> response) {
        when(pipelines.start(any(), anyLong())).thenAnswer(invocation -> {
            AiChatReqVO request = invocation.getArgument(0);
            long userId = invocation.getArgument(1);
            Flux<AiChatStreamRespVO> events = response.apply(request);
            String id = "fixture-" + UUID.randomUUID();
            AgentRun run = new AgentRun();
            run.setRunId(id); run.setUserId(userId); run.setStatus("RUNNING");
            StartedAgentRun started = mock(StartedAgentRun.class);
            when(started.runId()).thenReturn(id);
            when(queries.requireAuthorizedRun(id, userId)).thenReturn(Mono.just(run));
            when(replay.replayThenLive(id, 0)).thenReturn(events.map(value -> {
                CommittedAgentEvent event = mock(CommittedAgentEvent.class);
                when(queries.project(run, event)).thenReturn(Mono.just(value));
                return event;
            }));
            return Mono.just(started);
        });
    }
}
