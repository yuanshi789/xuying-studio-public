package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiChatReqVO;
import com.stonewu.fusion.controller.ai.vo.AiChatStreamRespVO;
import com.stonewu.fusion.controller.ai.vo.AiMultimodalInputVO;
import com.stonewu.fusion.entity.ai.AgentRun;
import com.stonewu.fusion.enums.ai.AgentRunStatus;
import com.stonewu.fusion.enums.ai.AgentRuntimeErrorCode;
import com.stonewu.fusion.mapper.ai.AgentRunMapper;
import com.stonewu.fusion.service.ai.agentscope.AgentScopePipelineRunService;
import com.stonewu.fusion.service.ai.run.AgentRunQueryService;
import com.stonewu.fusion.service.ai.run.AgentRunReplayService;
import com.stonewu.fusion.service.ai.run.model.StartedAgentRun;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

import java.time.Duration;
import java.sql.SQLException;
import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CancellationException;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.UnaryOperator;
import java.util.regex.Pattern;

/** 每阶段先持久会话标识，崩溃后重放同一个持久运行，不盲目重新请求模型。 */
@Component
@Slf4j
public class OutlineWorkflowModelRunner {
    private static final int MAX_AUTOMATIC_RETRIES = 2;
    private static final Pattern PERMANENT_PROVIDER_FAILURE = Pattern.compile(
            "(?i)(?:\\b(?:http(?: status)?|status(?:code)?|response code|error code)[\\s:=]+(?:400|401|403|404|409)\\b"
                    + "|\\b(?:400 bad request|401 unauthorized|403 forbidden|404 not found|invalid[_ ]api[_ ]key"
                    + "|authentication[_ ]error|permission[_ ]denied)\\b)");
    private final OutlineWorkflowStore store;
    private final AgentScopePipelineRunService pipelines;
    private final AgentRunMapper runs;
    private final AgentRunQueryService queries;
    private final AgentRunReplayService replay;
    private final ObjectMapper mapper;
    private final OutlineWorkflowCancellation cancellation;
    private final OutlineModelRequestBudget budget;
    private final ConcurrentHashMap<Lease, ConfigurationSession> configurations = new ConcurrentHashMap<>();
    private final ConcurrentHashMap<String, ModelSlot> modelSlots = new ConcurrentHashMap<>();

    @Autowired
    public OutlineWorkflowModelRunner(OutlineWorkflowStore store, AgentScopePipelineRunService pipelines,
            AgentRunMapper runs, AgentRunQueryService queries, AgentRunReplayService replay, ObjectMapper mapper,
            OutlineWorkflowCancellation cancellation, OutlineModelRequestBudget budget) {
        this.store = store; this.pipelines = pipelines; this.runs = runs; this.queries = queries;
        this.replay = replay; this.mapper = mapper; this.cancellation = cancellation; this.budget = budget;
    }

    /** 保留独立工具与旧测试的构造入口；生产统一注入同一个预算实例。 */
    public OutlineWorkflowModelRunner(OutlineWorkflowStore store, AgentScopePipelineRunService pipelines,
            AgentRunMapper runs, AgentRunQueryService queries, AgentRunReplayService replay, ObjectMapper mapper,
            OutlineWorkflowCancellation cancellation) {
        this(store, pipelines, runs, queries, replay, mapper, cancellation, new OutlineModelRequestBudget(8));
    }

    public String configurationFingerprint(OutlineJob job) {
        return pipelines.configurationFingerprint(requestFor(job), job.userId());
    }

    public void requireConfiguration(OutlineJob job, String expected) {
        if (!expected.equals(configurationFingerprint(job)))
            throw new BusinessException(409, "模型或大纲技能配置已变更，已保留完成稿，请重试以使用当前配置");
    }

    public void bindConfiguration(OutlineJob job, String expected) {
        ConfigurationSession previous = configurations.putIfAbsent(new Lease(job.id(), job.workerToken()),
                new ConfigurationSession(expected));
        if (previous != null && !previous.fingerprint.equals(expected))
            throw new IllegalStateException("Outline configuration already bound");
    }

    public void releaseConfiguration(OutlineJob job, String expected) {
        Lease lease = new Lease(job.id(), job.workerToken());
        ConfigurationSession session = configurations.get(lease);
        if (session != null && session.fingerprint.equals(expected)) configurations.remove(lease, session);
    }

    /** 关闭当前worker会话的新提交；已启动请求继续落盘，不取消成功检查点。 */
    public void abortSubmissions(OutlineJob job) {
        ConfigurationSession session = configurations.get(new Lease(job.id(), job.workerToken()));
        if (session != null) synchronized (session) { session.closed = true; }
    }

    private void requireSubmissions(OutlineJob job) {
        OutlineWholeEpisodeProgress.requireOpen(job);
        store.requireRunning(job);
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("大纲阶段已中断");
        ConfigurationSession session = configurations.get(new Lease(job.id(), job.workerToken()));
        if (session != null && session.closed) throw new CancellationException("本轮大纲已关闭后续模型提交");
    }

    private Mono<StartedAgentRun> start(OutlineJob job, String key, ConfigurationSession session, AiChatReqVO request) {
        if (session == null) {
            requireSubmissions(job);
            return cancellation.start(job, () -> {
                requireSubmissions(job);
                return startConfigured(job, key, request, null);
            });
        }
        synchronized (session) {
            requireSubmissions(job);
            return cancellation.start(job, () -> {
                requireSubmissions(job);
                return startConfigured(job, key, request, session.fingerprint);
            });
        }
    }

    /** 读取断开不代表模型停止；保留配额，直到原持久运行真正终止。 */
    @Scheduled(fixedDelay = 1000, initialDelay = 1000)
    public void reconcileModelBudget() {
        modelSlots.forEach((conversation, slot) -> {
            if (slot.admissionPending.get()) return;
            try {
                AgentRun current = runs.selectAuthorizedPreferredRootByConversation(conversation, slot.userId);
                if (current == null || !AgentRunStatus.valueOf(current.getStatus()).isActive()) releaseSlot(conversation, slot);
            } catch (RuntimeException failure) {
                log.warn("Outline model budget reconciliation pending [failure={}]", safeFailureSummary(failure));
            }
        });
    }

    private ModelSlot reserveSlot(OutlineJob job, String key, String conversation, boolean admissionPending) {
        ModelSlot previous = modelSlots.get(conversation);
        if (previous != null) return previous;
        OutlineModelRequestBudget.Permit permit = budget.acquire(() -> requireSubmissions(job));
        ModelSlot fresh = new ModelSlot(job.userId(), permit, new AtomicBoolean(admissionPending));
        previous = modelSlots.putIfAbsent(conversation, fresh);
        if (previous != null) { permit.close(); return previous; }
        log.info("Outline model budget admitted [job={}, step={}, waitMs={}, active={}]",
                job.id(), key, permit.waitMs(), permit.activeAtAdmission());
        return fresh;
    }

    private void releaseSlot(String conversation, ModelSlot slot) {
        if (slot != null && modelSlots.remove(conversation, slot)) slot.permit.close();
    }

    /** 执行策略来自持久任务，普通请求的category/context不能开启32图入口。 */
    private Mono<StartedAgentRun> startConfigured(OutlineJob job, String key, AiChatReqVO request,
            String expectedConfiguration) {
        if (usesWholeEpisodeInputs(job, key) || (OutlineProjectVideoExtraction.frame(job)
                && request.getMultimodalInputs() != null && !request.getMultimodalInputs().isEmpty()))
            return pipelines.startOutlineWholeEpisode(request, job.userId(), expectedConfiguration);
        return expectedConfiguration == null ? pipelines.start(request, job.userId())
                : pipelines.start(request, job.userId(), expectedConfiguration);
    }

    static boolean usesWholeEpisodeInputs(OutlineJob job, String key) {
        return "original".equals(job.kind())
                && "whole-episode-v1".equals(job.payload().path("executionMode").asText())
                && key != null && key.matches("whole-(?:transcribe|original|review|repair)-[1-9][0-9]*(?:-.+)?");
    }

    private AiChatReqVO requestFor(OutlineJob job) {
        return new AiChatReqVO().setProjectId(job.projectId()).setModelId(job.modelId())
                .setAgentType("video_outline").setCategory("outline-workflow")
                .setEnabledSkills(skillsFor(job.kind())).setEnabledTools(List.of()).setToolExecutionMode("DEFAULT");
    }

    public JsonNode run(OutlineJob job, String key, String message, List<AiMultimodalInputVO> inputs,
            UnaryOperator<JsonNode> validator) {
        return run(job, key, message, inputs, validator, validator);
    }

    public JsonNode run(OutlineJob job, String key, String message, List<AiMultimodalInputVO> inputs,
            UnaryOperator<JsonNode> responseValidator, UnaryOperator<JsonNode> checkpointValidator) {
        try (var scope = cancellation.enter(job)) {
            String retryInstruction = "";
            for (int retry = 0; ; retry++) {
                requireSubmissions(job);
                try {
                    return runStage(job, key, message + retryInstruction, inputs, responseValidator, checkpointValidator);
                } catch (RetryableStageFailure failure) {
                    if (retry == MAX_AUTOMATIC_RETRIES) {
                        log.warn("Outline stage automatic retries exhausted [job={}, step={}, retries={}, failure={}]",
                                job.id(), key, retry, failure.diagnostic);
                        throw new BusinessException(failure.getCode(), failure.getMessage()
                                + "（已自动重试" + retry + "次，进度已保留）");
                    }
                    requireSubmissions(job);
                    log.warn("Outline stage automatic retry [job={}, step={}, retry={}, limit={}, failure={}]",
                            job.id(), key, retry + 1, MAX_AUTOMATIC_RETRIES, failure.diagnostic);
                    String retryProgress = OutlineWorkflowFailureDetail.stage(key) + "："
                            + (failure.invalidResponse ? "正在修正结果格式（" : failure.connectionFailure
                            ? "暂时无法连接模型服务，稍后自动重试（" : "模型阶段暂未完成，正在自动重试（")
                            + (retry + 1) + "/" + MAX_AUTOMATIC_RETRIES + "）";
                    if (!OutlineWholeEpisodeProgress.publish(job, retryProgress)) store.progress(job, retryProgress);
                    if (failure.invalidResponse) retryInstruction = """

                            本次为JSON格式纠错重试：上一完整响应未通过JSON或当前阶段字段校验，未被接受。
                            重新根据以上原始材料和当前阶段契约返回完整结果，不增加剧情。只输出一个JSON对象，根对象结束后立即停止。
                            检查所有对象与数组的嵌套、逗号、双引号及转义；不得在根对象结束后追加notes或任何其他字段。
                            当前阶段若返回original或replacement大纲，episodes中同一集只能有一个对象，summary、synopsis、content必须同在该对象中且均为字符串；不得把同一集的字段拆成多条对象，不拼接上一错误响应。只返回本阶段要求的集号。
                            当前阶段若为quality_repair，根键只能为kind、episode、fields、notes；所有授权正文和events/characters均放入fields，notes只在根级出现一次。
                            当前阶段若为quality_review，每条draftQuote必须逐字出自当前draft的field对应字段，不能借其他字段、旧稿或notes；仅missing_development可用空引用。定位错误应重新审核，不伪造引用。
                            """ + (failure.validationFeedback == null ? "" : "应用字段校验反馈：" + failure.validationFeedback + "\n");
                    if (failure.connectionFailure) pauseConnectionRetry(job, retry + 1);
                    else pauseBeforeRetry(job, retry + 1);
                }
            }
        }
    }

    /** 保持在线程停止登记范围内退避，停止或租约变化时不再提交下一次请求。 */
    void pauseBeforeRetry(OutlineJob job, int retry) {
        requireSubmissions(job);
        try { Thread.sleep(1000L * retry); }
        catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new CancellationException("大纲阶段自动重试已中断");
        }
        requireSubmissions(job);
    }

    /** 连接尚未建立时给上游恢复时间；错开并发集数的重试，保持原有两次重试上限。 */
    void pauseConnectionRetry(OutlineJob job, int retry) {
        long delay = OutlineWorkflowFailureDetail.connectionRetryDelayMillis(retry,
                ThreadLocalRandom.current().nextLong(5_000));
        long deadline = System.nanoTime() + Duration.ofMillis(delay).toNanos();
        do {
            requireSubmissions(job);
            long remaining = deadline - System.nanoTime();
            if (remaining <= 0) break;
            try { Thread.sleep(Math.min(250L, Math.max(1L, remaining / 1_000_000))); }
            catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new CancellationException("大纲阶段自动重试已中断");
            }
        } while (true);
        requireSubmissions(job);
    }

    private JsonNode runStage(OutlineJob job, String key, String message, List<AiMultimodalInputVO> inputs,
            UnaryOperator<JsonNode> validator, UnaryOperator<JsonNode> checkpointValidator) {
        requireSubmissions(job);
        ConfigurationSession session = configurations.get(new Lease(job.id(), job.workerToken()));
        String expectedConfiguration = session == null ? null : session.fingerprint;
        if (expectedConfiguration != null) requireConfiguration(job, expectedConfiguration);
        OutlineWorkflowStore.Step previous = store.step(job.id(), key);
        if (previous != null && previous.status().equals("completed")) {
            return checkpointValidator.apply(previous.result().deepCopy());
        }
        AgentRun priorRun = previous == null || previous.status().equals("failed") ? null
                : runs.selectAuthorizedPreferredRootByConversation(previous.conversationId(), job.userId());
        // 服务重启后已终止的模型运行不可继续重放；只重新请求这个未完成阶段。
        boolean failedRun = priorRun != null && (AgentRunStatus.FAILED.name().equals(priorRun.getStatus())
                || AgentRunStatus.CANCELLED.name().equals(priorRun.getStatus()));
        String conversation = previous == null || previous.status().equals("failed") || failedRun
                ? UUID.randomUUID().toString().replace("-", "") : previous.conversationId();
        long started = System.nanoTime();
        AgentRun existing = runs.selectAuthorizedPreferredRootByConversation(conversation, job.userId());
        ModelSlot slot = existing == null || AgentRunStatus.valueOf(existing.getStatus()).isActive()
                ? reserveSlot(job, key, conversation, existing == null) : null;
        AtomicBoolean admissionPending = slot == null ? new AtomicBoolean() : slot.admissionPending;
        AtomicBoolean terminalCancelled = new AtomicBoolean();
        boolean validatingCompleteResult = false;
        boolean retainBudget = slot != null && existing != null;
        boolean attemptedAdmission = false;
        try {
            requireSubmissions(job);
            store.saveStep(job, key, conversation, "running", null);
            Flux<AiChatStreamRespVO> events;
            if (existing == null) {
                AiChatReqVO request = requestFor(job).setConversationId(conversation)
                        .setTitle(job.payload().path("title").asText() + " · " + key).setMessage(message)
                        .setMultimodalInputs(inputs);
                admissionPending.set(true);
                retainBudget = true;
                attemptedAdmission = true;
                Mono<StartedAgentRun> admission;
                try {
                    CompletableFuture<StartedAgentRun> future = start(job, key, session, request).toFuture();
                    future.whenComplete((ignored, failure) -> admissionPending.set(false));
                    admission = Mono.fromFuture(future, true);
                } catch (RuntimeException | Error failure) {
                    admissionPending.set(false);
                    throw failure;
                }
                events = admission
                        .flatMap(admitted -> {
                            store.requireRunning(job);
                            return queries.requireAuthorizedRun(admitted.runId(), job.userId());
                        })
                        .flatMapMany(authorized -> replay.replayThenLive(authorized.getRunId(), 0)
                                .concatMap(event -> queries.project(authorized, event)));
            } else {
                retainBudget = slot != null;
                events = queries.requireAuthorizedRun(existing.getRunId(), job.userId())
                        .flatMapMany(authorized -> replay.replayThenLive(authorized.getRunId(), 0)
                                .concatMap(event -> queries.project(authorized, event)));
            }
            StringBuilder text = new StringBuilder();
            AtomicReference<String> replyId = new AtomicReference<>();
            AtomicBoolean done = new AtomicBoolean();
            events.filter(event -> event.getParentToolCallId() == null)
                    .takeUntil(event -> List.of("DONE", "ERROR", "CANCELLED").contains(event.getOutputType()))
                    .doOnNext(event -> {
                        if (event.getParentToolCallId() != null) return;
                        // 同一运行的 SDK 重试会更换 replyId；新回复必须独立校验，不能拼接或回退到旧稿。
                        String nextReplyId = event.getReplyId();
                        if (nextReplyId != null && !nextReplyId.isBlank()
                                && !nextReplyId.equals(replyId.getAndSet(nextReplyId))) {
                            text.setLength(0);
                        }
                        if ("CONTENT".equals(event.getOutputType()) && event.getContent() != null) {
                            text.append(event.getContent());
                            if (text.length() > 2_000_000) throw new BusinessException(502, "模型返回内容超出处理上限");
                        }
                        if ("DONE".equals(event.getOutputType())) done.set(true);
                        if ("CANCELLED".equals(event.getOutputType())) terminalCancelled.set(true);
                        if ("ERROR".equals(event.getOutputType()) || terminalCancelled.get())
                            throw new BusinessException(502, OutlineWorkflowFailureDetail.stage(key) + "：模型阶段未完成，可以重试");
                    }).then().block(Duration.ofMinutes(35));
            if (!done.get()) throw new BusinessException(502, OutlineWorkflowFailureDetail.stage(key) + "：模型没有返回完整结果");
            retainBudget = false;
            releaseSlot(conversation, slot);
            validatingCompleteResult = true;
            if (text.isEmpty()) throw new BusinessException(502, OutlineWorkflowFailureDetail.stage(key) + "：模型没有返回完整结果");
            JsonNode result = validateCompleteResponse(validator,
                    mapper.reader().with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS).readTree(text.toString()));
            validatingCompleteResult = false;
            if (expectedConfiguration != null) requireConfiguration(job, expectedConfiguration);
            store.saveStep(job, key, conversation, "completed", result);
            log.info("Outline stage completed [job={}, step={}, elapsedMs={}, replay={}]", job.id(), key,
                    (System.nanoTime() - started) / 1_000_000, existing != null);
            return result;
        } catch (Exception exception) {
            // 尚未调用入场时的取消不能留下一个永远等待入场的配额。
            if (existing == null && !attemptedAdmission) admissionPending.set(false);
            // 先判断持久运行，停止/断流时不能把仍在执行的请求从全局预算中移走。
            // 入场可能在查询返回null后才完成，必须保留查询前仍在入场的事实。
            boolean pendingAtQuery = admissionPending.get();
            AgentRun current = runs.selectAuthorizedPreferredRootByConversation(conversation, job.userId());
            boolean active = current != null && AgentRunStatus.valueOf(current.getStatus()).isActive();
            boolean admissionUnsettled = pendingAtQuery || admissionPending.get();
            retainBudget = active || admissionUnsettled;
            store.requireRunning(job); // 停止后不能把检查点改为 failed 或覆盖已保存结果。
            if (exception instanceof CancellationException cancelled) throw cancelled;
            // 若运行仍在后台执行，保留会话以便重放；明确失败或内容校验失败才换新会话。
            // 模型已完成后的读取/持久化故障仍重放原会话；只有完整结果的解析或校验失败才换新会话。
            boolean replayableCompleted = current != null && AgentRunStatus.COMPLETED.name().equals(current.getStatus())
                    && (!validatingCompleteResult || interrupted(exception));
            store.saveStep(job, key, conversation, active || replayableCompleted || admissionUnsettled ? "running" : "failed", null);
            log.warn("Outline stage incomplete [job={}, step={}, elapsedMs={}, active={}, failure={}]", job.id(), key,
                    (System.nanoTime() - started) / 1_000_000, active, safeFailureSummary(exception));
            BusinessException exposed;
            boolean connectionFailure = !validatingCompleteResult
                    && OutlineWorkflowFailureDetail.connectionFailure(exception, current);
            if (connectionFailure) exposed = new BusinessException(502,
                    OutlineWorkflowFailureDetail.stage(key) + "：暂时无法连接模型服务，可以重试");
            else if (!validatingCompleteResult && OutlineWorkflowFailureDetail.modelTimeout(current))
                exposed = new BusinessException(502, OutlineWorkflowFailureDetail.stage(key) + "：模型服务响应超时，可以重试");
            else if (exception instanceof BusinessException business) exposed = business;
            else {
                String failure = exception instanceof JsonProcessingException ? "模型返回无效JSON：" : "模型阶段执行失败：";
                exposed = new BusinessException(502, failure + OutlineWorkflowFailureDetail.stage(key) + "，已保存进度，可重试");
            }
            if (!admissionUnsettled && !terminalCancelled.get() && retryable(exception, current, validatingCompleteResult))
                throw new RetryableStageFailure(exposed, safeFailureSummary(exception), validatingCompleteResult, connectionFailure,
                        validatingCompleteResult && exception instanceof BusinessException ? exception.getMessage() : null);
            throw exposed;
        } finally {
            if (!retainBudget) releaseSlot(conversation, slot);
        }
    }

    /** 仅完整模型响应的字段契约失败可纠错；输入、配置、HTTP和已保存检查点不经过此边界。 */
    private static JsonNode validateCompleteResponse(UnaryOperator<JsonNode> validator, JsonNode response) {
        try {
            return validator.apply(response);
        } catch (BusinessException invalidResponse) {
            if (!List.of(400, 422).contains(invalidResponse.getCode())) throw invalidResponse;
            throw new ModelResponseContractFailure(invalidResponse);
        }
    }

    private static final class ModelResponseContractFailure extends BusinessException {
        private ModelResponseContractFailure(BusinessException original) {
            super(502, original.getMessage());
            initCause(original);
        }
    }

    private static boolean retryable(Throwable failure, AgentRun current, boolean validatingCompleteResult) {
        if (interrupted(failure)) return false;
        // 终态事件不带结构化错误码，使用对应持久运行的错误码判断，绝不打印原始 provider 消息。
        if (current != null) {
            if (AgentRunStatus.CANCELLED.name().equals(current.getStatus())
                    || AgentRunStatus.CANCEL_REQUESTED.name().equals(current.getStatus())) return false;
            String code = current.getErrorCode();
            if (code != null && !code.isBlank() && !List.of(AgentRuntimeErrorCode.MODEL_TIMEOUT.name(),
                    AgentRuntimeErrorCode.AGENTSCOPE_INTERNAL_ERROR.name(), AgentRuntimeErrorCode.OWNER_LOST.name(),
                    AgentRuntimeErrorCode.HARNESS_CAPACITY_EXHAUSTED.name()).contains(code)) return false;
            // 现有运行层会把 provider 异常归为 INTERNAL；只读取明确状态特征，不记录消息正文。
            if (current.getErrorMessage() != null
                    && PERMANENT_PROVIDER_FAILURE.matcher(current.getErrorMessage()).find()) return false;
        }
        boolean transientFailure = false;
        for (Throwable cause = failure; cause != null; cause = cause.getCause()) {
            if (cause instanceof CancellationException || cause instanceof SQLException) return false;
            if (cause instanceof BusinessException business) {
                boolean schemaFailure = failure instanceof ModelResponseContractFailure
                        && cause == failure.getCause() && List.of(400, 422).contains(business.getCode());
                if (!schemaFailure && !List.of(429, 502, 503, 504).contains(business.getCode())) return false;
                transientFailure = true;
            }
            if (cause instanceof IOException || cause instanceof TimeoutException) transientFailure = true;
            if (cause.getCause() == cause) break;
        }
        return transientFailure;
    }

    private static final class RetryableStageFailure extends BusinessException {
        private final String diagnostic;
        private final boolean invalidResponse;
        private final boolean connectionFailure;
        private final String validationFeedback;
        private RetryableStageFailure(BusinessException failure, String diagnostic, boolean invalidResponse,
                boolean connectionFailure, String validationFeedback) {
            super(failure.getCode(), failure.getMessage());
            this.diagnostic = diagnostic;
            this.invalidResponse = invalidResponse;
            this.connectionFailure = connectionFailure;
            this.validationFeedback = validationFeedback;
        }
    }

    private static boolean interrupted(Throwable failure) {
        if (Thread.currentThread().isInterrupted()) return true;
        Throwable current = failure;
        for (int depth = 0; current != null && depth < 8; depth++, current = current.getCause()) {
            if (current instanceof InterruptedException) return true;
        }
        return false;
    }

    private record Lease(String jobId, String workerToken) { }
    private record ModelSlot(long userId, OutlineModelRequestBudget.Permit permit, AtomicBoolean admissionPending) { }
    private static final class ConfigurationSession {
        private final String fingerprint;
        private volatile boolean closed;
        private ConfigurationSession(String fingerprint) { this.fingerprint = fingerprint; }
    }

    private List<String> skillsFor(String kind) {
        String taskSkill = switch (kind) {
            case "original" -> "video-outline-extract";
            case "replacement" -> "video-outline-replace";
            default -> throw new BusinessException(400, "不支持的大纲任务类型");
        };
        return List.of("video-outline-workflow", taskSkill);
    }

    /** 只记录异常类型、SQL错误码与代码位置，不记录可能含密钥或原文的异常消息。 */
    static String safeFailureSummary(Throwable failure) {
        List<String> types = new ArrayList<>();
        Throwable current = failure;
        String sql = "";
        for (int depth = 0; current != null && depth < 8; depth++) {
            types.add(current.getClass().getSimpleName());
            if (current instanceof SQLException database) {
                String state = database.getSQLState();
                sql = ", sqlState=" + (state != null && state.matches("[A-Z0-9]{5}") ? state : "unknown")
                        + ", databaseCode=" + database.getErrorCode();
            }
            if (current.getCause() == current || current.getCause() == null) break;
            current = current.getCause();
        }
        String location = "unknown";
        if (current != null) for (StackTraceElement frame : current.getStackTrace()) {
            if (frame.getClassName().startsWith("com.stonewu.fusion.")) {
                location = frame.getClassName() + "." + frame.getMethodName() + ":" + frame.getLineNumber();
                break;
            }
        }
        return String.join(" -> ", types) + sql + ", location=" + location;
    }
}
