import { http } from "./client";
import type { OutlinePipelineProgress } from "./outline-pipeline";
import type { OutlineExecutionManifest } from "./outline-execution";
import type { OutlineResult } from "@/app/(dashboard)/projects/[id]/outlines/_lib/outline-model";

export type OutlineJobStatus =
  | "draft"
  | "queued"
  | "running"
  | "stopping"
  | "stopped"
  | "needs_review"
  | "failed"
  | "completed"
  | "cancelled";
export interface OutlineJobSummary {
  executionEngine?: string;
  mappingReviewRequired?: boolean;
  replacementMode?: "auto" | "manual";
  executionManifest?: OutlineExecutionManifest;
  executionModel?: string;
  executionEffort?: string;
  executionSourceModel?: string;
  modelReviewPerformed?: boolean;
  workflowProfile?: string;
  pipelineProgress?: OutlinePipelineProgress;
  id: string;
  projectId: number;
  kind: "original" | "replacement";
  status: OutlineJobStatus;
  progress: string;
  error: string | null;
  fileUrl: string | null;
  sourceJobId: string | null;
  updatedAt: string;
}
export interface WorkflowMappingRow {
  sheetName: string;
  rowNumber: number;
  type: "rule" | "header" | "title" | "note";
  episodes: number[];
  reason: string;
  confidence: "clear" | "ambiguous";
}
export interface WorkflowMapping {
  kind: "mapping";
  rows: WorkflowMappingRow[];
  notes: string[];
}
export interface ReplacementPlan {
  kind: "replacement_plan";
  rules: Array<{ source: string; target: string; reason: string; episodes: number[] }>;
}
export interface OutlineJobDetail extends OutlineJobSummary {
  direction?: string;
  replacementPlan?: ReplacementPlan | null;
  replacementFile?: { name: string; url: string } | null;
  previewIdentity?: { engine: "codex-v1" | "outline-project-video-v1"; runId: string; revision: number; inputFingerprint: string };
  result: (OutlineResult & { rejectedReviewRevision?: number; qualityWarnings?: string[] }) | null;
  mapping: WorkflowMapping | null;
  uploadedEpisodes: number[];
  uploadedVideos: Array<{ episode: number; name: string; size: number }>;
  expectedEpisodes: number[];
}
export interface OutlineWorkflowRow {
  projectId: number;
  original: OutlineJobSummary | null;
  replacement: OutlineJobSummary | null;
  replacementFile: { name: string; url: string } | null;
}

export interface OutlineLivePreview {
  job: OutlineJobDetail;
  episodes: Array<{ result: OutlineResult; updatedAt: string; needsReview: boolean }>;
  unreadableEpisodes: number[];
}

export interface OutlineCapabilities {
  projectVideo: boolean;
  projectVideoModelIds?: number[];
  projectFrameModelIds?: number[];
  maxVideoBytes: number;
  maxFrameVideoBytes?: number;
}

const base = "/api/outline/workflow";
export const outlineWorkflowApi = {
  capabilities: () => http.get<never, OutlineCapabilities>(`${base}/capabilities`),
  preview: (id: string, signal?: AbortSignal) =>
    http.get<never, OutlineLivePreview>(`${base}/jobs/${encodeURIComponent(id)}/preview`, { signal }),
  rows: (signal?: AbortSignal) =>
    http.get<never, OutlineWorkflowRow[]>(`${base}/rows`, { signal }),
  job: (id: string, signal?: AbortSignal) =>
    http.get<never, OutlineJobDetail>(
      `${base}/jobs/${encodeURIComponent(id)}`,
      { signal },
    ),
  createExtraction: (
    projectId: number,
    request: {
      title: string;
      modelId: number;
      tolerancePercent: number;
      episodes: number[];
    },
    signal?: AbortSignal,
  ) =>
    http.post<never, OutlineJobDetail>(
      `${base}/projects/${projectId}/extractions`,
      request,
      { signal },
    ),
  uploadVideo(
    id: string,
    episode: number,
    file: File,
    onProgress?: (percent: number) => void,
    signal?: AbortSignal,
  ) {
    const form = new FormData();
    form.append("file", file, file.name);
    return http.post<never, OutlineJobDetail>(
      `${base}/jobs/${encodeURIComponent(id)}/videos/${episode}`,
      form,
      {
        timeout: 1200000,
        signal,
        onUploadProgress: (event) => {
          if (event.total)
            onProgress?.(Math.round((event.loaded / event.total) * 100));
        },
      },
    );
  },
  start: (id: string, signal?: AbortSignal) =>
    http.post<never, OutlineJobDetail>(
      `${base}/jobs/${encodeURIComponent(id)}/start`,
      undefined,
      { signal },
    ),
  importOriginal(projectId: number, file: File) {
    const form = new FormData();
    form.append("file", file);
    return http.post<never, OutlineJobDetail>(
      `${base}/projects/${projectId}/original`,
      form,
      { timeout: 120000 },
    );
  },
  autoReplace: (
    projectId: number,
    request: { originalJobId: string; modelId: number; tolerancePercent: number; direction: string },
  ) => http.post<never, OutlineJobDetail>(
    `${base}/projects/${projectId}/replacements/auto`, request,
  ),
  createReplacement(
    projectId: number,
    file: File,
    modelId: number,
    originalJobId: string,
    tolerancePercent: number,
  ) {
    const form = new FormData();
    form.append("file", file);
    form.append("modelId", String(modelId));
    form.append("originalJobId", originalJobId);
    form.append("tolerancePercent", String(tolerancePercent));
    return http.post<never, OutlineJobDetail>(
      `${base}/projects/${projectId}/replacements`,
      form,
      { timeout: 120000 },
    );
  },
  retry: (id: string) =>
    http.post<never, OutlineJobDetail>(
      `${base}/jobs/${encodeURIComponent(id)}/retry`,
    ),
  stop: (id: string) =>
    http.post<never, OutlineJobDetail>(
      `${base}/jobs/${encodeURIComponent(id)}/stop`,
    ),
  discard: (id: string) =>
    http.post<never, OutlineJobDetail>(
      `${base}/jobs/${encodeURIComponent(id)}/discard`,
    ),
  accept: (id: string) =>
    http.post<never, OutlineJobDetail>(
      `${base}/jobs/${encodeURIComponent(id)}/accept`,
    ),
  review: (id: string, mapping: WorkflowMapping) =>
    http.post<never, OutlineJobDetail>(
      `${base}/jobs/${encodeURIComponent(id)}/review`,
      mapping,
    ),
};

export const OUTLINE_JOB_LABELS: Record<OutlineJobStatus, string> = {
  draft: "待完成上传",
  queued: "排队中",
  running: "生成中",
  stopping: "停止中",
  stopped: "已停止",
  // 保留旧状态值兼容历史任务；显示真实失败信息并继续按任务状态轮询。
  needs_review: "生成未完成",
  failed: "处理失败",
  completed: "已完成",
  cancelled: "已放弃上传",
};
export function isOutlineJobActive(job: OutlineJobSummary | null | undefined) {
  return (
    job?.status === "queued" ||
    job?.status === "running" ||
    job?.status === "stopping" ||
    job?.status === "needs_review"
  );
}

export function canStopOutlineJob(job: OutlineJobSummary) {
  return job.status === "queued" || job.status === "running" || job.status === "needs_review";
}

export function isPreviousOutlineVersion(
  job: (OutlineJobSummary & { result?: OutlineResult | null }) | null | undefined,
) {
  return Boolean(
    job &&
      (job.fileUrl || job.result) &&
      job.status !== "completed" &&
      job.status !== "needs_review",
  );
}
