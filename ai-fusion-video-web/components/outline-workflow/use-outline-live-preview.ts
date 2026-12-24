"use client";

import { useEffect, useState } from "react";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { isOutlineJobActive, outlineWorkflowApi, type OutlineLivePreview, type OutlineJobStatus } from "@/lib/api/outline-workflow";

export function useOutlineLivePreview(jobId: string | null, status: OutlineJobStatus) {
  const [data, setData] = useState<OutlineLivePreview | null>(null);
  const [error, setError] = useState<{ jobId: string; message: string } | null>(null);
  useEffect(() => {
    if (!jobId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      try {
        const value = await outlineWorkflowApi.preview(jobId, controller.signal);
        if (controller.signal.aborted) return;
        setData(value);
        setError(null);
        if (isOutlineJobActive(value.job)) timer = setTimeout(refresh, 5000);
      } catch (cause) {
        if (controller.signal.aborted) return;
        setError({ jobId, message: getApiErrorMessage(cause) });
        timer = setTimeout(refresh, 10000);
      }
    };
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [jobId, status]);
  return { data: data?.job.id === jobId ? data : null, error: error?.jobId === jobId ? error.message : null };
}
