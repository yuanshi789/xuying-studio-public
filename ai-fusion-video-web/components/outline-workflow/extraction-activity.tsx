"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Loader2, Video } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  isOutlineJobActive,
  OUTLINE_JOB_LABELS,
} from "@/lib/api/outline-workflow";
import { useExtractionUploadState } from "./extraction-upload-provider";
import { OutlineJobControls } from "./outline-job-controls";

export function ExtractionActivity() {
  const upload = useExtractionUploadState();
  const pathname = usePathname();
  const session = upload.sessions.find((value) => value.busy && !value.queued)
    ?? upload.sessions.find((value) => value.busy)
    ?? upload.sessions.find((value) => isOutlineJobActive(value.job))
    ?? upload.sessions.find((value) => value.id === upload.activeSessionId && (value.error || ["draft", "failed"].includes(value.job?.status ?? "")))
    ?? upload.sessions.find((value) => isOutlineJobActive(value.job) || value.error || ["draft", "failed"].includes(value.job?.status ?? ""));
  if (!session) return null;
  const active = session.busy || isOutlineJobActive(session.job);
  const error = session.error || session.job?.error;
  const needsAttention = ["draft", "failed"].includes(session.job?.status ?? "");
  const automaticReview = session.job?.status === "needs_review";
  const uploading = upload.sessions.filter((value) => value.busy && !value.queued).length;
  const waiting = upload.sessions.filter((value) => value.queued).length;
  if (pathname === "/dashboard" || (!active && !needsAttention && !error)) return null;
  return (
    <div
      role="region"
      aria-label="视频提取任务"
      className="shrink-0 border-b border-border/20 bg-card px-5 sm:px-8"
    >
      <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-3 py-2">
        {active ? (
          <Loader2 className="size-4 shrink-0 animate-spin text-primary motion-reduce:animate-none" />
        ) : <Video className="size-4 shrink-0 text-muted-foreground" />}
        <div className="min-w-0 flex-1 text-sm sm:flex sm:items-baseline sm:gap-4" role="status">
          <p className="min-w-0 truncate font-medium sm:max-w-sm sm:shrink-0">
            {session.title || "视频提取"} ·{" "}
            {session.queued ? "等待上传" : session.busy
              ? `上传中 ${Math.round(session.percent)}%`
              : session.job ? OUTLINE_JOB_LABELS[session.job.status] : "需要处理"}
          </p>
          <p role={error ? "alert" : undefined} className="min-w-0 truncate text-xs text-muted-foreground sm:flex-1">
            {upload.hasUploads
              ? `${uploading} 部上传中${waiting ? ` · ${waiting} 部等待上传` : ""} · 可返回添加其他剧`
              : (automaticReview ? "系统正在自动复核并修订，请稍候" : error) || session.job?.progress}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {session.job && !session.busy && <OutlineJobControls job={session.job} />}
          <Button
            variant="outline"
            size="sm"
            nativeButton={false}
            render={<Link href="/dashboard" onClick={() => upload.selectSession(session.id)} />}
          >
            返回查看
          </Button>
        </div>
      </div>
    </div>
  );
}
