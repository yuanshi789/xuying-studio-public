"use client";

import { useEffect } from "react";
import { useExtractionUploadState } from "@/components/outline-workflow/extraction-upload-provider";

export type { AssignedVideo } from "@/components/outline-workflow/use-extraction-upload";

export function useExtractionUpload() {
  const state = useExtractionUploadState();
  const { restoreJob } = state;
  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("resumeJob");
    if (id) void restoreJob(id);
  }, [restoreJob]);
  return state;
}
