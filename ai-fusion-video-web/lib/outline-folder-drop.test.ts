import assert from "node:assert/strict";
import test from "node:test";
import { readDroppedFiles } from "./outline-folder-drop";
import { buildVideoInventory } from "./outline-video-files";

function fileEntry(
  file: File,
  failure?: DOMException,
  onRead?: () => void,
): FileSystemFileEntry {
  return {
    name: file.name,
    isFile: true,
    isDirectory: false,
    file(success: FileCallback, error: ErrorCallback) {
      onRead?.();
      queueMicrotask(() => (failure ? error(failure) : success(file)));
    },
  } as FileSystemFileEntry;
}

function directoryEntry(
  name: string,
  batches: Array<FileSystemEntry[] | DOMException>,
  onRead?: () => void,
): FileSystemDirectoryEntry {
  return {
    name,
    isFile: false,
    isDirectory: true,
    createReader() {
      let index = 0;
      return {
        readEntries(success: FileSystemEntriesCallback, error: ErrorCallback) {
          onRead?.();
          const batch = batches[index++] ?? [];
          queueMicrotask(() => {
            if (batch instanceof DOMException) error(batch);
            else success(batch);
          });
        },
      };
    },
  } as FileSystemDirectoryEntry;
}

function transfer(
  entries: Array<FileSystemEntry | null>,
  onCapture?: () => void,
): DataTransfer {
  return {
    items: entries.map((entry) => ({
      kind: "file",
      webkitGetAsEntry() {
        onCapture?.();
        return entry;
      },
    })),
    files: [],
  } as unknown as DataTransfer;
}

test("directory batches beyond 100 entries are fully read until an empty batch", async () => {
  const files = Array.from(
    { length: 205 },
    (_, index) => new File([String(index)], `第${index + 1}集.mp4`),
  );
  const entries = files.map((file) => fileEntry(file));
  let reads = 0;
  const root = directoryEntry(
    "全集",
    [entries.slice(0, 100), entries.slice(100, 200), entries.slice(200)],
    () => reads++,
  );
  const { files: result } = await readDroppedFiles(transfer([root]));
  assert.equal(reads, 4);
  assert.equal(result.length, 205);
  assert.equal(result[204].relativePath, "全集/第205集.mp4");
  assert.equal(result[204].file, files[204]);
});

test("nested video paths preserve file bytes while hidden directories are skipped without reading", async () => {
  const video = new File([new Uint8Array([0, 1, 250, 255])], "第1集.mp4");
  const hidden = new File(["metadata"], "第2集.mp4");
  const root = directoryEntry("全集", [
    [
      directoryEntry("正片", [[fileEntry(video)]]),
      directoryEntry(".缓存", [[fileEntry(hidden)]], () =>
        assert.fail("hidden directory must not be read"),
      ),
    ],
  ]);
  const { files, ignoredPaths } = await readDroppedFiles(transfer([root]));
  assert.deepEqual(
    files.map((source) => source.relativePath),
    ["全集/正片/第1集.mp4"],
  );
  const inventory = buildVideoInventory(files);
  assert.equal(inventory.videos.length, 1);
  assert.equal(inventory.videos[0].file, video);
  assert.deepEqual(
    Array.from(new Uint8Array(await video.arrayBuffer())),
    [0, 1, 250, 255],
  );
  assert.deepEqual(ignoredPaths, ["全集/.缓存/"]);
});

test("unreadable images and documents do not interrupt video discovery or get opened", async () => {
  const videos = [new File(["one"], "01.mp4"), new File(["two"], "02.mp4")];
  const unrelated = ["第1集.jpg", "03.docx", "说明.xlsx", "字幕.srt"];
  const root = directoryEntry("全集", [
    [
      fileEntry(videos[0]),
      ...unrelated.map((name) =>
        fileEntry(
          new File(["unreadable"], name),
          new DOMException("Denied", "NotReadableError"),
          () => assert.fail("non-video file must not be read"),
        ),
      ),
      fileEntry(videos[1]),
    ],
  ]);
  const { files, ignoredPaths } = await readDroppedFiles(transfer([root]));
  assert.deepEqual(
    files.map((source) => source.file),
    videos,
  );
  assert.deepEqual(
    ignoredPaths,
    unrelated.map((name) => `全集/${name}`),
  );
  assert.deepEqual(
    buildVideoInventory(files).videos.map((video) => video.suggestedEpisode),
    [1, 2],
  );
});

test("unknown video MIME types and unsupported video formats are not silently skipped", async () => {
  const files = [
    new File(["video"], "03.unknown", { type: "video/custom" }),
    new File(["video"], "04.mkv"),
  ];
  const result = await readDroppedFiles(
    transfer([directoryEntry("全集", [files.map((file) => fileEntry(file))])]),
  );
  assert.deepEqual(result.ignoredPaths, []);
  assert.deepEqual(buildVideoInventory(result.files).unsupportedVideoFiles, [
    "全集/03.unknown",
    "全集/04.mkv",
  ]);
});

test("all root entry references are captured synchronously before the first await", async () => {
  let dropEventActive = true;
  let captures = 0;
  const first = directoryEntry("全集", [
    [fileEntry(new File(["one"], "第1集.mp4"))],
  ]);
  const second = fileEntry(new File(["two"], "第2集.mp4"));
  const pending = readDroppedFiles(
    transfer([first, second], () => {
      assert.equal(dropEventActive, true);
      captures++;
    }),
  );
  dropEventActive = false;
  assert.equal(captures, 2);
  const { files: result } = await pending;
  assert.deepEqual(
    result.map((source) => source.relativePath),
    ["全集/第1集.mp4", "第2集.mp4"],
  );
});

test("a failed file rejects the whole discovery instead of returning earlier files", async () => {
  const root = directoryEntry("全集", [
    [
      fileEntry(new File(["one"], "第1集.mp4")),
      fileEntry(
        new File(["two"], "第2集.mp4"),
        new DOMException("Denied", "NotReadableError"),
      ),
    ],
  ]);
  await assert.rejects(
    readDroppedFiles(transfer([root])),
    /无法读取文件“全集\/第2集.mp4”/,
  );
});

test("a later directory batch failure does not silently keep a partial inventory", async () => {
  const root = directoryEntry("全集", [
    [fileEntry(new File(["one"], "第1集.mp4"))],
    new DOMException("Denied", "NotReadableError"),
  ]);
  await assert.rejects(
    readDroppedFiles(transfer([root])),
    /无法完整读取文件夹“全集”/,
  );
});

test("ordinary files can be dragged with or without the directory entry API", async () => {
  const file = new File(["one"], "第1集.mp4", { type: "video/mp4" });
  const expected = {
    files: [{ file, relativePath: file.name }],
    ignoredPaths: [],
  };
  assert.deepEqual(
    await readDroppedFiles(transfer([fileEntry(file)])),
    expected,
  );
  const dataTransfer = {
    items: [{ kind: "file", getAsFile: () => file }],
    files: [file],
  } as unknown as DataTransfer;
  assert.deepEqual(await readDroppedFiles(dataTransfer), expected);
  assert.deepEqual(
    await readDroppedFiles({
      items: [],
      files: [file],
    } as unknown as DataTransfer),
    expected,
  );
});

test("empty non-video files are ignored without being mistaken for a folder placeholder", async () => {
  const video = new File(["video"], "01.mp4", { type: "video/mp4" });
  const note = new File([], "说明.txt");
  const result = await readDroppedFiles({
    items: [],
    files: [note, video],
  } as unknown as DataTransfer);
  assert.deepEqual(result, {
    files: [{ file: video, relativePath: "01.mp4" }],
    ignoredPaths: ["说明.txt"],
  });
});

test("a folder containing only unrelated files returns an empty video selection and its ignored paths", async () => {
  const result = await readDroppedFiles(
    transfer([
      directoryEntry("全集", [[fileEntry(new File(["image"], "封面.jpg"))]]),
    ]),
  );
  assert.deepEqual(result, { files: [], ignoredPaths: ["全集/封面.jpg"] });
});

test("null entries and unavailable directory APIs produce an actionable error", async () => {
  await assert.rejects(readDroppedFiles(transfer([null])), /无法读取拖入/);
  const folderPlaceholder = new File([], "全集");
  await assert.rejects(
    readDroppedFiles({
      items: [{ kind: "file", getAsFile: () => folderPlaceholder }],
      files: [folderPlaceholder],
    } as unknown as DataTransfer),
    /请点击“上传视频文件夹”/,
  );
});

test("empty directories and non-file drags are reported explicitly", async () => {
  await assert.rejects(
    readDroppedFiles(transfer([directoryEntry("空文件夹", [])])),
    /文件夹中没有文件/,
  );
  await assert.rejects(
    readDroppedFiles({
      items: [{ kind: "string" }],
      files: [],
    } as unknown as DataTransfer),
    /请拖入本机/,
  );
});
