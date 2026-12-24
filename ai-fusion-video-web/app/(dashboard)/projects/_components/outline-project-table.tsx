"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { Loader2, Download, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { OutlineJobControls } from "@/components/outline-workflow/outline-job-controls";
import type { ReplacementSource } from "@/components/outline-workflow/automatic-replacement";
import type { Project } from "@/lib/api/project";
import { resolveMediaUrl } from "@/lib/api/client";
import { outlineDownloadName } from "@/lib/outline-download";
import { isFailedProjectVideo, projectVideoIssue } from "@/lib/outline-review-draft";
import {
  isOutlineJobActive,
  isPreviousOutlineVersion,
  OUTLINE_JOB_LABELS,
  type OutlineJobSummary,
  type OutlineWorkflowRow,
} from "@/lib/api/outline-workflow";
import {
  OUTLINE_PROJECT_COLUMNS,
  OutlineProjectTableFrame,
} from "./outline-project-table-frame";
import { ReplacementWorkbookCell } from "./replacement-workbook-cell";
import { cn } from "@/lib/utils";

interface TableProps {
  initialProjectId?: number | null;
  projects: Project[];
  byProject: ReadonlyMap<number, OutlineWorkflowRow>;
  uploading: ReadonlyMap<number, string>;
  busyIds: number[];
  actionErrors: Readonly<Record<number, string>>;
  onDismissError: (projectId: number) => void;
  replacementReady: boolean;
  onAuto: (source: ReplacementSource) => void;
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
        size={variant === "ghost" ? "xs" : "sm"}
        disabled={disabled}
        onClick={() => document.getElementById(id)?.click()}
      >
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
  uploadStatus,
  children,
}: {
  job: OutlineJobSummary;
  projectName: string;
  onPreview: TableProps["onPreview"];
  onJobChanged: TableProps["onJobChanged"];
  onDiscard: TableProps["onDiscard"];
  busy: boolean;
  uploadStatus?: string;
  children?: ReactNode;
}) {
  const failedVideo = isFailedProjectVideo(job);
  const previousVersion = isPreviousOutlineVersion(job) && !!job.fileUrl;
  const reviewing = job.status === "needs_review";
  const status = uploadStatus ?? (job.mappingReviewRequired ? "待核对集数" : reviewing ? "待复核" : OUTLINE_JOB_LABELS[job.status]);
  return (
    <div className="min-w-0">
      <div className="flex min-h-6 flex-wrap items-center gap-x-2 pl-3">
        <p role="status" className={cn(
          "text-xs leading-5 tabular-nums text-muted-foreground",
          (isOutlineJobActive(job) || uploadStatus) && "font-medium text-foreground",
          (reviewing || job.mappingReviewRequired) && "font-medium text-[var(--cinnabar)]",
          job.status === "failed" && "text-destructive",
        )}>
          {job.kind === "replacement" && <>{job.replacementMode === "auto" ? "自动替换" : "按表替换"} · </>}
          {status}
        </p>
        {children}
      </div>
      {!uploadStatus && job.progress && !["completed", "stopped", "cancelled", "needs_review"].includes(job.status) && job.progress !== OUTLINE_JOB_LABELS[job.status] && (
        <p className="pb-1 pl-3 text-xs leading-5 wrap-anywhere text-muted-foreground">
          {job.progress}
        </p>
      )}
      {job.error && !reviewing && (
        <p className="pb-1 pl-3 text-xs leading-5 whitespace-pre-wrap wrap-anywhere text-destructive">
          {failedVideo ? projectVideoIssue(job.error) : job.error}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {(failedVideo || job.fileUrl || job.status === "completed" || job.replacementMode === "auto" || reviewing) && (
          <Button
            variant={job.mappingReviewRequired ? "outline" : "link"}
            size="sm"
            disabled={busy}
            onClick={() => onPreview(job.id)}
          >
            {failedVideo ? "查看详情" : job.mappingReviewRequired ? "核对集数" : previousVersion ? "查看已保存版本" : job.status === "completed" ? "查看大纲" : "查看进度"}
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
                download={outlineDownloadName(job.kind === "replacement" ? `${projectName}-替换稿` : projectName)}
              />
            }
          >
            <Download aria-hidden="true" />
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

export function OutlineProjectTable({
  initialProjectId = null,
  projects,
  byProject,
  uploading,
  busyIds,
  actionErrors,
  onDismissError,
  replacementReady,
  onAuto,
  onUpload,
  onPreview,
  onJobChanged,
  onDiscard,
  onDelete,
}: TableProps) {
  return (
    <OutlineProjectTableFrame initialProjectId={initialProjectId}>
      <table className="jm-project-table w-full table-fixed text-left">
        <caption className="sr-only">
          项目、原文大纲、替换方式和替换稿
        </caption>
        <colgroup>
          <col className="w-[23%]" /><col className="w-[24%]" />
          <col className="w-[29%]" /><col className="w-[24%]" />
        </colgroup>
        <thead className="sr-only">
          <tr>
            {OUTLINE_PROJECT_COLUMNS.map((label) => (
              <th key={label} scope="col">{label}</th>
            ))}
          </tr>
        </thead>
        {projects.map((project) => {
          const row = byProject.get(project.id);
          const busy = busyIds.includes(project.id);
          const uploadStatus = uploading.get(project.id);
          const active =
            isOutlineJobActive(row?.original) ||
            isOutlineJobActive(row?.replacement) ||
            row?.original?.status === "draft";
          const original = row?.original;
          const replacement = row?.replacement;
          const importButton = !active && !uploadStatus && (
            <UploadWorkbook id={`original-${project.id}`}
              label={original ? "重新导入" : "导入原文大纲"} disabled={busy}
              variant={original ? "ghost" : "outline"} onFile={(file) => onUpload(project, "original", file)} />
          );
          const blocked = busy ? "项目正在处理，请稍候"
            : original?.status !== "completed" ? "请先提取或导入原稿"
            : active ? "当前任务完成后可再次替换" : null;
          const selected = project.id === initialProjectId;
          return (
            <tbody key={project.id} data-project-id={project.id}
              className={cn("scroll-mt-12 border-b border-border/40", selected && "bg-accent/40")}>
              <tr className="transition-colors duration-150 hover:bg-muted/30 focus-within:bg-muted/30 motion-reduce:transition-none">
                <th scope="row" className="items-center px-3 py-2 align-middle font-normal @4xl:py-3 @4xl:pl-0">
                  <div className="flex min-w-0 items-center gap-2">
                    <Link data-project-title href={`/projects?project=${project.id}`}
                      aria-current={selected ? "true" : undefined}
                      className={cn("studio-title text-lg leading-6 font-semibold wrap-anywhere underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
                        selected && "text-[var(--cinnabar)] underline")}>
                      {project.name}
                    </Link>
                    {busy && <Loader2 aria-label="正在处理文件" className="size-4 shrink-0 animate-spin motion-reduce:animate-none" />}
                  </div>
                  <div className="flex items-center gap-2">
                    <time dateTime={project.createTime} title="创建日期" className="text-xs tabular-nums text-muted-foreground">{project.createTime.slice(0, 10)}</time>
                    <Button variant="destructive-ghost" size="icon-sm" title="删除项目" aria-label={`删除项目 ${project.name}`}
                      disabled={busy || active} onClick={() => onDelete(project)}><Trash2 aria-hidden="true" /></Button>
                  </div>
                  {actionErrors[project.id] && (
                    <div className="flex flex-wrap items-center gap-2">
                      <p role="alert" className="text-xs leading-5 wrap-anywhere text-destructive">{actionErrors[project.id]}</p>
                      <Button variant="ghost" size="xs" onClick={() => onDismissError(project.id)}>关闭提示</Button>
                    </div>
                  )}
                </th>
                <td data-label="原文大纲" className="px-3 py-2 align-middle @4xl:py-3 @4xl:pl-0">
                  {original ? (
                    <JobCell job={original} projectName={project.name} uploadStatus={uploadStatus} {...{ onPreview, onJobChanged, onDiscard, busy }}>
                      {importButton}
                    </JobCell>
                  ) : uploadStatus ? (
                    <p role="status" className="pl-3 text-sm leading-8 tabular-nums">{uploadStatus}</p>
                  ) : importButton}
                </td>
                <ReplacementWorkbookCell
                  projectId={project.id} projectName={project.name} replacementFile={row?.replacementFile}
                  blockedReason={blocked ?? (replacementReady ? null : "请完善替换设置")}
                  allowAuto={!blocked} autoPlan={replacement?.replacementMode === "auto"}
                  onAuto={() => {
                    if (original && !blocked) onAuto({ projectId: project.id, name: project.name, originalJobId: original.id });
                  }}
                  onFile={(file) => onUpload(project, "replacement", file)}
                />
                <td data-label="替换稿" className="px-3 py-2 align-middle @4xl:px-0 @4xl:py-3">
                  {replacement?.sourceJobId && original && replacement.sourceJobId !== original.id && (
                    <p className="pl-3 text-xs leading-5 text-destructive">基于较早的原稿，可重新替换。</p>
                  )}
                  {replacement ? (
                    <JobCell job={replacement} projectName={project.name} {...{ onPreview, onJobChanged, onDiscard, busy }} />
                  ) : <p className="pl-3 text-sm leading-8 text-muted-foreground"><span aria-hidden="true">—</span><span className="sr-only">尚未生成替换大纲</span></p>}
                </td>
              </tr>
            </tbody>
          );
        })}
      </table>
    </OutlineProjectTableFrame>
  );
}
