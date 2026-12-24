"use client";

import { Loader2, Play, RotateCcw, Square } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  canStopOutlineJob,
  type OutlineJobSummary,
} from "@/lib/api/outline-workflow";
import { useExtractionUploadState } from "./extraction-upload-provider";

export function OutlineJobControls({
  job,
  disabled = false,
  onChanged,
}: {
  job: OutlineJobSummary;
  disabled?: boolean;
  onChanged?: () => Promise<void> | void;
}) {
  const { jobActions } = useExtractionUploadState();
  const pending = jobActions.pending[job.id]?.action;
  const stopping = job.status === "stopping" || pending === "stop";
  const stopped = job.status === "stopped";
  const retryable = stopped || job.status === "failed";
  if (!canStopOutlineJob(job) && !stopping && !retryable) return null;
  let label = stopped ? "继续" : retryable ? "重试" : "停止";
  if (stopping) label = "停止中…";
  else if (pending === "retry") label = stopped ? "继续中…" : "重试中…";
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={disabled || stopping || !!pending}
      aria-busy={stopping || !!pending}
      title={
        retryable
          ? "从已保存的进度继续处理"
          : "停止处理，保留已完成进度和文件"
      }
      onClick={() => {
        if (retryable) void jobActions.retry(job, onChanged);
        else void jobActions.stop(job, onChanged);
      }}
    >
      {stopping || pending ? (
        <Loader2
          aria-hidden="true"
          className="animate-spin motion-reduce:animate-none"
        />
      ) : stopped ? (
        <Play aria-hidden="true" />
      ) : retryable ? (
        <RotateCcw aria-hidden="true" />
      ) : (
        <Square aria-hidden="true" />
      )}
      <span aria-live="polite">{label}</span>
    </Button>
  );
}
