"use client";

import { createContext, useContext, type ReactNode } from "react";
import { ExtractionUploadRuntime, type ExtractionUploadState } from "./extraction-upload-runtime";

const ExtractionUploadContext = createContext<ExtractionUploadState | null>(null);

function renderState(value: ExtractionUploadState, children: ReactNode) {
  return <ExtractionUploadContext.Provider value={value}>{children}</ExtractionUploadContext.Provider>;
}

/** A new auth scope unmounts every host and aborts all of the previous user's work. */
export function ExtractionUploadProvider({ children, enabled, userId }: {
  children: ReactNode;
  enabled: boolean;
  userId?: number;
}) {
  return <ExtractionUploadRuntime key={`${userId ?? "anonymous"}:${enabled}`}
    enabled={enabled} userId={userId} render={renderState}>{children}</ExtractionUploadRuntime>;
}

export function useExtractionUploadState() {
  const state = useContext(ExtractionUploadContext);
  if (!state) throw new Error("视频上传需要在已登录的工作区内使用");
  return state;
}

export type { ExtractionUploadState, ExtractionUploadSessionSummary } from "./extraction-upload-runtime";
