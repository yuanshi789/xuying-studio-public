"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  ArrowUp,
  FolderOpen,
  SlidersHorizontal,
  FileSpreadsheet,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useConfirm } from "@/components/ui/confirm-dialog";
import { outlineWorkflowApi } from "@/lib/api/outline-workflow";
import { toastApiError } from "@/lib/api/toast-api-error";
import { ModelSetupHint } from "@/components/outline-workflow/automatic-replacement";
import { useOutlineModels } from "@/components/outline-workflow/use-outline-models";
import {
  extractionDescription,
  extractionFileIssue,
  projectExtraction,
} from "@/app/(dashboard)/projects/[id]/outlines/_lib/outline-model-selection";
import {
  WorkflowSettings,
  validTolerance,
} from "@/components/outline-workflow/workflow-settings";
import { useExtractionUpload } from "./use-extraction-upload";
import { EpisodeInventory } from "./episode-inventory";
import { useFolderDropZone } from "./use-folder-drop-zone";
import { cn } from "@/lib/utils";
import { ExtractionTaskStatus } from "@/components/outline-workflow/extraction-task-status";

export function ExtractionComposer() {
  const input = useRef<HTMLInputElement | null>(null);
  const [settingsOpen, setSettingsOpen] = useState<boolean | null>(null);
  const [discarding, setDiscarding] = useState(false);
  const { confirm } = useConfirm();
  const models = useOutlineModels("extract");
  const upload = useExtractionUpload();
  const { tolerance, setTolerance, modelId, setModelId } = upload;
  useEffect(() => {
    if (modelId === null && models.modelId !== null) setModelId(models.modelId);
  }, [models.modelId, modelId, setModelId]);
  const local = models.capabilities?.projectVideo;
  const selected = models.models.find((model) => model.id === modelId);
  // 继续上传必须遵循任务创建时的模型，不能用当前工作台默认值判断文件大小。
  const savedModels = upload.job && models.models.filter((model) => model.code === upload.job?.executionModel);
  const source = savedModels ? (savedModels.length === 1 ? savedModels[0] : undefined) : selected;
  const extraction = projectExtraction(source, models.capabilities);
  const invalidFile = local && upload.videos.find(({ file }) => extractionFileIssue(file, extraction));
  const canChoose = !!models.models.length && !upload.job;
  const showSettings = canChoose && (settingsOpen ?? !selected);
  const modelLabel = upload.job ? upload.job.executionModel || "沿用原任务"
    : selected?.code || (models.loading ? "加载中…" : "尚未选择");
  const disabled = upload.busy || upload.restoring || upload.readingFolder || discarding;
  const discard = async () => {
    const job = upload.job;
    if (!job || disabled) return;
    if (!(await confirm({
      title: "放弃此次上传",
      description: "结束此次上传。已上传的视频保留至少 24 小时，之后按每日计划清理。",
      confirmText: "放弃上传",
    }))) return;
    setDiscarding(true);
    try {
      upload.syncJob(await outlineWorkflowApi.discard(job.id));
    } catch (cause) {
      toastApiError(cause, "放弃上传失败");
    } finally {
      setDiscarding(false);
    }
  };
  const dropZone = useFolderDropZone({
    disabled,
    onDrop: (dataTransfer) => void upload.dropFiles(dataTransfer),
  });
  const inProgress = upload.job && upload.job.status !== "draft" && !upload.busy;
  const editing = !!(upload.job || upload.videos.length || upload.unsupported.length || upload.restoring || upload.busy);
  const selectFolder = () => input.current?.click();
  const restriction = extraction ? extractionDescription(extraction)
    : !local ? "按文件名自动识别集号"
    : upload.job ? "请使用原任务的 MP4 文件夹"
    : "可先选择 MP4 文件夹，再按提取模型核对单集限制。";
  const setupHint = !models.loading && !!models.capabilities && !models.models.length && !upload.job && (
    <ModelSetupHint mode="提取" frameInput={!!models.capabilities?.projectFrameModelIds} />
  );
  return (
    <section
      aria-label="视频文件夹上传区" aria-describedby={inProgress ? undefined : "outline-folder-hint"}
      aria-busy={upload.readingFolder || upload.busy}
      {...(!inProgress && dropZone.handlers)}
      className={cn("min-w-0", dropZone.dragging && "outline-2 outline-dashed outline-ring outline-offset-4")}
    >
      <header className="border-b border-border/50 pb-5">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <h1 className="studio-page-title">大纲工作台</h1>
          <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2">
            {!editing ? <Button disabled={disabled} onClick={selectFolder}>
              <FolderOpen className="max-[360px]:hidden" />选择视频文件夹
            </Button> : <Button onClick={upload.newSession}>
              <FolderOpen className="max-[360px]:hidden" />上传另一部
            </Button>}
            <Button variant="outline" nativeButton={false} render={<Link href="/projects?create=1" />}>
              <FileSpreadsheet className="max-[360px]:hidden" />导入原文大纲
            </Button>
          </div>
        </div>
        {!editing && <div id="outline-folder-hint" className="mt-2 text-sm leading-6 text-muted-foreground">
          {dropZone.dragging ? <p role="status">松开鼠标，读取整部剧的视频</p> : setupHint || (
            <p role="status">可直接拖入视频文件夹{models.capabilities && (extraction || !local) ? ` · ${restriction}` : ""}</p>
          )}
          {models.error && <p role="alert" className="text-destructive">{models.error}</p>}
          {upload.error && <p role="alert" className="text-destructive">{upload.error}</p>}
        </div>}
      </header>
      <input
        id="outline-video-folder" aria-label="全集视频文件夹"
        ref={(node) => { input.current = node; node?.setAttribute("webkitdirectory", ""); }}
        className="sr-only" tabIndex={-1} type="file" multiple disabled={disabled || !!inProgress}
        onChange={(event) => {
          upload.selectFiles(Array.from(event.target.files ?? []));
          event.target.value = "";
        }}
      />
      {inProgress ? <div className="mt-8"><ExtractionTaskStatus /></div> : editing && (
        <div className="grid items-start gap-6 border-b border-border/50 py-6 @4xl:grid-cols-[minmax(0,1fr)_minmax(18rem,.65fr)] @4xl:gap-x-12">
        <div className="min-w-0 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Label htmlFor="outline-project-title">项目名称</Label>
            <Button variant="ghost" size="sm" disabled={disabled} onClick={selectFolder}>
              <FolderOpen />{upload.videos.length ? "重新选择" : "选择文件夹"}
            </Button>
          </div>
          <Input id="outline-project-title" className="rounded-lg bg-card" placeholder="输入剧名" value={upload.title}
            onChange={(event) => upload.setTitle(event.target.value)} disabled={disabled || !!upload.job} />
          <p id="outline-folder-hint" role="status" className="break-words text-sm text-muted-foreground">
            {dropZone.dragging ? "松开鼠标，读取视频文件夹" : upload.videos.length
              ? `已选择 ${upload.videos.length} 集 · ${(upload.videos.reduce((sum, video) => sum + video.file.size, 0) / 1048576).toFixed(1)} MiB · ${upload.videos[0].relativePath.split("/")[0]}`
              : upload.readingFolder ? "正在读取文件夹…" : "请选择原视频文件夹继续上传。"}
          </p>
          <EpisodeInventory
            videos={upload.videos}
            onChange={upload.setVideos}
            assignments={upload.assignments}
            ignored={upload.ignored}
            unsupported={upload.unsupported}
            disabled={disabled}
          />

          {(upload.status || upload.restoring) && (
            <div role="status" className="space-y-2 text-sm">
              <div className="flex items-start justify-between gap-3">
                <p>{upload.restoring ? "正在恢复任务…" : upload.status}</p>
                {upload.busy && <span className="shrink-0 font-medium tabular-nums text-primary">{Math.round(upload.percent)}%</span>}
              </div>
              {upload.busy && (
                <>
                  <progress aria-label="视频上传进度" max={100} value={upload.percent} className="h-1.5 w-full accent-primary" />
                  <p className="text-xs leading-6 text-muted-foreground">
                    上传时请保持此标签页打开，可切换任务或站内页面。
                  </p>
                </>
              )}
            </div>
          )}
          {invalidFile && <p role="alert" className="break-words text-sm text-destructive">
            {invalidFile.file.name}：{extractionFileIssue(invalidFile.file, extraction)}
          </p>}
          {upload.error && <p role="alert" className="text-sm text-destructive">{upload.error}</p>}
        </div>

        <div className="min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0">
              <p className="break-words text-xs leading-6 text-muted-foreground">字数浮动 ±{tolerance || "—"}%</p>
              <p className="break-words text-xs leading-6 text-muted-foreground">
                提取模型 <span className="font-medium text-foreground">{modelLabel}</span>
              </p>
            </div>
            <Button
              variant="ghost"
              size="sm"
              disabled={disabled || !canChoose}
              onClick={() => setSettingsOpen(!showSettings)}
              aria-expanded={showSettings}
            >
              <SlidersHorizontal />提取设置
            </Button>
          </div>
          {local && <p role="status" className="mt-1 text-xs leading-5 text-muted-foreground">
            {!selected && canChoose ? "请选择提取模型，系统将按模型核对单集限制。" : restriction}
          </p>}
          {setupHint}
          {showSettings && (
            <div className="animate-in fade-in slide-in-from-top-2 mt-4 space-y-3 duration-200 motion-reduce:animate-none">
              <WorkflowSettings
                id="extraction"
                label="提取模型"
                {...{ tolerance }}
                onToleranceChange={setTolerance}
                models={models.models}
                capabilities={models.capabilities}
                modelId={selected?.id ?? null}
                onModelChange={upload.setModelId}
                disabled={disabled || !!upload.job}
              />
              <p className="text-xs leading-6 text-muted-foreground">
                模板字数：剧情简介 50 字、剧情梗概 200 字、本集内容 500 字。
              </p>
            </div>
          )}
          {models.error && <p role="alert" className="mt-3 text-sm text-destructive">{models.error}</p>}
          {!validTolerance(tolerance) && (
            <p role="alert" className="mt-3 text-sm text-destructive">字数浮动请输入 0–99 的整数。</p>
          )}
        </div>

        {!upload.busy && <footer className="flex flex-wrap items-center justify-between gap-3 @4xl:col-span-2">
          {upload.job ? (
            <Button variant="ghost" disabled={disabled} onClick={() => void discard()}>
              {discarding ? "正在结束…" : "放弃上传"}
            </Button>
          ) : <span />}
          <Button
            onClick={() => void upload.start(upload.modelId, tolerance)}
            disabled={
              disabled ||
              upload.invalid ||
              !!invalidFile ||
              !models.capabilities ||
              (!upload.job && (!selected || (local && !extraction))) ||
              !upload.title.trim() ||
              !validTolerance(tolerance)
            }
          >
            <ArrowUp />
            {upload.job ? "继续上传并提取" : "开始提取"}
          </Button>
        </footer>}
      </div>)}
    </section>
  );
}
