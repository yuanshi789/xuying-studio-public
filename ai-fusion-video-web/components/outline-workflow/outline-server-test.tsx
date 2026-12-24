"use client";

import { useEffect, useState } from "react";
import { http } from "@/lib/api/client";
import { getApiErrorMessage } from "@/lib/api/api-error";
import type { OutlineServerTest } from "@/lib/api/outline-pipeline";
import { OutlinePreview } from "./outline-preview";
import { durationText, OutlinePipelineProgressView } from "./outline-pipeline-progress";
import { ExecutionConfigView } from "./execution-config-view";

export function OutlineServerTestPanel() {
  const [data, setData] = useState<OutlineServerTest | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    const poll = async () => {
      try {
        const next = await http.get<never, OutlineServerTest | null>("/api/outline/server-test", { signal: controller.signal });
        if (active) {
          setData(next); setError(null);
          setStale(!!next && ["running", "queued", "stopping"].includes(next.status)
            && Date.now() - Date.parse(next.snapshotAt) > 20000);
        }
      } catch (cause) { if (active) setError(getApiErrorMessage(cause)); }
      finally { if (active) timer = setTimeout(poll, 3000); }
    };
    void poll();
    return () => { active = false; clearTimeout(timer); controller.abort(); };
  }, []);
  if (!data && !error) return null;
  return <section id="server-test" aria-label="服务器真实测试" className="scroll-mt-24 space-y-5 rounded-xl border border-border/30 bg-card p-5 sm:p-6">
    <header className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 className="text-lg font-semibold">服务器实测{data ? ` · ${data.title}` : ""}</h2>
      <ExecutionConfigView value={data?.executionManifest} />
    </header>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {data && <>
      <p role="status" className="text-sm">{data.progress}</p>
      <OutlinePipelineProgressView value={data.pipelineProgress} running={data.status === "running"} completed={data.status === "completed" && !!data.fileUrl} />
      {stale && <p role="alert" className="text-sm text-destructive">运行状态暂未更新，正在重新连接；下方保留最近一次真实结果。</p>}
      {data.issues.map((issue, index) => <p key={index} role="alert" className="break-words text-sm text-destructive">{issue}</p>)}
      <p className="text-xs leading-6 text-muted-foreground">当前测试范围：前{data.pipelineProgress.totalEpisodes}集。之前各轮实际处理累计 {durationText(data.priorActiveSeconds)}，本轮另计。</p>
      {data.result?.episodes.length ? <OutlinePreview result={data.result} />
        : <p className="text-sm text-muted-foreground">第一集生成后在这里显示。</p>}
      {data.fileUrl && <a href={data.fileUrl} className="text-sm text-primary underline underline-offset-4">下载大纲 Excel</a>}
    </>}
  </section>;
}
