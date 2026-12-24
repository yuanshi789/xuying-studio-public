"use client";

import { Film, Layers, Loader2, SlidersHorizontal } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import type { useOutlineWorkspace } from "../_lib/use-outline-workspace";
import { FileChoice, OutlineModelField, OutlineRuleFields, WorkbookInput } from "./outline-inputs";
import { OutlineVideoList } from "./outline-video-list";

type WorkspaceState = ReturnType<typeof useOutlineWorkspace>;
interface PanelProps {
  state: WorkspaceState;
  extracting: boolean;
}

export function OutlineSetupPanel({ state, extracting }: PanelProps) {
  return (
    <aside
      id="outline-settings"
      className={cn("min-w-0 scroll-mt-6 @4xl:order-1 @4xl:border-r @4xl:border-border/30 @4xl:pr-6", state.result ? "order-2" : "order-1")}
      aria-labelledby="outline-settings-title"
    >
      <div className="flex items-center gap-2 pb-4">
        <SlidersHorizontal className="size-4 text-muted-foreground" />
        <h2 id="outline-settings-title" className="text-sm font-semibold">创作设置</h2>
      </div>
      <div className="divide-y divide-border/20">
        <section className="space-y-3 pb-5" aria-labelledby="outline-upload-title">
          <h3 id="outline-upload-title" className="text-sm font-medium">{extracting ? "导入视频" : "导入工作簿"}</h3>
          {extracting ? (
            <>
              <FileChoice id="outline-video-folder" label="全集视频文件夹" directory disabled={state.busy} onFiles={state.chooseVideos} />
              <FileChoice id="outline-video-files" label="或选择多个视频" disabled={state.busy} onFiles={state.chooseVideos} />
              {state.folderNotice && <p role="status" className="text-xs leading-relaxed text-muted-foreground">{state.folderNotice}</p>}
            </>
          ) : (
            <>
              <WorkbookInput
                id="outline-source"
                label="原文大纲（.xlsx）"
                material={state.sourceMaterial}
                disabled={state.busy}
                loading={state.loading === "source"}
                onSelect={(file) => void state.importMaterial(file, "source")}
              />
              <WorkbookInput
                id="outline-replacements"
                label="替换表（.xlsx）"
                material={state.replacements}
                disabled={state.busy}
                loading={state.loading === "replacements"}
                onSelect={(file) => void state.importMaterial(file, "replacements")}
              />
            </>
          )}
        </section>
        <section className="space-y-4 py-5" aria-labelledby="outline-output-title">
          <h3 id="outline-output-title" className="text-sm font-medium">模型与输出</h3>
          <OutlineModelField models={state.models} value={state.modelId} disabled={state.busy} onChange={state.setModelId} />
          <WorkbookInput
            id="outline-template"
            label="输出模板（已默认载入）"
            material={state.template}
            disabled={state.busy}
            loading={state.loading === "template"}
            onSelect={(file) => void state.importMaterial(file, "template")}
          />
          <OutlineRuleFields rules={state.rules} onChange={state.setRules} disabled={state.busy} />
          <div className="space-y-2">
            <Label htmlFor="outline-instructions">补充要求与修订说明</Label>
            <Textarea
              id="outline-instructions"
              value={state.instructions}
              disabled={state.busy}
              onChange={(event) => state.setInstructions(event.target.value)}
              placeholder={extracting ? "剧名、角色别名，或重新提取时需要注意的问题" : "本次重点、需要保留的细节；修改后可重新生成"}
              className="min-h-24 bg-card leading-relaxed"
            />
          </div>
        </section>
        <div className="space-y-3 pt-5">
          {extracting ? (
            <>
              <Button
                className="w-full"
                disabled={state.busy || state.run.disconnected || !state.videos.length || !state.template || !state.modelId}
                onClick={() => void state.extract()}
              >
                {state.busy ? <Loader2 className="animate-spin motion-reduce:animate-none" /> : <Film />}
                {state.partial.length ? "继续提取未完成集" : "开始提取"}
              </Button>
              {state.partial.length > 0 && (
                <Button
                  className="w-full"
                  variant="outline"
                  disabled={state.busy || state.run.disconnected}
                  onClick={() => void state.consolidate()}
                >
                  <Layers />整合已完成的 {state.partial.length} 集
                </Button>
              )}
            </>
          ) : (
            <Button
              className="w-full"
              disabled={state.busy || state.run.disconnected || !state.source || !state.replacements || !state.modelId || !state.template}
              onClick={() => void state.suggestMappings()}
            >
              <Layers />重新自动生成替换大纲
            </Button>
          )}
          <p className="text-xs leading-relaxed text-muted-foreground">{extracting ? "完成项保留，未完成集可继续。" : "上传原文大纲和替换表后，系统会自动识别范围并生成新稿。"}</p>
        </div>
      </div>
    </aside>
  );
}

export function OutlineMaterialReview({ state, extracting }: PanelProps) {
  const count = extracting ? state.videos.length : state.source?.episodes.length ?? 0;
  return (
    <section
      id="outline-materials"
      className="scroll-mt-6"
      aria-labelledby="outline-material-title"
    >
      <div className="flex items-center justify-between gap-4 border-b border-border/30 pb-3">
        <h2 id="outline-material-title" className="text-sm font-semibold">{extracting ? "素材与集号" : "原稿输入"}</h2>
        <span className="font-mono text-xs text-muted-foreground">{count} {extracting ? "个视频" : "集原稿"}</span>
      </div>
      <div className="pt-4">
        {extracting && state.videos.length > 0 ? (
          <OutlineVideoList videos={state.videos} disabled={state.busy} onChange={state.setVideos} />
        ) : !extracting && state.source ? (
          <div className="space-y-4">
            <p className="text-xs text-muted-foreground">{state.source.episodes.length} 集 · {state.source.events.length} 个核心事件 · {state.source.characters.length} 位核心人物</p>
            <div className="divide-y divide-border/20">
              {state.source.episodes.map((row) => (
                <details key={row.episode} className="py-3 first:pt-0 last:pb-0">
                  <summary className="cursor-pointer text-sm font-medium">第 {row.episode} 集</summary>
                  <p className="mt-3 whitespace-pre-wrap text-sm leading-7 text-muted-foreground">{row.summary}</p>
                </details>
              ))}
            </div>
          </div>
        ) : (
          <p className="py-2 text-sm text-muted-foreground">{extracting ? "导入视频后，系统会自动识别集号并显示处理状态。" : "载入原文大纲后，系统会自动整理逐集剧情。"}</p>
        )}
      </div>
    </section>
  );
}
