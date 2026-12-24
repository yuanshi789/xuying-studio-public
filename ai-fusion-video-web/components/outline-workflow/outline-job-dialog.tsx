"use client";

import { useEffect, useEffectEvent, useState } from "react";
import { Download, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { resolveMediaUrl } from "@/lib/api/client";
import { outlineDownloadName } from "@/lib/outline-download";
import { isFailedProjectVideo, rejectedVideoDraft } from "@/lib/outline-review-draft";
import {
  OUTLINE_JOB_LABELS,
  isOutlineJobActive,
  isPreviousOutlineVersion,
  outlineWorkflowApi,
  type OutlineJobDetail,
} from "@/lib/api/outline-workflow";
import { MappingReview } from "./mapping-review";
import { ReplacementPlanView } from "./replacement-plan-view";
import { OutlinePreview } from "./outline-preview";
import { OutlineJobControls } from "./outline-job-controls";
import { RejectedVideoDraft } from "./rejected-video-draft";

export function OutlineJobDialog({
  jobId,
  projectName,
  onClose,
  onChanged,
}: {
  jobId: string | null;
  projectName: string;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [loaded, setJob] = useState<OutlineJobDetail | null>(null);
  const job = loaded?.id === jobId ? loaded : null;
  const [error, setError] = useState<string | null>(null);
  const previousVersion = isPreviousOutlineVersion(job) && !!job?.fileUrl;
  const draft = rejectedVideoDraft(job);
  const [reviewing, setReviewing] = useState(false);
  const [revision, setRevision] = useState(0);
  const notify = useEffectEvent(onChanged);
  useEffect(() => {
    if (!jobId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let polled = false;
    const refresh = async () => {
      try {
        const next = await outlineWorkflowApi.job(jobId, controller.signal);
        if (controller.signal.aborted) return;
        setError(null);
        setJob(next);
        if (polled && !isOutlineJobActive(next)) notify();
        if (!isOutlineJobActive(next) || next.mappingReviewRequired) return;
        polled = true;
        timer = setTimeout(refresh, 3500);
      } catch (cause) {
        if (!controller.signal.aborted) setError(getApiErrorMessage(cause));
      }
    };
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [jobId, revision]);
  return (
    <Dialog
      open={!!jobId}
      onOpenChange={(open) => {
        if (!open) { setError(null); setJob(null); onClose(); }
      }}
    >
      <DialogContent className="flex max-h-[calc(100vh-2rem)] flex-col overflow-hidden rounded-2xl border border-border/30 bg-popover shadow-xl sm:max-w-4xl">
        <DialogHeader className="shrink-0">
          <DialogTitle className="studio-title break-words pr-6 text-2xl leading-snug">{job?.result?.title || projectName || "查看大纲"}</DialogTitle>
          <DialogDescription>
            {job
              ? `${job.kind === "original" ? "原文大纲" : job.replacementMode === "auto" ? "自动替换" : "按表替换"} · ${job.mappingReviewRequired ? "待核对集数" : OUTLINE_JOB_LABELS[job.status]}${previousVersion ? " · 当前显示已保存版本" : ""}`
              : "正在读取任务内容"}
          </DialogDescription>
        </DialogHeader>
        <div className="min-h-0 space-y-5 overflow-y-auto">
          {!job && !error && (
            <Loader2
              aria-label="正在加载"
              className="mx-auto my-6 size-6 animate-spin"
            />
          )}
          {error && (
            <div className="flex flex-wrap items-center gap-2">
              <p role="alert" className="text-sm text-destructive">{error}</p>
              <Button variant="outline" size="sm" onClick={() => {
                setError(null);
                setRevision((value) => value + 1);
              }}>重新读取</Button>
            </div>
          )}
          {job && isFailedProjectVideo(job) && (
            <OutlineJobControls job={job} onChanged={() => {
              setJob(null);
              setRevision((value) => value + 1);
              onChanged();
            }} />
          )}
          {draft && <RejectedVideoDraft draft={draft} />}
          {!draft && job?.error && job.status !== "needs_review" && (
            <p className="whitespace-pre-wrap text-sm leading-6 wrap-anywhere text-destructive">
              {job.error}
            </p>
          )}
          {job?.mappingReviewRequired && job.mapping && job.kind === "replacement" && (
            <MappingReview key={job.id} mapping={job.mapping} busy={reviewing} onSubmit={async (mapping) => {
              if (reviewing) return;
              setReviewing(true);
              setError(null);
              try {
                const next = await outlineWorkflowApi.review(job.id, mapping);
                setJob(next);
                setRevision((value) => value + 1);
                onChanged();
              } catch (cause) {
                setError(getApiErrorMessage(cause));
              } finally {
                setReviewing(false);
              }
            }} />
          )}
          {job?.status === "needs_review" && !job.mappingReviewRequired && (
            <p className="text-sm text-muted-foreground">
              系统正在自动复核并修订，完成后会自动更新结果，请稍候。
            </p>
          )}
          {job?.kind === "replacement" && job.replacementMode === "auto" && <ReplacementPlanView job={job} />}
          {job?.fileUrl && (
            <a
              href={resolveMediaUrl(job.fileUrl)!}
              download={outlineDownloadName(job.kind === "replacement" ? `${projectName}-替换稿` : projectName)}
              className="inline-flex items-center gap-2 text-sm text-primary underline underline-offset-4"
            >
              <Download className="size-4" />
              {previousVersion ? "下载已保存版本 Excel" : "下载 Excel"}
            </a>
          )}
          {!draft && job?.result && job.status !== "completed" && !job.fileUrl && (
            <p className="text-sm font-medium text-destructive">以下为未通过审核的阶段稿，尚不能导出。</p>
          )}
          {!draft && job?.result && <OutlinePreview result={job.result} />}
          {job && !job.result && !job.error && job.status !== "needs_review" && (
            <p className="text-sm text-muted-foreground">
              {job.progress || "任务尚未生成大纲"}
            </p>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
