"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft, FileText, Film, Loader2, Repeat2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { MainContentFrame } from "@/components/dashboard/main-content-frame";
import { cn } from "@/lib/utils";
import { useProject } from "../../project-context";
import type { OutlineMode } from "../_lib/outline-model";
import { useOutlineWorkspace } from "../_lib/use-outline-workspace";
import { OutlineRunStatus } from "./outline-inputs";
import { OutlineMappings } from "./outline-mappings";
import { OutlineResults } from "./outline-results";
import { OutlineHistory } from "./outline-history";
import { OutlineVideoEvidence } from "./outline-video-evidence";
import { OutlineMaterialReview, OutlineSetupPanel } from "./outline-workspace-panels";

export function OutlineWorkbench({ mode }: { mode: OutlineMode }) {
  const params = useParams();
  const projectId = Number(params.id);
  const { project } = useProject();
  const state = useOutlineWorkspace(projectId, project?.name ?? "项目", mode);
  const extracting = mode === "extract";

  return (
    <MainContentFrame width="full">
      <div className="@container space-y-5">
        <header className="space-y-6 border-b border-border/30 pb-4">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0">
              <Link
                href={`/projects/${projectId}/outlines`}
                className="mb-3 inline-flex items-center gap-2 text-xs text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring motion-reduce:transition-none"
              >
                <ArrowLeft className="size-3.5" />
                大纲工作室
              </Link>
              <h1 className="qm-work-title break-words text-3xl text-primary sm:text-4xl">{project?.name ?? "当前作品"}</h1>
            </div>
            <nav aria-label="大纲创作模式" className="flex gap-1 rounded-xl bg-muted/60 p-1">
              {([
                ["extract", "原文提取", Film],
                ["replace", "替换改写", Repeat2],
              ] as const).map(([value, label, Icon]) => (
                <Link
                  key={value}
                  href={`/projects/${projectId}/outlines/${value}`}
                  aria-current={mode === value ? "page" : undefined}
                  className={cn(
                    "inline-flex items-center gap-2 rounded-lg px-4 py-2 text-sm transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring motion-reduce:transition-none",
                    mode === value ? "bg-card font-medium text-primary shadow-sm" : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  <Icon className="size-4" />{label}
                </Link>
              ))}
            </nav>
          </div>
          <nav aria-label="工作区位置" className="flex flex-wrap items-center gap-x-6 gap-y-2 text-xs text-muted-foreground">
            {[
              ["outline-materials", "素材处理"],
              ["outline-settings", "输出设置"],
              ["outline-draft", "稿件与导出"],
              ["outline-history", "历史记录"],
            ].map(([id, label]) => (
              <a
                key={id}
                href={`#${id}`}
                className="transition-colors hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring motion-reduce:transition-none"
              >{label}</a>
            ))}
            <span className="ml-auto font-mono text-muted-foreground">
              {extracting ? `${state.videos.filter((row) => row.selected).length} 集已选` : `${state.source?.episodes.length ?? 0} 集原稿`}
            </span>
          </nav>
        </header>

        {state.error && (
          <div role="alert" className="rounded-lg border border-destructive/30 bg-destructive/5 p-4 text-sm text-destructive">{state.error}</div>
        )}

        <div className="grid items-start gap-6 @4xl:grid-cols-[19rem_minmax(0,1fr)] @6xl:grid-cols-[20rem_minmax(0,1fr)] @6xl:gap-8">
          <OutlineSetupPanel state={state} extracting={extracting} />
          <div className={cn("min-w-0 space-y-6 @4xl:order-2", state.result ? "order-1" : "order-2")}>
            <OutlineRunStatus {...state.run} onCancel={() => void state.cancel()} onReconnect={() => void state.reconnect()} />
            {state.result && (
              <div id="outline-draft" className="scroll-mt-6">
                <OutlineResults
                  result={state.result}
                  source={extracting ? null : state.source}
                  rules={state.rules}
                  busy={state.busy}
                  onExport={state.exportResult}
                  onEdit={state.setResult}
                />
              </div>
            )}
            <OutlineMaterialReview state={state} extracting={extracting} />
            {!extracting && state.replacements && (
              <section className="space-y-4" aria-label="替换规则与生成">
                <OutlineMappings
                  workbook={state.replacements.workbook}
                  mappings={state.mappings}
                  disabled={state.busy}
                  onChange={state.setMappings}
                />
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <p className="text-xs text-muted-foreground">
                    {state.busy ? "系统正在校验替换范围并生成大纲。" : state.result ? "替换大纲已生成，可直接导出。" : "系统会在映射完成后自动生成替换大纲。"}
                  </p>
                  <Button
                    disabled={state.busy || state.run.disconnected || !state.mappings.length || !state.source || !state.modelId || !state.template}
                    onClick={() => void state.replace()}
                  >
                    {state.busy ? <Loader2 className="animate-spin motion-reduce:animate-none" /> : <Repeat2 />}
                    {state.result ? "重新生成替换大纲" : "生成替换大纲"}
                  </Button>
                </div>
              </section>
            )}
            {!state.result && (
              <section
                id="outline-draft"
                className="scroll-mt-6 rounded-xl border border-border/30 bg-card p-6 sm:p-8"
                aria-labelledby="outline-empty-title"
              >
                <div className="flex items-center gap-2 text-xs text-muted-foreground">
                  <FileText className="size-4 text-muted-foreground" />稿件工作区
                </div>
                <h2 id="outline-empty-title" className="qm-work-title mt-6 text-2xl">{state.run.active ? "正在整理故事" : "稿件将在这里展开"}</h2>
                <p className="mt-3 max-w-md text-sm leading-7 text-muted-foreground">
                  {extracting ? "导入视频后，系统会识别集号并开始提取。" : "载入原稿与替换表后，系统会自动识别映射并生成新稿。"}
                </p>
                <a href="#outline-history" className="mt-5 inline-block text-xs text-primary underline underline-offset-4">载入历史稿件</a>
              </section>
            )}
            {extracting && state.preparedEvidence && <OutlineVideoEvidence context={state.preparedEvidence} />}
            <div id="outline-history" className="scroll-mt-6">
              <OutlineHistory
                mode={mode}
                projectId={projectId}
                revision={state.revision}
                disabled={state.busy}
                onLoad={state.loadHistory}
              />
            </div>
          </div>
        </div>
      </div>
    </MainContentFrame>
  );
}
