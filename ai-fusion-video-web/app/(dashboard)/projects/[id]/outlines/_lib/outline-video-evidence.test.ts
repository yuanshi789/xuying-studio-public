import assert from "node:assert/strict";
import test from "node:test";
import type { PreparedOutlineVideo } from "@/lib/api/outline";
import {
  evidenceAttachments,
  evidenceContext,
  parseVideoEvidence,
  validatePreparedVideo,
  type OutlineVideoEvidenceCache,
} from "./outline-video-evidence";
import { extractVideoEpisode } from "./extract-video-episode";

function video(): PreparedOutlineVideo {
  return {
    fileName: "第1集.mp4",
    sourceUrl: "/media/video.mp4",
    audioUrl: null,
    transcriptUrl: null,
    durationSeconds: 20,
    sampleIntervalSeconds: 2,
    hasAudio: false,
    language: null,
    transcript: "",
    segments: [],
    warnings: ["源视频无音轨，只使用画面证据"],
    chunks: [1, 2].map((index) => ({
      index,
      startSeconds: (index - 1) * 10,
      endSeconds: index * 10,
      frames: [
        {
          timestampSeconds: (index - 1) * 10,
          resourceUrl: `/media/frame-${index}.jpg`,
          mimeType: "image/jpeg",
          data: "private-image-bytes",
          size: 14,
        },
      ],
      segments: [],
    })),
  };
}

test("image bytes are inline model inputs while persistent evidence only has URLs and timestamps", () => {
  const prepared = video();
  validatePreparedVideo(prepared);
  const context = evidenceContext("video-1", prepared, [], 1);
  assert.equal(JSON.stringify(context).includes("private-image-bytes"), false);
  assert.equal(context.frames[0].resourceUrl, "/media/frame-1.jpg");
  const attachments = evidenceAttachments(prepared, 1);
  assert.equal(attachments[0].inputType, "image");
  assert.equal(attachments[0].transport, "base64");
  assert.equal(attachments[0].data, "private-image-bytes");
  assert.equal(attachments[0].url, undefined);
  assert.equal(context.hasAudio, false);
  assert.deepEqual(context.segments, []);
  assert.deepEqual(context.warnings, prepared.warnings);
});

test("invalid video frames and hallucinated evidence timestamps fail explicitly", () => {
  const prepared = video();
  const context = evidenceContext("video-1", prepared, [], 1);
  const evidence = {
    kind: "evidence",
    episode: 1,
    chunkIndex: 1,
    facts: [{ timestampSeconds: 3, description: "角色进入房间" }],
    notes: [],
  };
  assert.deepEqual(
    parseVideoEvidence(JSON.stringify(evidence), 1, context),
    evidence,
  );
  assert.throws(
    () =>
      parseVideoEvidence(
        JSON.stringify({ ...evidence, episode: 2 }),
        1,
        context,
      ),
    /集号/,
  );
  assert.throws(
    () =>
      parseVideoEvidence(
        JSON.stringify({
          ...evidence,
          facts: [{ timestampSeconds: 12, description: "后续剧情" }],
        }),
        1,
        context,
      ),
    /超出/,
  );
  prepared.chunks[0].frames = Array.from(
    { length: 9 },
    () => prepared.chunks[0].frames[0],
  );
  assert.throws(() => validatePreparedVideo(prepared), /图片数量/);
  const silent = video();
  silent.transcript = "虚构对白";
  assert.throws(() => validatePreparedVideo(silent), /无音轨/);
});

test("retry resumes the failed evidence chunk without reuploading video or repeating completed image calls", async () => {
  const cache = new Map<string, OutlineVideoEvidenceCache>();
  const calls: number[] = [];
  let uploads = 0,
    failed = false;
  const options = {
    cache,
    cacheKey: "model1:episode1:video1",
    file: new File(["video"], "第1集.mp4"),
    projectId: 1,
    episode: 1,
    signal: new AbortController().signal,
    stopped: () => false,
    onProgress: () => undefined,
    onPrepared: () => undefined,
    prepareVideo: async () => {
      uploads++;
      return video();
    },
    executeEvidence: async (
      _prompt: string,
      context: ReturnType<typeof evidenceContext>,
      inputs: ReturnType<typeof evidenceAttachments>,
    ) => {
      calls.push(context.chunkIndex!);
      assert.ok(inputs.length <= 8);
      assert.ok(
        inputs.every(
          (input) =>
            input.inputType === "image" && input.transport === "base64",
        ),
      );
      if (context.chunkIndex === 2 && !failed) {
        failed = true;
        throw new Error("模拟第二块失败");
      }
      return JSON.stringify({
        kind: "evidence",
        episode: 1,
        chunkIndex: context.chunkIndex,
        facts: [
          { timestampSeconds: context.startSeconds, description: "可见动作" },
        ],
        notes: [],
      });
    },
  };
  await assert.rejects(extractVideoEpisode(options), /第二块失败/);
  const context = await extractVideoEpisode(options);
  assert.deepEqual(calls, [1, 2, 2]);
  assert.equal(uploads, 1);
  assert.equal(context.evidence.length, 2);
  assert.equal(context.frames.length, 2);
  assert.equal(JSON.stringify(context).includes("private-image-bytes"), false);
});

test("stopping before video processing prevents upload and model calls", async () => {
  let uploads = 0;
  await assert.rejects(
    extractVideoEpisode({
      cache: new Map(),
      cacheKey: "stop",
      file: new File(["video"], "第1集.mp4"),
      projectId: 1,
      episode: 1,
      signal: new AbortController().signal,
      stopped: () => true,
      onProgress: () => undefined,
      onPrepared: () => undefined,
      prepareVideo: async () => {
        uploads++;
        return video();
      },
      executeEvidence: async () => "",
    }),
    /处理已停止/,
  );
  assert.equal(uploads, 0);
});
