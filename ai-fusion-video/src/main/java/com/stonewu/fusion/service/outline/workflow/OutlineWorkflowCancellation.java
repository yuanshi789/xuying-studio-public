package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import com.stonewu.fusion.service.ai.run.model.StartedAgentRun;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import reactor.core.publisher.Mono;

import java.time.Duration;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Supplier;

/** 持久停止意图 + 本地在途登记；只有执行线程和真实模型根运行都退出，才显示已停止。 */
@Component
@RequiredArgsConstructor
@Slf4j
public class OutlineWorkflowCancellation {
    @Autowired
    private OutlineCodexClient codex;
    private final OutlineWorkflowStore store;
    private final CancellationCoordinator cancellations;
    private final Map<String, Execution> executions = new ConcurrentHashMap<>();

    public OutlineJob stop(String id) {
        OutlineJob job = store.stop(id);
        if (job.status().equals("stopping")) interrupt(job);
        return job;
    }

    public Scope enter(OutlineJob job) {
        Execution execution = execution(job);
        Thread thread = Thread.currentThread();
        synchronized (execution) {
            store.requireRunning(job);
            if (thread.isInterrupted()) throw new IllegalStateException("大纲任务已中断");
            execution.threads.merge(thread, 1, Integer::sum);
        }
        return () -> {
            synchronized (execution) {
                int count = execution.threads.get(thread);
                if (count == 1) execution.threads.remove(thread);
                else execution.threads.put(thread, count - 1);
            }
        };
    }

    /**
     * 启动订阅不能随读取线程中断而丢弃：入库可能晚于停止请求。
     * 将 admission future 保持登记直到完成，随后持久会话能查到真实根运行并取消。
     */
    public Mono<StartedAgentRun> start(OutlineJob job, Supplier<Mono<StartedAgentRun>> launch) {
        Execution execution = execution(job);
        synchronized (execution) {
            store.requireRunning(job);
            if (Thread.currentThread().isInterrupted()) throw new IllegalStateException("大纲任务已中断");
            execution.starting++;
            CompletableFuture<StartedAgentRun> future;
            try { future = launch.get().toFuture(); }
            catch (RuntimeException | Error failure) { execution.starting--; throw failure; }
            future.whenComplete((started, failure) -> {
                synchronized (execution) { execution.starting--; }
            });
            return Mono.fromFuture(future, true);
        }
    }

    /** 普通失败也先清退在途根运行，避免预取读取失败后仍在服务端消耗请求。 */
    public void quiesceForFailure(OutlineJob job) {
        while (true) {
            store.requireRunning(job);
            if (Thread.currentThread().isInterrupted()) throw new CancellationException("失败收尾已中断");
            boolean busy = false;
            Execution execution = executions.get(key(job));
            if (execution != null) synchronized (execution) {
                busy = execution.starting != 0 || !execution.threads.isEmpty();
            }
            if (!busy) {
                try {
                    for (String runId : store.activeRunIds(job)) {
                        store.requireRunning(job);
                        cancellations.cancel(runId, job.userId()).block(Duration.ofSeconds(10));
                    }
                    store.requireRunning(job);
                    OutlineJob current = store.get(job.id());
                    if (store.activeRunIds(job).isEmpty()) {
                        if (!OutlineCodexClient.enabled(current)
                                || !OutlineCodexNativeVideoProfile.hasValidFrozenSnapshot(current.payload())) return;
                        if (codex.quiesce(current)) {
                            JsonNode executionState = current.payload().path("codexExecution");
                            if (!executionState.path("request").isObject()) return;
                            JsonNode terminal = codex.findControl(executionState.path("request"));
                            if (OutlineAutomaticFailureRecovery.failureCleanupMatches(executionState.path("request"), terminal)) {
                                store.requireRunning(job);
                                store.saveCodexState(job, OutlineAutomaticFailureRecovery.observedFailureCleanup(executionState, terminal), null, null);
                                return;
                            }
                        }
                    }
                } catch (RuntimeException failure) {
                    // 取消设施暂不可用时保留 running 及 worker token，不能提前发布 failed。
                    store.requireRunning(job);
                    log.warn("Outline failure cleanup pending [job={}, failure={}]", job.id(),
                            OutlineWorkflowModelRunner.safeFailureSummary(failure));
                }
            }
            try { Thread.sleep(1000); }
            catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                CancellationException cancelled = new CancellationException("失败收尾已中断");
                cancelled.initCause(interrupted);
                throw cancelled;
            }
        }
    }

    @Scheduled(fixedDelay = 1000, initialDelay = 1000)
    public void reconcile() {
        for (OutlineJob job : store.stopping()) {
            try {
                interrupt(job);
                Execution execution = executions.get(key(job));
                // 等 launch 完整登记执行句柄后再取消，防止取消发生在 root 入库与句柄注册之间。
                if (execution != null) synchronized (execution) {
                    if (execution.starting != 0) continue;
                }
                List<String> active = store.activeRunIds(job);
                for (String runId : active) cancellations.cancel(runId, job.userId()).block(Duration.ofSeconds(10));
                boolean localIdle = false;
                if (execution != null) synchronized (execution) {
                    if (!execution.threads.isEmpty() || execution.starting != 0) continue;
                    localIdle = true;
                }
                // 在所有 admission 回调退出之后再读一次，覆盖 start 与第一次查询交错。
                if (!store.activeRunIds(job).isEmpty()) continue;
                if (OutlineCodexClient.enabled(job)
                        && OutlineCodexNativeVideoProfile.hasValidFrozenSnapshot(job.payload())
                        && !codex.quiesce(job)) continue;
                store.finishStop(job, localIdle);
                if (execution != null && store.get(job.id()).status().equals("stopped")) executions.remove(key(job), execution);
            } catch (RuntimeException failure) {
                log.warn("Outline stop pending [job={}, failure={}]", job.id(), OutlineWorkflowModelRunner.safeFailureSummary(failure));
            }
        }
        // 正常结束的任务无需长期保留线程登记。
        executions.entrySet().removeIf(entry -> {
            Execution execution = entry.getValue();
            synchronized (execution) {
                if (!execution.threads.isEmpty() || execution.starting != 0) return false;
                return !List.of("running", "stopping").contains(store.get(execution.job.id()).status());
            }
        });
    }

    private void interrupt(OutlineJob job) {
        Execution execution = executions.get(key(job));
        if (execution != null) synchronized (execution) { execution.threads.keySet().forEach(Thread::interrupt); }
    }

    private Execution execution(OutlineJob job) {
        return executions.computeIfAbsent(key(job), ignored -> new Execution(job));
    }

    private String key(OutlineJob job) { return job.id() + ":" + job.workerToken(); }

    public interface Scope extends AutoCloseable { @Override void close(); }
    private static final class Execution {
        private final OutlineJob job;
        private final Map<Thread, Integer> threads = new HashMap<>();
        private int starting;
        private Execution(OutlineJob job) { this.job = job; }
    }
}
