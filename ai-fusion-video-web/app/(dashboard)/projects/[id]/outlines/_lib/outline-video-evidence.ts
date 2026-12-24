import type { AiMultimodalInput } from "@/lib/api/ai-assistant";
import type {
  PreparedOutlineVideo,
  OutlineTranscriptSegment,
} from "@/lib/api/outline";

export interface OutlineEvidenceResult {
  kind: "evidence";
  episode: number;
  chunkIndex: number;
  facts: Array<{ timestampSeconds: number; description: string }>;
  notes: string[];
}

/** Persistent evidence deliberately contains URLs and text, never image bytes. */
export interface OutlineVideoEvidenceContext {
  cacheKey: string;
  fileName: string;
  sourceUrl: string;
  audioUrl: string | null;
  transcriptUrl: string | null;
  durationSeconds: number;
  sampleIntervalSeconds: number;
  hasAudio: boolean;
  language: string | null;
  chunkIndex?: number;
  chunkCount: number;
  startSeconds: number;
  endSeconds: number;
  frames: Array<{ timestampSeconds: number; resourceUrl: string }>;
  segments: OutlineTranscriptSegment[];
  warnings: string[];
  evidence: OutlineEvidenceResult[];
}

export interface OutlineVideoEvidenceCache {
  prepared: PreparedOutlineVideo;
  completed: Map<number, OutlineEvidenceResult>;
}

export function validatePreparedVideo(video: PreparedOutlineVideo) {
  if (
    !Number.isFinite(video.durationSeconds) ||
    video.durationSeconds <= 0 ||
    !Number.isFinite(video.sampleIntervalSeconds) ||
    video.sampleIntervalSeconds <= 0 ||
    !video.chunks.length
  ) {
    throw new Error("视频处理未返回可用时长和画面，请检查源视频后重试");
  }
  if (
    !video.hasAudio &&
    (video.transcript.trim() ||
      video.segments.some((segment) => segment.text.trim()))
  ) {
    throw new Error("无音轨视频返回了语音转写，材料状态不一致，请重新处理");
  }
  const seen = new Set<number>();
  for (const segment of video.segments) {
    if (
      !Number.isFinite(segment.start) ||
      !Number.isFinite(segment.end) ||
      segment.start < 0 ||
      segment.end <= segment.start ||
      segment.end > video.durationSeconds + 0.1 ||
      !segment.text.trim()
    ) {
      throw new Error("语音转写的时间段或文字无效，请重新处理");
    }
  }
  let previousEnd = 0;
  for (const chunk of video.chunks) {
    if (
      !Number.isSafeInteger(chunk.index) ||
      chunk.index < 1 ||
      seen.has(chunk.index) ||
      !Number.isFinite(chunk.startSeconds) ||
      !Number.isFinite(chunk.endSeconds) ||
      chunk.startSeconds < previousEnd ||
      chunk.endSeconds <= chunk.startSeconds ||
      chunk.endSeconds > video.durationSeconds + 0.1 ||
      !chunk.frames.length ||
      chunk.frames.length > 8
    ) {
      throw new Error("视频分块时间或图片数量无效，请重新处理");
    }
    seen.add(chunk.index);
    previousEnd = chunk.endSeconds;
    let totalSize = 0;
    for (const frame of chunk.frames) {
      if (
        !Number.isFinite(frame.timestampSeconds) ||
        frame.timestampSeconds < chunk.startSeconds ||
        frame.timestampSeconds > chunk.endSeconds ||
        frame.mimeType !== "image/jpeg" ||
        !frame.resourceUrl ||
        !frame.data ||
        frame.size <= 0 ||
        frame.size > 10 * 1024 * 1024
      ) {
        throw new Error("抽取的图片或时间戳无效，请重新处理");
      }
      totalSize += frame.size;
    }
    if (totalSize > 20 * 1024 * 1024)
      throw new Error("单个证据块图片超过 20 MB，请重新处理");
  }
}

export function evidenceContext(
  cacheKey: string,
  video: PreparedOutlineVideo,
  evidence: OutlineEvidenceResult[],
  chunkIndex?: number,
): OutlineVideoEvidenceContext {
  const chunk =
    chunkIndex === undefined
      ? undefined
      : video.chunks.find((item) => item.index === chunkIndex);
  if (chunkIndex !== undefined && !chunk) throw new Error("视频证据块不存在");
  return {
    cacheKey,
    fileName: video.fileName,
    sourceUrl: video.sourceUrl,
    audioUrl: video.audioUrl,
    transcriptUrl: video.transcriptUrl,
    durationSeconds: video.durationSeconds,
    sampleIntervalSeconds: video.sampleIntervalSeconds,
    hasAudio: video.hasAudio,
    language: video.language,
    chunkIndex,
    chunkCount: video.chunks.length,
    startSeconds: chunk?.startSeconds ?? 0,
    endSeconds: chunk?.endSeconds ?? video.durationSeconds,
    frames: (chunk
      ? chunk.frames
      : video.chunks.flatMap((item) => item.frames)
    ).map(({ timestampSeconds, resourceUrl }) => ({
      timestampSeconds,
      resourceUrl,
    })),
    segments: chunk ? chunk.segments : video.segments,
    warnings: video.warnings,
    evidence,
  };
}

export function evidenceAttachments(
  video: PreparedOutlineVideo,
  chunkIndex: number,
): AiMultimodalInput[] {
  const chunk = video.chunks.find((item) => item.index === chunkIndex);
  if (!chunk) throw new Error("视频证据块不存在");
  return chunk.frames.map((frame, index) => ({
    id: `frame-${chunk.index}-${index}`,
    name: `${video.fileName} · ${frame.timestampSeconds.toFixed(2)}秒`,
    inputType: "image",
    mimeType: frame.mimeType,
    transport: "base64",
    data: frame.data,
    resourceUrl: frame.resourceUrl,
    size: frame.size,
  }));
}

export function parseVideoEvidence(
  text: string,
  episode: number,
  context: OutlineVideoEvidenceContext,
): OutlineEvidenceResult {
  let result: unknown;
  try {
    result = JSON.parse(text);
  } catch {
    throw new Error("画面证据未返回合法 JSON，可继续重试当前证据块");
  }
  if (!result || typeof result !== "object" || Array.isArray(result))
    throw new Error("画面证据必须为对象");
  const value = result as Record<string, unknown>;
  if (
    value.kind !== "evidence" ||
    value.episode !== episode ||
    value.chunkIndex !== context.chunkIndex ||
    !Array.isArray(value.facts) ||
    !Array.isArray(value.notes)
  )
    throw new Error("画面证据的集号、分块或字段不匹配，请重试当前证据块");
  const facts = value.facts.map((raw: unknown) => {
    if (!raw || typeof raw !== "object" || Array.isArray(raw))
      throw new Error("画面事实格式无效");
    const fact = raw as Record<string, unknown>;
    if (
      typeof fact.timestampSeconds !== "number" ||
      !Number.isFinite(fact.timestampSeconds) ||
      fact.timestampSeconds < context.startSeconds ||
      fact.timestampSeconds > context.endSeconds ||
      typeof fact.description !== "string" ||
      !fact.description.trim()
    )
      throw new Error("画面事实缺少文字或时间戳超出当前视频分块");
    return {
      timestampSeconds: fact.timestampSeconds,
      description: fact.description,
    };
  });
  if (value.notes.some((note: unknown) => typeof note !== "string"))
    throw new Error("画面证据备注格式无效");
  return {
    kind: "evidence",
    episode,
    chunkIndex: context.chunkIndex!,
    facts,
    notes: value.notes as string[],
  };
}
