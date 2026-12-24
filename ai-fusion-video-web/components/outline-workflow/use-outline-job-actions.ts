"use client";

import { useCallback, useRef, useState } from "react";
import { toast } from "sonner";
import { getApiErrorMessage } from "@/lib/api/api-error";
import {
  canStopOutlineJob,
  OUTLINE_JOB_LABELS,
  outlineWorkflowApi,
  type OutlineJobDetail,
  type OutlineJobSummary,
} from "@/lib/api/outline-workflow";

type JobAction = "stop" | "retry";
type PendingAction = { action: JobAction; projectId: number };

/** Shared above routes so the banner and table cannot submit duplicate controls. */
export function useOutlineJobActions(onUpdated: (job: OutlineJobDetail) => void) {
  const locks = useRef(new Map<string, PendingAction>());
  const [pending, setPending] = useState<Record<string, PendingAction>>({});
  const isPending = useCallback((id: string) => locks.current.has(id), []);
  const control = async (
    job: OutlineJobSummary,
    action: JobAction,
    onChanged?: () => Promise<void> | void,
  ) => {
    if (locks.current.has(job.id)) return;
    if (action === "stop" && !canStopOutlineJob(job)) return;
    if (
      action === "retry" &&
      job.status !== "stopped" &&
      job.status !== "failed"
    )
      return;
    locks.current.set(job.id, { action, projectId: job.projectId });
    setPending(Object.fromEntries(locks.current));
    try {
      const next = await outlineWorkflowApi[action](job.id);
      onUpdated(next);
      toast.success(
        action === "stop"
          ? next.status === "stopped"
            ? "任务已停止，已完成进度和文件已保留"
            : next.status === "stopping"
              ? "已请求停止，正在结束当前处理；已完成进度会保留"
              : `任务状态已更新：${OUTLINE_JOB_LABELS[next.status]}`
          : "任务已重新排队，将从已保存进度继续",
      );
      await onChanged?.();
    } catch (cause) {
      toast.error(getApiErrorMessage(cause));
    } finally {
      locks.current.delete(job.id);
      setPending(Object.fromEntries(locks.current));
    }
  };
  return {
    pending,
    isPending,
    stop: (job: OutlineJobSummary, onChanged?: () => Promise<void> | void) =>
      control(job, "stop", onChanged),
    retry: (job: OutlineJobSummary, onChanged?: () => Promise<void> | void) =>
      control(job, "retry", onChanged),
  };
}
