import type { OutlineResult } from "./outline-model";

export interface VideoCompletionSource {
  video: { id: string };
  episode: number | null;
  selected: boolean;
}

export function videoCompletionKey(
  modelId: number,
  episode: number,
  videoId: string,
): string {
  return JSON.stringify([modelId, episode, videoId]);
}

export function videoMatchesCompletion(
  source: VideoCompletionSource,
  modelId: number,
  cacheKey: string,
): boolean {
  return (
    source.episode !== null &&
    videoCompletionKey(modelId, source.episode, source.video.id) === cacheKey
  );
}

export function selectedVideoResults(
  sources: VideoCompletionSource[],
  modelId: number,
  completed: ReadonlyMap<string, OutlineResult>,
): OutlineResult[] {
  return sources
    .filter((source) => source.selected && source.episode !== null)
    .flatMap((source) => {
      const result = completed.get(
        videoCompletionKey(modelId, source.episode!, source.video.id),
      );
      return result ? [result] : [];
    });
}
