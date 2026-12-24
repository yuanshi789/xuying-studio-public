package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiChatStreamRespVO;
import com.stonewu.fusion.entity.ai.AgentRun;
import com.stonewu.fusion.mapper.ai.AgentRunMapper;
import com.stonewu.fusion.service.ai.agentscope.AgentScopePipelineRunService;
import com.stonewu.fusion.service.ai.run.AgentRunQueryService;
import com.stonewu.fusion.service.ai.run.AgentRunReplayService;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import reactor.core.publisher.Flux;

import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doCallRealMethod;
import static org.mockito.Mockito.doNothing;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.spy;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class OutlineWorkflowTransportRecoveryTests {
    private static final String KEY = "whole-review-5-identity-aebff1d33c1b93e9b4fb2c1a590ed6850a14d4be";
    private static final String DIAGNOSTIC = "HTTP transport error during streaming: Streaming request failed "
            + "[causeTypes=java.net.ConnectException -> java.net.ConnectException, elapsedMs=184, "
            + "receivedLines=0, receivedChars=0, lastLineAgeMs=-1]";
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final AgentScopePipelineRunService pipelines = mock(AgentScopePipelineRunService.class);
    private final AgentRunMapper runs = mock(AgentRunMapper.class);
    private final AgentRunQueryService queries = mock(AgentRunQueryService.class);
    private final AgentRunReplayService replay = mock(AgentRunReplayService.class);
    private final OutlineWorkflowModelRunner runner = spy(new OutlineWorkflowModelRunner(store, pipelines, runs,
            queries, replay, mapper, new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class))));
    private final OutlinePipelineFixture fixture = new OutlinePipelineFixture(pipelines, queries, replay);
    private final OutlineJob job = new OutlineJob("job", 11, 7, "original", "running", "", null,
            null, 3L, mapper.createObjectNode().put("title", "测试剧"), null, null, null, "lease", LocalDateTime.now());

    @BeforeEach
    void skipWaiting() {
        doNothing().when(runner).pauseBeforeRetry(any(), anyInt());
        doNothing().when(runner).pauseConnectionRetry(any(), anyInt());
    }

    @Test
    void confirmedConnectionFailureRetriesTwiceThenShowsEpisodeAndStageWithoutProviderDetails() {
        fixture.respond(request -> {
            when(runs.selectAuthorizedPreferredRootByConversation(request.getConversationId(), 7L))
                    .thenReturn(failed(DIAGNOSTIC + " https://private-provider.invalid token=private-secret"));
            return Flux.just(event("ERROR", null));
        });
        assertThatThrownBy(() -> runner.run(job, KEY, "材料", List.of(), value -> value))
                .hasMessage("第5集姓名核字：暂时无法连接模型服务，可以重试（已自动重试2次，进度已保留）")
                .hasMessageNotContaining("aebff1").hasMessageNotContaining("private");
        verify(pipelines, times(3)).start(any(), eq(7L));
        verify(runner).pauseConnectionRetry(job, 1);
        verify(runner).pauseConnectionRetry(job, 2);
        verify(runner, never()).pauseBeforeRetry(any(), anyInt());
        verify(store, never()).saveStep(eq(job), anyString(), anyString(), eq("completed"), any());
    }

    @Test
    void connectionRecoveryAcceptsOnlyTheSubsequentCompleteValidatedResult() {
        AtomicInteger attempts = new AtomicInteger();
        fixture.respond(request -> {
            if (attempts.incrementAndGet() == 1) {
                when(runs.selectAuthorizedPreferredRootByConversation(request.getConversationId(), 7L)).thenReturn(failed(DIAGNOSTIC));
                return Flux.just(event("CONTENT", "{\"unaccepted\":true}"), event("ERROR", null));
            }
            return Flux.just(event("CONTENT", "{\"accepted\":true}"), event("DONE", null));
        });
        AtomicInteger validations = new AtomicInteger();
        var result = runner.run(job, KEY, "材料", List.of(), value -> { validations.incrementAndGet(); return value; });
        assertThat(result.path("accepted").asBoolean()).isTrue();
        assertThat(result.has("unaccepted")).isFalse();
        assertThat(validations).hasValue(1);
        verify(pipelines, times(2)).start(any(), eq(7L));
        verify(runner).pauseConnectionRetry(job, 1);
        verify(store).saveStep(eq(job), eq(KEY), anyString(), eq("completed"), eq(result));
    }

    @Test
    void modelTimeoutIsExplainedWithoutUsingConnectionBackoffOrExtendingItsDeadline() {
        fixture.respond(request -> {
            when(runs.selectAuthorizedPreferredRootByConversation(request.getConversationId(), 7L))
                    .thenReturn(failed("Model request timeout after PT5M"));
            return Flux.just(event("ERROR", null));
        });
        assertThatThrownBy(() -> runner.run(job, "whole-review-5-private", "材料", List.of(), value -> value))
                .hasMessage("第5集大纲审校：模型服务响应超时，可以重试（已自动重试2次，进度已保留）");
        verify(pipelines, times(3)).start(any(), eq(7L));
        verify(runner).pauseBeforeRetry(job, 1);
        verify(runner).pauseBeforeRetry(job, 2);
        verify(runner, never()).pauseConnectionRetry(any(), anyInt());
    }

    @Test
    void schemaFailureMentioningConnectionIsStillFormatCorrection() {
        fixture.respond(Flux.just(event("CONTENT", "{\"kind\":\"original\"}"), event("DONE", null)));
        assertThatThrownBy(() -> runner.run(job, KEY, "材料", List.of(), value -> {
            throw new BusinessException(400, "缺少发话者字段 java.net.ConnectException");
        })).hasMessageContaining("缺少发话者").hasMessageNotContaining("无法连接");
        verify(pipelines, times(3)).start(any(), eq(7L));
        verify(runner).pauseBeforeRetry(job, 1);
        verify(runner).pauseBeforeRetry(job, 2);
        verify(runner, never()).pauseConnectionRetry(any(), anyInt());
    }

    @Test
    void stopDuringConnectionBackoffCannotSubmitAnotherRequest() {
        fixture.respond(request -> {
            when(runs.selectAuthorizedPreferredRootByConversation(request.getConversationId(), 7L)).thenReturn(failed(DIAGNOSTIC));
            return Flux.just(event("ERROR", null));
        });
        doAnswer(ignored -> { throw new CancellationException("user stopped"); }).when(runner).pauseConnectionRetry(job, 1);
        assertThatThrownBy(() -> runner.run(job, KEY, "材料", List.of(), value -> value))
                .isInstanceOf(CancellationException.class);
        verify(pipelines).start(any(), eq(7L));
    }

    @Test
    void connectionWaitChecksTheLeaseWithinEachShortInterval() {
        doCallRealMethod().when(runner).pauseConnectionRetry(job, 1);
        AtomicInteger checks = new AtomicInteger();
        doAnswer(ignored -> {
            if (checks.incrementAndGet() == 2) throw new CancellationException("lease ended");
            return null;
        }).when(store).requireRunning(job);
        assertThatThrownBy(() -> runner.pauseConnectionRetry(job, 1)).isInstanceOf(CancellationException.class);
        assertThat(checks).hasValue(2);
    }

    @ParameterizedTest
    @ValueSource(strings = {"java.net.ConnectException in model content", "HTTP status: 401 invalid_api_key",
            "JSON schema invalid: causeTypes=java.net.ConnectException", "Streaming request failed"})
    void genericErrorTextDoesNotQualifyForConnectionBackoff(String text) {
        assertThat(OutlineWorkflowFailureDetail.connectionFailure(new BusinessException(502, "stage failed"), failed(text))).isFalse();
    }

    @ParameterizedTest
    @ValueSource(strings = {"RUNNING", "COMPLETED", "CANCELLED", "CANCEL_REQUESTED"})
    void nonFailedDurableRunDoesNotMasqueradeAsANewProviderConnectionFailure(String status) {
        AgentRun run = failed(DIAGNOSTIC); run.setStatus(status);
        assertThat(OutlineWorkflowFailureDetail.connectionFailure(new BusinessException(502, "read failed"), run)).isFalse();
    }

    @ParameterizedTest
    @CsvSource({"whole-review-5-identity-private,第5集姓名核字", "whole-review-5-private,第5集大纲审校",
            "whole-transcribe-6-private,第6集视频文字识别", "whole-repair-1-private,第1集大纲修订",
            "consolidate-v0-private,全剧事件和人物归并", "https://private.invalid/key,大纲处理"})
    void stageLabelsNeverExposeInternalKeys(String key, String expected) {
        assertThat(OutlineWorkflowFailureDetail.stage(key)).isEqualTo(expected);
    }

    @Test
    void connectionDelaysRemainBoundedAndSpreadOut() {
        assertThat(OutlineWorkflowFailureDetail.connectionRetryDelayMillis(1, 0)).isEqualTo(5_000);
        assertThat(OutlineWorkflowFailureDetail.connectionRetryDelayMillis(1, 4_999)).isEqualTo(9_999);
        assertThat(OutlineWorkflowFailureDetail.connectionRetryDelayMillis(2, 0)).isEqualTo(15_000);
        assertThat(OutlineWorkflowFailureDetail.connectionRetryDelayMillis(2, 4_999)).isEqualTo(19_999);
        assertThatThrownBy(() -> OutlineWorkflowFailureDetail.connectionRetryDelayMillis(3, 0)).isInstanceOf(IllegalArgumentException.class);
    }

    private AgentRun failed(String diagnostic) {
        AgentRun run = new AgentRun();
        run.setStatus("FAILED"); run.setErrorCode("AGENTSCOPE_INTERNAL_ERROR"); run.setErrorMessage(diagnostic);
        return run;
    }

    private AiChatStreamRespVO event(String type, String content) {
        return new AiChatStreamRespVO().setOutputType(type).setContent(content);
    }
}
