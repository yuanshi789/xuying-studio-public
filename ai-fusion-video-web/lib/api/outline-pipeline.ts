import type { OutlineResult } from "@/app/(dashboard)/projects/[id]/outlines/_lib/outline-model";
import type { OutlineExecutionManifest } from "./outline-execution";

export interface OutlineEpisodeStageError {
  code?: string;
  message?: string;
}

/**
 * The runner historically exposed a string here, while newer evidence-flow
 * runs retain the structured `{ code, message }` error. Keep both wire
 * formats readable and give the UI one safe human-readable title value.
 */
export function formatOutlineEpisodeError(
  error: string | OutlineEpisodeStageError | null | undefined,
): string | undefined {
  if (typeof error === "string") return error || undefined;
  if (!error || typeof error !== "object") return undefined;
  const code = typeof error.code === "string" ? error.code.trim() : "";
  const message = typeof error.message === "string" ? error.message.trim() : "";
  if (message && code) return `${message}（${code}）`;
  return message || code || undefined;
}

export interface OutlinePipelineProgress {
  startedAt: string;
  stage: string;
  episodeStages: Array<{
    episode: number;
    stage: string;
    updatedAt: string;
    error?: string | OutlineEpisodeStageError | null;
  }>;
  videoReadCount: number;
  generatedCount: number;
  totalEpisodes: number;
  elapsedSeconds: number;
  currentRunElapsedSeconds?: number;
  transportRetryCount: number;
}

export function outlinePipelineTiming(value: Pick<OutlinePipelineProgress,
  "elapsedSeconds" | "currentRunElapsedSeconds">) {
  return {
    currentRunSeconds: value.currentRunElapsedSeconds ?? value.elapsedSeconds,
    cumulativeSeconds: value.currentRunElapsedSeconds !== undefined
      && value.elapsedSeconds > value.currentRunElapsedSeconds ? value.elapsedSeconds : undefined,
  };
}

export interface OutlinePipelineClock {
  observedAt: number;
  currentRunSeconds: number;
  cumulativeSeconds?: number;
}

/** Advance between server snapshots without letting a repeated snapshot rewind the clock. */
export function advanceOutlinePipelineClock(
  previous: OutlinePipelineClock | null,
  value: Pick<OutlinePipelineProgress, "elapsedSeconds" | "currentRunElapsedSeconds">,
  observedAt: number,
): OutlinePipelineClock {
  const timing = outlinePipelineTiming(value);
  const currentRunSeconds = previous
    ? Math.max(timing.currentRunSeconds,
      previous.currentRunSeconds + Math.max(0, observedAt - previous.observedAt) / 1000)
    : timing.currentRunSeconds;
  return {
    observedAt,
    currentRunSeconds,
    cumulativeSeconds: timing.cumulativeSeconds === undefined ? undefined
      : currentRunSeconds + timing.cumulativeSeconds - timing.currentRunSeconds,
  };
}

export interface OutlineServerTest {
  executionManifest?: OutlineExecutionManifest;
  title: string;
  status: string;
  progress: string;
  snapshotAt: string;
  firstStartedAt: string;
  priorActiveSeconds: number;
  pipelineProgress: OutlinePipelineProgress;
  result: OutlineResult | null;
  issues: string[];
  fileUrl: string | null;
}
