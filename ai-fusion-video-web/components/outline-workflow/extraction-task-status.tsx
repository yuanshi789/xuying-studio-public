"use client";

import Link from "next/link";
import { CheckCircle2, FileSpreadsheet, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { rejectedVideoDraft } from "@/lib/outline-review-draft";
import {
  isOutlineJobActive,
  OUTLINE_JOB_LABELS,
} from "@/lib/api/outline-workflow";
import { useExtractionUploadState } from "./extraction-upload-provider";
import { OutlineJobControls } from "./outline-job-controls";
import { OutlinePipelineProgressView } from "./outline-pipeline-progress";

export function ExtractionTaskStatus() {
  const upload = useExtractionUploadState();
  const job = upload.job;
  if (!job) return null;
  const active = isOutlineJobActive(job);
  const progress = !["completed", "stopped", "cancelled"].includes(job.status)
    && job.progress !== OUTLINE_JOB_LABELS[job.status] ? job.progress : null;
  const error = upload.error || (rejectedVideoDraft(job) ? null : job.error);
  const hasDetails = Boolean(progress || active || error);
  return (
    <section
      aria-label="原文大纲提取进度"
      className="animate-in fade-in space-y-6 duration-300 motion-reduce:animate-none"
    >
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 space-y-2">
          <h2 className="break-words studio-title text-2xl font-bold leading-tight tracking-wide text-foreground">{upload.title}</h2>
        </div>
        <p role="status" className={cn(
            "flex w-fit shrink-0 items-center gap-2 rounded-full px-3 py-1.5 text-xs font-medium",
            job.status === "completed"
              ? "bg-success text-success-foreground"
              : job.status === "failed"
                ? "bg-destructive/10 text-destructive"
                : active
                  ? "bg-accent text-primary"
                  : "bg-muted text-muted-foreground",
          )}>
            {active ? (
              <Loader2 className="size-4 animate-spin motion-reduce:animate-none" />
            ) : job.status === "completed" ? (
              <CheckCircle2 className="size-4" />
            ) : (
              <FileSpreadsheet className="size-4" />
            )}
            {OUTLINE_JOB_LABELS[job.status]}
        </p>
      </header>
      {job.pipelineProgress && <OutlinePipelineProgressView value={job.pipelineProgress} running={job.status === "running"} completed={job.status === "completed"}
        runKey={`${job.id}:${job.previewIdentity?.runId ?? ""}:${job.previewIdentity?.revision ?? ""}`} />}
      {hasDetails && <div className="space-y-3 rounded-lg border border-border/20 bg-background/70 p-4">
        {progress && (
          <p role="status" className="break-words text-sm leading-6 text-foreground">{progress}</p>
        )}
        {active && job.status !== "stopping" && (
          <p className="text-xs leading-6 text-muted-foreground">
            {job.status === "queued" ? "等待执行名额，轮到后自动开始。" : "任务在后台继续，可关闭页面。"}
          </p>
        )}
        {error && (
          <p role="alert" className="break-words text-sm leading-6 text-destructive">
            {error}
          </p>
        )}
      </div>}
      <div className="flex flex-wrap gap-2">
        <OutlineJobControls job={job} />
        <Button nativeButton={false} render={<Link href={`/projects?project=${job.projectId}`} />}>
          查看项目
        </Button>
      </div>
    </section>
  );
}
