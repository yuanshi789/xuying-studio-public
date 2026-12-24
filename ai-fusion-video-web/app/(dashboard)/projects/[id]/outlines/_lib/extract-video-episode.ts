import type { PreparedOutlineVideo } from "@/lib/api/outline";
import type { AiMultimodalInput } from "@/lib/api/ai-assistant";
import type {
  OutlineVideoEvidenceCache,
  OutlineVideoEvidenceContext,
} from "./outline-video-evidence";
import {
  evidenceAttachments,
  evidenceContext,
  parseVideoEvidence,
  validatePreparedVideo,
} from "./outline-video-evidence";
import { videoEvidencePrompt } from "./outline-prompts";

interface ExtractVideoEpisodeOptions {
  cache: Map<string, OutlineVideoEvidenceCache>;
  cacheKey: string;
  file: File;
  projectId: number;
  episode: number;
  signal: AbortSignal;
  stopped: () => boolean;
  onProgress: (status: string) => void;
  onPrepared: (context: OutlineVideoEvidenceContext) => void;
  prepareVideo: (
    file: File,
    projectId: number,
    signal: AbortSignal,
  ) => Promise<PreparedOutlineVideo>;
  executeEvidence: (
    prompt: string,
    context: OutlineVideoEvidenceContext,
    inputs: AiMultimodalInput[],
  ) => Promise<string>;
}

/** Retry retains successful evidence chunks; a model change uses a different cache key. */
export async function extractVideoEpisode(
  options: ExtractVideoEpisodeOptions,
): Promise<OutlineVideoEvidenceContext> {
  const {
    cache,
    cacheKey,
    file,
    projectId,
    episode,
    signal,
    stopped,
    onProgress,
    onPrepared,
    prepareVideo,
    executeEvidence,
  } = options;
  const requireRunning = () => {
    if (stopped() || signal.aborted)
      throw new Error("处理已停止，已完成的剧集和证据块仍保留");
  };
  requireRunning();
  let item = cache.get(cacheKey);
  if (!item) {
    onProgress(`第 ${episode} 集 · 正在上传、抽帧和语音转写`);
    const prepared = await prepareVideo(file, projectId, signal);
    validatePreparedVideo(prepared);
    item = { prepared, completed: new Map() };
    cache.set(cacheKey, item);
  }
  onPrepared(
    evidenceContext(cacheKey, item.prepared, [...item.completed.values()]),
  );
  for (const chunk of item.prepared.chunks) {
    requireRunning();
    if (item.completed.has(chunk.index)) continue;
    const context = evidenceContext(cacheKey, item.prepared, [], chunk.index);
    onProgress(
      `第 ${episode} 集 · 分析画面证据 ${chunk.index}/${item.prepared.chunks.length}`,
    );
    const text = await executeEvidence(
      videoEvidencePrompt(episode, context),
      context,
      evidenceAttachments(item.prepared, chunk.index),
    );
    item.completed.set(chunk.index, parseVideoEvidence(text, episode, context));
  }
  requireRunning();
  const evidence = item.prepared.chunks.map(
    (chunk) => item!.completed.get(chunk.index)!,
  );
  onProgress(`第 ${episode} 集 · 根据画面和对白整理大纲`);
  return evidenceContext(cacheKey, item.prepared, evidence);
}
