import assert from "node:assert/strict";
import test from "node:test";
import { resolveEventEpisodes } from "./outline-episode-references";

test("event references support explicit lists and inclusive episode ranges", () => {
  assert.deepEqual(
    resolveEventEpisodes("第1至3集、第5集", [1, 2, 3, 5]),
    [1, 2, 3, 5],
  );
  assert.deepEqual(resolveEventEpisodes("1–2集，2集", [1, 2]), [1, 2]);
});

test("events cannot introduce missing or unselected episodes", () => {
  assert.throws(() => resolveEventEpisodes("第1-3集", [1, 3]), /范围/);
  assert.throws(() => resolveEventEpisodes("第1-3集", [1, 3, 4]), /第2集/);
  assert.throws(
    () => resolveEventEpisodes("1-999999999集", [1, 2]),
    /范围以外/,
  );
  assert.throws(() => resolveEventEpisodes("全剧", [1, 2]), /无法识别/);
  assert.throws(() => resolveEventEpisodes("第3-1集", [1, 2, 3]), /无效范围/);
});
