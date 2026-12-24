import type { OutlineJobDetail } from "@/lib/api/outline-workflow";
import type { Project } from "@/lib/api/project";

/** Only a confirmed cancellation or the API's explicit missing-object response
 * invalidates a saved reference. Network and permission errors remain retryable. */
export async function loadSavedExtraction(
  id: string,
  readJob: (id: string, signal?: AbortSignal) => Promise<OutlineJobDetail>,
  readProject: (id: number, signal?: AbortSignal) => Promise<Project>,
  signal: AbortSignal,
): Promise<{ job: OutlineJobDetail; project: Project } | null> {
  signal.throwIfAborted();
  let job: OutlineJobDetail;
  try {
    job = await readJob(id, signal);
  } catch (cause) {
    if (!signal.aborted && cause instanceof Error && cause.message === "大纲任务不存在")
      return null;
    throw cause;
  }
  signal.throwIfAborted();
  if (job.status === "cancelled") return null;
  if (job.kind !== "original") throw new Error("请选择原文大纲提取任务");
  try {
    const project = await readProject(job.projectId, signal);
    signal.throwIfAborted();
    return { job, project };
  } catch (cause) {
    if (!signal.aborted && cause instanceof Error && cause.message === `项目不存在: ${job.projectId}`)
      return null;
    throw cause;
  }
}

/** The server's saved manifest is sufficient; browser File objects are not needed. */
export function canStartUploadedExtraction(job: OutlineJobDetail) {
  if (
    job.kind !== "original" ||
    job.status !== "draft" ||
    job.expectedEpisodes.length === 0
  )
    return false;
  const uploaded = new Set(job.uploadedEpisodes);
  return job.expectedEpisodes.every((episode) => uploaded.has(episode));
}

export async function startUploadedExtraction(
  job: OutlineJobDetail,
  start: (id: string, signal?: AbortSignal) => Promise<OutlineJobDetail>,
  signal: AbortSignal,
): Promise<OutlineJobDetail> {
  if (signal.aborted || !canStartUploadedExtraction(job)) return job;
  // start rechecks current state atomically; never use retry for stopped jobs.
  return start(job.id, signal);
}
