import assert from "node:assert/strict";
import test from "node:test";
import {
  buildVideoInventory,
  inspectEpisodeAssignments,
  suggestEpisodeNumber,
} from "./outline-video-files";

test("episode suggestions use labels and leave ambiguous filenames unresolved", () => {
  assert.equal(suggestEpisodeNumber("第十二集_1080p.mp4"), 12);
  assert.equal(suggestEpisodeNumber("第壹集.mp4"), null);
  assert.equal(suggestEpisodeNumber("剧名 第105集.mov"), 105);
  assert.equal(suggestEpisodeNumber("S01E02.webm"), 2);
  assert.equal(suggestEpisodeNumber("001.mp4"), 1);
  assert.equal(suggestEpisodeNumber("01-开场.mp4"), 1);
  assert.equal(suggestEpisodeNumber("短剧_10.mp4"), 10);
  assert.equal(suggestEpisodeNumber("剧名2026_1080p.mp4"), null);
  assert.equal(suggestEpisodeNumber("第1集-第2集合集.mp4"), null);
  assert.equal(suggestEpisodeNumber("宣传片.mp4"), null);
});

test("folder discovery preserves files and distinguishes unsupported video from unrelated files", () => {
  const file = (name: string) => new File(["sample"], name);
  const tenth = file("10.mp4");
  const second = file("2.mp4");
  const inventory = buildVideoInventory([
    tenth,
    file("字幕.srt"),
    second,
    file("3.mkv"),
    file("._4.mp4"),
  ]);
  assert.deepEqual(
    inventory.videos.map((video) => video.suggestedEpisode),
    [2, 10],
  );
  assert.equal(inventory.videos[0].file, second);
  assert.equal(inventory.videos[1].file, tenth);
  assert.deepEqual(inventory.unsupportedVideoFiles, ["3.mkv"]);
  assert.deepEqual(inventory.ignoredFiles, ["字幕.srt", "._4.mp4"]);
});

test("unknown and duplicate episodes block assignment; gaps remain explicit ranges", () => {
  const result = inspectEpisodeAssignments([
    { id: "a", episode: 2 },
    { id: "b", episode: 2 },
    { id: "c", episode: 5 },
    { id: "d", episode: null },
    { id: "e", episode: 0 },
    { id: "f", episode: 6 },
  ]);
  assert.deepEqual(result.invalidIds, ["d", "e"]);
  assert.deepEqual(result.duplicateEpisodes, [2]);
  assert.deepEqual(result.missingRanges, [{ start: 3, end: 4 }]);
  assert.deepEqual(
    inspectEpisodeAssignments([
      { id: "x", episode: 100 },
      { id: "y", episode: 101 },
    ]).missingRanges,
    [],
  );
});

test("mixed-folder image and document numbers neither duplicate nor fill video episode numbers", () => {
  const video = (name: string) =>
    new File(["video"], name, { type: "video/mp4" });
  const inventory = buildVideoInventory([
    video("01.mp4"),
    new File(["cover"], "第1集.jpg"),
    new File(["document"], "02.docx"),
    new File(["worksheet"], "第3集.xlsx"),
    new File(["subtitle"], "03.srt"),
    video("04.mp4"),
  ]);
  const assignments = inspectEpisodeAssignments(
    inventory.videos.map((item) => ({
      id: item.id,
      episode: item.suggestedEpisode,
    })),
  );
  assert.deepEqual(
    inventory.videos.map((item) => item.suggestedEpisode),
    [1, 4],
  );
  assert.deepEqual(assignments.duplicateEpisodes, []);
  assert.deepEqual(assignments.missingRanges, [{ start: 2, end: 3 }]);
  assert.equal(inventory.ignoredFiles.length, 4);
  assert.deepEqual(inventory.unsupportedVideoFiles, []);
});

test("explicit dropped paths preserve nested filenames and filter hidden parent folders", () => {
  const first = new File(["one"], "第1集.mp4");
  const second = new File(["two"], "第2集.mp4");
  const inventory = buildVideoInventory([
    { file: second, relativePath: "全集/正片/第2集.mp4" },
    { file: first, relativePath: "全集/正片/第1集.mp4" },
    { file: first, relativePath: "全集/.备份/第1集.mp4" },
  ]);
  assert.deepEqual(
    inventory.videos.map(({ relativePath, suggestedEpisode }) => ({
      relativePath,
      suggestedEpisode,
    })),
    [
      { relativePath: "全集/正片/第1集.mp4", suggestedEpisode: 1 },
      { relativePath: "全集/正片/第2集.mp4", suggestedEpisode: 2 },
    ],
  );
  assert.equal(inventory.videos[0].file, first);
  assert.equal(inventory.videos[1].file, second);
  assert.deepEqual(inventory.ignoredFiles, ["全集/.备份/第1集.mp4"]);
});
