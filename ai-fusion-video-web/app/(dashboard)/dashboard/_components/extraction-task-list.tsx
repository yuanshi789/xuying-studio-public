"use client";

import { Check, Clock3, Loader2 } from "lucide-react";
import { useExtractionUploadState } from "@/components/outline-workflow/extraction-upload-provider";
import { OUTLINE_JOB_LABELS, type OutlineWorkflowRow } from "@/lib/api/outline-workflow";
import type { Project } from "@/lib/api/project";
import { cn } from "@/lib/utils";

export function ExtractionTaskList({
  projects,
  rows,
  loading,
  error,
}: {
  projects: Project[];
  rows: OutlineWorkflowRow[];
  loading: boolean;
  error: string | null;
}) {
  const upload = useExtractionUploadState();
  const selectedId = upload.job?.id;
  const projectsById = new Map(projects.map((project) => [project.id, project]));
  const local = upload.sessions.filter((session) =>
    (session.job?.status !== "completed" || session.id === upload.activeSessionId)
    && (session.title || session.videoCount || session.job || session.busy || session.readingFolder || session.restoring),
  );
  const localJobIds = new Set(local.map((session) => session.job?.id));
  const tasks = rows.flatMap((row) => {
    const project = projectsById.get(row.projectId);
    const job = row.original;
    if (!project || !job || job.status === "cancelled" || localJobIds.has(job.id)) return [];
    if (job.status === "completed" && job.id !== selectedId) return [];
    return [{ project, job }];
  }).sort((a, b) => a.project.id - b.project.id);
  const jobs = [...local.flatMap((session) => session.job ? [session.job] : []), ...tasks.map(({ job }) => job)];
  const running = jobs.filter((job) => ["running", "needs_review"].includes(job.status)).length;
  const queued = jobs.filter((job) => job.status === "queued").length;
  const uploading = upload.sessions.filter((session) => session.busy && !session.queued).length;
  const waiting = upload.sessions.filter((session) => session.queued).length;
  const taskClass = (selected: boolean) => cn(
    "flex h-full w-full flex-wrap items-baseline gap-x-6 gap-y-1 px-3 py-3 text-left transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring motion-reduce:transition-none",
    selected ? "bg-accent" : "hover:bg-muted/60",
  );

  if (!tasks.length && !local.length) return null;
  return (
    <section aria-labelledby="extraction-tasks-title" className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-baseline gap-3">
          <h2 id="extraction-tasks-title" className="text-base font-semibold">提取任务</h2>
          <p className="text-xs text-muted-foreground">
            {[
              uploading && `${uploading} 部上传中`, waiting && `${waiting} 部等待上传`,
              running && `${running} 部处理中`, queued && `${queued} 部排队`,
            ].filter(Boolean).join(" · ")}
          </p>
        </div>
      </header>
      <ul aria-label="提取任务列表" className="divide-y divide-border/40 border-y border-border/50">
        {local.map((session) => {
          const selected = session.id === upload.activeSessionId;
          const job = session.job;
          const progress = job?.pipelineProgress;
          const active = session.busy || session.readingFolder || session.restoring
            || ["running", "stopping", "needs_review"].includes(job?.status ?? "");
          const label = session.queued ? "等待上传"
            : session.busy ? `上传中 ${Math.round(session.percent)}%`
              : session.readingFolder ? "正在读取文件夹"
                : session.restoring ? "正在恢复"
                  : job ? OUTLINE_JOB_LABELS[job.status]
                    : "待开始上传";
          return (
            <li key={session.id}>
              <button type="button" aria-pressed={selected} onClick={() => upload.selectSession(session.id)} className={taskClass(selected)}>
                <span className="flex min-w-0 basis-full items-start gap-2 sm:basis-1/3">
                  <span className="break-words text-sm font-semibold leading-6">{session.title || "新剧上传"}</span>
                  {selected && <Check className="mt-1 size-4 shrink-0 text-primary" aria-label="当前查看" />}
                </span>
                <span className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                  {active && !session.queued && <Loader2 className="size-3.5 animate-spin motion-reduce:animate-none" aria-hidden="true" />}
                  {(session.queued || (!session.busy && job?.status === "queued")) && <Clock3 className="size-3.5" aria-hidden="true" />}
                  <span className={session.error || job?.status === "failed" ? "text-destructive" : undefined}>{session.error && !session.busy ? "上传或更新失败，点击查看" : label}</span>
                </span>
                {session.busy ? (
                  <span className="text-xs text-muted-foreground">{session.status}</span>
                ) : progress && progress.totalEpisodes > 0 ? (
                  <span className="text-xs tabular-nums text-muted-foreground">
                    读取 {progress.videoReadCount}/{progress.totalEpisodes} · 大纲 {progress.generatedCount}/{progress.totalEpisodes}
                  </span>
                ) : null}
              </button>
            </li>
          );
        })}
        {tasks.map(({ project, job }) => {
          const selected = job.id === selectedId;
          const progress = job.pipelineProgress;
          const active = ["running", "stopping", "needs_review"].includes(job.status);
          return (
            <li key={job.id}>
              <button type="button" aria-pressed={selected} onClick={() => void upload.restoreJob(job.id)} className={taskClass(selected)}>
                <span className="flex min-w-0 basis-full items-start gap-2 sm:basis-1/3">
                  <span className="break-words text-sm font-semibold leading-6">{project.name}</span>
                  {selected && <Check className="mt-1 size-4 shrink-0 text-primary" aria-label="当前查看" />}
                </span>
                <span className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                  {active && <Loader2 className="size-3.5 animate-spin motion-reduce:animate-none" aria-hidden="true" />}
                  {job.status === "queued" && <Clock3 className="size-3.5" aria-hidden="true" />}
                  <span className={job.status === "failed" ? "text-destructive" : undefined}>{OUTLINE_JOB_LABELS[job.status]}</span>
                  {job.status === "queued" && <span>等待执行名额</span>}
                </span>
                {progress && progress.totalEpisodes > 0 && (
                  <span className="text-xs tabular-nums text-muted-foreground">
                    读取 {progress.videoReadCount}/{progress.totalEpisodes} · 大纲 {progress.generatedCount}/{progress.totalEpisodes}
                  </span>
                )}
              </button>
            </li>
          );
        })}
      </ul>
      {loading && !tasks.length && !local.length && <p role="status" className="text-sm text-muted-foreground">正在加载任务…</p>}
      {error && <p role="alert" className="text-xs text-destructive">任务列表更新失败，正在重试：{error}</p>}
      {upload.hasUploads && <p className="text-xs text-muted-foreground">可继续添加其他剧，同时上传最多 3 部；切换任务不影响上传。</p>}
    </section>
  );
}
