import assert from "node:assert/strict";
import test from "node:test";
import type { OutlineResult } from "./outline-model";
import {
  selectedVideoResults,
  videoCompletionKey,
  videoMatchesCompletion,
} from "./outline-video-completion";

const outline = (content: string): OutlineResult => ({
  kind: "original",
  title: content,
  episodes: [{ episode: 1, summary: content, synopsis: content, content }],
  events: [],
  characters: [],
  notes: [],
});

test("same-episode videos only reuse their own source result when switching A to B and back", () => {
  const a = { video: { id: "folder/A.mp4:10:1" }, episode: 1, selected: true };
  const b = { video: { id: "folder/B.mp4:10:1" }, episode: 1, selected: false };
  const completed = new Map([
    [videoCompletionKey(2, 1, a.video.id), outline("视频A")],
  ]);
  assert.equal(selectedVideoResults([a, b], 2, completed)[0].title, "视频A");
  assert.deepEqual(
    selectedVideoResults(
      [
        { ...a, selected: false },
        { ...b, selected: true },
      ],
      2,
      completed,
    ),
    [],
  );
  completed.set(videoCompletionKey(2, 1, b.video.id), outline("视频B"));
  assert.equal(
    selectedVideoResults(
      [
        { ...a, selected: false },
        { ...b, selected: true },
      ],
      2,
      completed,
    )[0].title,
    "视频B",
  );
  assert.equal(selectedVideoResults([a, b], 2, completed)[0].title, "视频A");
  assert.deepEqual(selectedVideoResults([a, b], 3, completed), []);
});

test("reconnecting one video marks only the exact source and episode complete", () => {
  const sourceA = { video: { id: "A.mp4" }, episode: 1, selected: true };
  const sourceB = { video: { id: "B.mp4" }, episode: 1, selected: false };
  const key = videoCompletionKey(2, 1, sourceA.video.id);
  assert.equal(videoMatchesCompletion(sourceA, 2, key), true);
  assert.equal(videoMatchesCompletion(sourceB, 2, key), false);
  assert.equal(
    videoMatchesCompletion({ ...sourceA, episode: 2 }, 2, key),
    false,
  );
  assert.equal(videoMatchesCompletion(sourceA, 3, key), false);
});
