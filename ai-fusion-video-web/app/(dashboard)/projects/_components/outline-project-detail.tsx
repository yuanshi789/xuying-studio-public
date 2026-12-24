"use client";

import Link from "next/link";
import {
  FileSpreadsheet,
  FolderOpen,
  Loader2,
  Upload,
  Download,
  ExternalLink,
  Trash2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { SafeImage } from "@/components/ui/safe-image";
import { cn } from "@/lib/utils";
import { OutlineJobControls } from "@/components/outline-workflow/outline-job-controls";
import type { Project } from "@/lib/api/project";
import { resolveMediaUrl } from "@/lib/api/client";
import { outlineDownloadName } from "@/lib/outline-download";
import {
  isOutlineJobActive,
  isPreviousOutlineVersion,
  OUTLINE_JOB_LABELS,
  type OutlineJobSummary,
  type OutlineWorkflowRow,
} from "@/lib/api/outline-workflow";
import { ReplacementWorkbookUpload } from "./replacement-workbook-upload";

export interface OutlineProjectDetailProps {
  project: Project;
  number: number;
  row?: OutlineWorkflowRow;
  busy: boolean;
  replacementReady: boolean;
  onUpload: (
    project: Project,
    kind: "original" | "replacement",
    file: File,
  ) => void;
  onPreview: (id: string) => void;
  onJobChanged: () => Promise<void>;
  onDiscard: (job: OutlineJobSummary) => void;
  onDelete: (project: Project) => void;
}

function UploadWorkbook({
  id,
  label,
  disabled,
  onFile,
  variant = "outline",
}: {
  id: string;
  label: string;
  disabled: boolean;
  onFile: (file: File) => void;
  variant?: "outline" | "ghost";
}) {
  return (
    <>
      <input
        id={id}
        aria-label={label}
        type="file"
        accept=".xlsx"
        className="sr-only"
        tabIndex={-1}
        disabled={disabled}
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) onFile(file);
        }}
      />
      <Button
        variant={variant}
        disabled={disabled}
        onClick={() => document.getElementById(id)?.click()}
      >
        <Upload />
        {label}
      </Button>
    </>
  );
}

function JobCell({
  job,
  projectName,
  onPreview,
  onJobChanged,
  onDiscard,
  busy,
}: {
  job: OutlineJobSummary;
  projectName: string;
  onPreview: OutlineProjectDetailProps["onPreview"];
  onJobChanged: OutlineProjectDetailProps["onJobChanged"];
  onDiscard: OutlineProjectDetailProps["onDiscard"];
  busy: boolean;
}) {
  const previousVersion = isPreviousOutlineVersion(job);
  return (
    <div className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <p
          role="status"
          className={cn(
            "inline-flex shrink-0 items-center gap-2 rounded-full bg-muted/50 px-2.5 py-1 text-xs font-medium",
            job.status === "completed" && "bg-success text-success-foreground",
            job.status === "failed" && "bg-destructive/5 text-destructive",
          )}
        >
          {isOutlineJobActive(job) ? (
            <Loader2 className="size-3.5 animate-spin text-primary motion-reduce:animate-none" />
          ) : (
            <FileSpreadsheet className="size-3.5" />
          )}
          {OUTLINE_JOB_LABELS[job.status]}
        </p>
        {job.progress && job.status !== "needs_review" && (
          <p className="min-w-0 break-words text-xs leading-6 text-muted-foreground">
            {job.progress}
          </p>
        )}
      </div>
      {job.status === "needs_review" && (
        <p className="text-xs leading-6 text-muted-foreground">
          系统正在自动复核并修订，完成后会自动更新结果。
        </p>
      )}
      {job.error && job.status !== "needs_review" && (
        <p className="whitespace-pre-wrap break-words text-xs leading-6 text-destructive">
          {job.error}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {(job.fileUrl || job.status === "completed") && (
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => onPreview(job.id)}
          >
            {previousVersion ? "查看已保存版本" : "查看大纲"}
          </Button>
        )}
        {job.fileUrl && (
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={previousVersion ? "下载已保存版本 Excel" : "下载大纲 Excel"}
            title={previousVersion ? "下载已保存版本 Excel" : "下载大纲 Excel"}
            nativeButton={false}
            render={
              <a
                href={resolveMediaUrl(job.fileUrl)!}
                download={outlineDownloadName(projectName)}
              />
            }
          >
            <Download />
          </Button>
        )}
        <OutlineJobControls job={job} disabled={busy} onChanged={onJobChanged} />
        {job.status === "draft" && (
          <>
            <Button
              variant="outline"
              size="sm"
              nativeButton={false}
              render={
                <Link
                  href={`/dashboard?resumeJob=${encodeURIComponent(job.id)}`}
                />
              }
            >
              继续上传
            </Button>
            <Button
              variant="ghost"
              size="sm"
              disabled={busy}
              onClick={() => onDiscard(job)}
            >
              放弃上传
            </Button>
          </>
        )}
      </div>
    </div>
  );
}

export function OutlineProjectDetail({
  project,
  number,
  row,
  busy,
  replacementReady,
  onUpload,
  onPreview,
  onJobChanged,
  onDiscard,
  onDelete,
}: OutlineProjectDetailProps) {
  const active =
    isOutlineJobActive(row?.original) ||
    isOutlineJobActive(row?.replacement) ||
    row?.original?.status === "draft";
  const replacementBlockedReason = busy
    ? "正在上传或处理文件，请稍候"
    : !row?.original || row.original.status !== "completed"
      ? "先完成或导入原版大纲"
      : active
        ? "当前任务完成后可上传新的替换表"
        : !replacementReady
          ? "请先选择替换模型并核对字数浮动"
          : null;
  const updatedAt = new Date(project.updateTime);
  const hasUpdateDate = !Number.isNaN(updatedAt.getTime());

  return (
    <div data-project-id={project.id} className="@container/project-detail min-w-0">
      <header className="space-y-6 border-b border-border/30 pb-6">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0 flex-1 space-y-4">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
              <span className="font-mono tabular-nums">项目 {String(number).padStart(2, "0")}</span>
              {hasUpdateDate && (
                <time dateTime={project.updateTime}>
                  更新于 {updatedAt.toLocaleDateString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" })}
                </time>
              )}
            </div>
            <div className="flex items-start gap-6">
              <div className="min-w-0 flex-1 space-y-3">
                <h2 className="qm-work-title break-words text-4xl leading-tight text-primary sm:text-5xl">
                  {project.name}
                </h2>
                {project.description && (
                  <p className="max-w-2xl whitespace-pre-wrap text-sm leading-6 text-muted-foreground">
                    {project.description}
                  </p>
                )}
              </div>
              {project.coverUrl && (
                <SafeImage
                  src={resolveMediaUrl(project.coverUrl)}
                  alt={`${project.name}封面`}
                  className="hidden aspect-video w-40 shrink-0 rounded-lg object-cover @xl/project-detail:block"
                />
              )}
            </div>
          </div>
          <Button
            variant="destructive-ghost"
            size="icon-sm"
            aria-label={`删除项目 ${project.name}`}
            disabled={busy || active}
            onClick={() => onDelete(project)}
          >
            <Trash2 />
          </Button>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            nativeButton={false}
            render={<Link href={`/projects/${project.id}`} />}
          >
            <FolderOpen />
            进入工作台
          </Button>
          <Button
            variant="ghost"
            size="sm"
            nativeButton={false}
            render={<Link href={`/projects/${project.id}/outlines`} />}
          >
            <ExternalLink />
            大纲工具 / 历史
          </Button>
          {busy && (
            <span role="status" className="inline-flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin motion-reduce:animate-none" />
              正在处理文件
            </span>
          )}
        </div>
      </header>

      <div className="divide-y divide-border/20">
        <section aria-labelledby={`original-title-${project.id}`} className="grid min-w-0 gap-4 py-5 @xl/project-detail:grid-cols-[9rem_minmax(0,1fr)] @xl/project-detail:gap-6">
          <div className="flex items-baseline gap-3">
            <span className="font-mono text-xs tabular-nums text-muted-foreground">01</span>
            <h3 id={`original-title-${project.id}`} className="text-sm font-semibold">原版大纲</h3>
          </div>
          <div className="min-w-0 space-y-3">
            {row?.original ? (
              <JobCell
                job={row.original}
                projectName={project.name}
                {...{ onPreview, onJobChanged, onDiscard, busy }}
              />
            ) : (
              <p className="text-sm leading-6 text-muted-foreground">导入一份 Excel 原稿即可开始。</p>
            )}
            {!active && (
              <UploadWorkbook
                id={`original-${project.id}`}
                label={row?.original ? "导入另一份原稿" : "导入原版大纲"}
                disabled={busy}
                variant={row?.original ? "ghost" : "outline"}
                onFile={(file) => onUpload(project, "original", file)}
              />
            )}
          </div>
        </section>

        <section aria-labelledby={`replacement-title-${project.id}`} className="grid min-w-0 gap-4 py-5 @xl/project-detail:grid-cols-[9rem_minmax(0,1fr)] @xl/project-detail:gap-6">
          <div className="flex items-baseline gap-3">
            <span className="font-mono text-xs tabular-nums text-muted-foreground">02</span>
            <h3 id={`replacement-title-${project.id}`} className="text-sm font-semibold">编剧替换表</h3>
          </div>
          <div className="min-w-0">
            <ReplacementWorkbookUpload
              projectId={project.id}
              projectName={project.name}
              replacementFile={row?.replacementFile}
              blockedReason={replacementBlockedReason}
              onFile={(file) => onUpload(project, "replacement", file)}
            />
          </div>
        </section>

        <section aria-labelledby={`result-title-${project.id}`} className="grid min-w-0 gap-4 pt-5 @xl/project-detail:grid-cols-[9rem_minmax(0,1fr)] @xl/project-detail:gap-6">
          <div className="flex items-baseline gap-3">
            <span className="font-mono text-xs tabular-nums text-muted-foreground">03</span>
            <h3 id={`result-title-${project.id}`} className="text-sm font-semibold">替换后的新稿</h3>
          </div>
          <div className="min-w-0 space-y-3">
            {row?.replacement &&
              row.original &&
              row.replacement.sourceJobId !== row.original.id && (
                <p className="text-xs leading-6 text-muted-foreground">
                  此稿基于此前的原版大纲；上传新替换表可重新生成。
                </p>
              )}
            {row?.replacement ? (
              <JobCell
                job={row.replacement}
                projectName={project.name}
                {...{ onPreview, onJobChanged, onDiscard, busy }}
              />
            ) : (
              <p className="text-sm leading-6 text-muted-foreground">等待替换表，生成后可在这里核对并下载。</p>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
