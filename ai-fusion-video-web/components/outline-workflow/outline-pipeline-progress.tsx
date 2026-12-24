"use client";

import { Check, CircleAlert, Clock3, Loader2 } from "lucide-react";
import { useEffect, useState } from "react";
import { advanceOutlinePipelineClock, formatOutlineEpisodeError, outlinePipelineTiming, type OutlinePipelineClock, type OutlinePipelineProgress } from "@/lib/api/outline-pipeline";
import { cn } from "@/lib/utils";

export const pipelineSteps = [
  { key: "read-video", label: "读取视频" },
  { key: "write-outline", label: "生成大纲" },
  { key: "build-core", label: "汇总事件与人物" },
  { key: "export", label: "导出表格" },
] as const;

export function durationText(seconds: number) {
  const minutes = Math.floor(Math.max(0, seconds) / 60);
  const remainder = Math.floor(Math.max(0, seconds) % 60);
  return minutes >= 60 ? `${Math.floor(minutes / 60)}小时${minutes % 60}分${remainder}秒` : `${minutes}分${remainder}秒`;
}

function OutlinePipelineTiming({ value, running }: { value: OutlinePipelineProgress; running: boolean }) {
  const [clock, setClock] = useState<OutlinePipelineClock | null>(null);
  const { elapsedSeconds, currentRunElapsedSeconds } = value;
  useEffect(() => {
    if (!running) return;
    const update = () => {
      const observedAt = performance.now();
      setClock((previous) => advanceOutlinePipelineClock(previous,
        { elapsedSeconds, currentRunElapsedSeconds }, observedAt));
    };
    const initial = window.setTimeout(update, 0);
    const interval = window.setInterval(update, 1000);
    return () => { window.clearTimeout(initial); window.clearInterval(interval); };
  }, [running, elapsedSeconds, currentRunElapsedSeconds]);
  const timing = running && clock ? clock : outlinePipelineTiming(value);
  return <>
    <span className="text-muted-foreground">本轮用时 {durationText(timing.currentRunSeconds)}</span>
    {timing.cumulativeSeconds !== undefined && <span className="text-muted-foreground">该流程累计 {durationText(timing.cumulativeSeconds)}</span>}
  </>;
}

export function OutlinePipelineProgressView({ value, running, completed = false, runKey }: {
  value: OutlinePipelineProgress; running: boolean; completed?: boolean; runKey?: string;
}) {
  const steps = value.stage === "build-cast-index"
    ? [{ key: "build-cast-index", label: "建立人物索引" }, ...pipelineSteps.slice(1)] : pipelineSteps;
  const timingRunning = running && !completed;
  // Prefer the server's run identity; elapsed differences can vary with float precision.
  const priorSeconds = value.currentRunElapsedSeconds === undefined ? 0 : value.elapsedSeconds - value.currentRunElapsedSeconds;
  const timingKey = `${runKey ?? `${value.startedAt}:${priorSeconds.toFixed(3)}`}:${timingRunning}`;
  const done = (index: number) => completed || (index === 0 ? value.stage !== "build-cast-index" && value.videoReadCount === value.totalEpisodes
    : index === 1 ? value.generatedCount === value.totalEpisodes
    : index === 2 ? value.stage === "export" || value.stage === "completed" : false);
  const processing = (stage: string, index: number) => running && !done(index)
    && (value.stage === stage || (["read-video", "write-outline"].includes(stage)
      && value.episodeStages.some((row) => row.stage === stage)));
  return <div className="@container space-y-4">
    <ul aria-label="提取进度" className="grid grid-cols-2 gap-x-4 gap-y-4 @2xl:grid-cols-4">
      {steps.map((step, index) => {
        const active = processing(step.key, index);
        const count = step.key === "read-video" ? value.videoReadCount
          : step.key === "write-outline" ? value.generatedCount : undefined;
        return <li key={step.key} data-state={done(index) ? "completed" : active ? "processing" : "pending"}
          title={step.key === "write-outline" ? "已完成的大纲数量；处理中包含等待和生成" : undefined}
          className="flex min-w-0 items-start gap-3">
          <span className={cn("flex size-7 shrink-0 items-center justify-center rounded-lg text-xs tabular-nums",
            done(index) || active ? "bg-primary/10 text-primary" : "bg-muted/50 text-muted-foreground")}>
            {done(index) ? <Check className="size-4" aria-hidden="true" />
              : active ? <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden="true" />
                : index + 1}
          </span>
          <span className="min-w-0 space-y-1">
            <span className={cn("block text-sm font-medium leading-5", active ? "text-primary" : "text-foreground")}>{step.label}</span>
            <span className="block text-xs leading-5 text-muted-foreground tabular-nums">
              {count !== undefined ? <><strong className="font-medium text-foreground">{count}</strong> / {value.totalEpisodes} 集<span className="sr-only">，{done(index) ? "已完成" : active ? "正在处理" : "等待处理"}</span></>
                : done(index) ? "已完成" : active ? "正在处理" : "等待处理"}
            </span>
          </span>
        </li>;
      })}
    </ul>
    {!completed && <p className="text-xs leading-6 text-muted-foreground">先读取开头几集建立人物关联，再边读边生成。大纲处理中包含等待和生成。</p>}
    <p className="flex flex-wrap gap-x-6 gap-y-2 text-sm tabular-nums">
      <OutlinePipelineTiming key={timingKey} value={value} running={timingRunning} />
      {value.transportRetryCount > 0 && <span className="text-muted-foreground">网络重试 {value.transportRetryCount} 次</span>}
    </p>
    {value.episodeStages.length > 0 && <ul aria-label="各集处理状态"
      className="grid grid-cols-2 gap-2 @sm:grid-cols-3 @xl:grid-cols-4 @2xl:grid-cols-5 @3xl:grid-cols-6 @5xl:grid-cols-7">
      {value.episodeStages.map((row) => {
        const generated = ["completed", "generated"].includes(row.stage);
        const failed = row.stage === "failed";
        const stageLabel = pipelineSteps.find((step) => step.key === row.stage)?.label;
        const inProgress = !generated && !failed && (row.stage === "build-cast-index" || !!stageLabel);
        const label = generated ? "已生成" : failed ? "失败" : row.stage === "write-outline" ? "大纲处理中"
          : row.stage === "build-cast-index" ? "建立人物索引" : stageLabel || "等待处理";
        return <li key={row.episode} data-state={generated ? "completed" : failed ? "failed" : inProgress ? "processing" : "pending"}
          title={formatOutlineEpisodeError(row.error) || (row.stage === "write-outline" ? "已读取，等待或正在生成" : undefined)}
          className={cn("min-w-0 rounded-lg border px-3 py-2",
            failed ? "border-destructive/30 bg-destructive/5" : inProgress ? "border-primary/30 bg-primary/5" : "border-border/20 bg-background/70")}>
          <div className="flex items-center justify-between gap-2">
            <span className="text-sm font-medium leading-5 text-foreground tabular-nums">第 {row.episode} 集</span>
            {failed ? <CircleAlert className="size-4 shrink-0 text-destructive" aria-hidden="true" />
              : generated ? <Check className="size-4 shrink-0 text-primary" aria-hidden="true" />
                : inProgress ? <Loader2 className={cn("size-4 shrink-0 text-primary", running && "animate-spin motion-reduce:animate-none")} aria-hidden="true" />
                  : <Clock3 className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />}
          </div>
          <span className={cn("mt-1 block text-xs leading-5", failed ? "text-destructive" : inProgress ? "text-primary" : "text-muted-foreground")}>{label}</span>
        </li>;
      })}
    </ul>}
  </div>;
}
