import assert from "node:assert/strict";
import test from "node:test";
import { mkdtemp, mkdir, readdir, writeFile, utimes, symlink, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import type { OutlineJobDetail } from "../api/outline-workflow";
import { authorizedOutlinePreview, readOutlineLivePreview } from "./outline-live-preview";
import { isFailedProjectVideo, rejectedVideoDraft } from "../outline-review-draft";

const id = "a".repeat(32);
const job = { id, kind: "original", status: "running", expectedEpisodes: [1, 2, 3], result: null } as OutlineJobDetail;
const draft = (episode: number, text = "测试剧情") => ({ kind: "original", title: "测试剧",
  episodes: [{ episode, summary: text, synopsis: text, content: text }],
  events: [{ id: 1, event: "寻人", episodes: `第${episode}集`, characters: "甲", description: "甲去找人", result: "发现线索" }],
  characters: [{ id: 1, name: "甲", identity: "主角", traits: "认真", arc: "寻找同伴", outcome: "继续寻找" }], notes: [],
});
const filename = (episode: number, hash = "a", legacy = false) => `${legacy ? "episode-final" : "whole-episode-final"}-${episode}-${hash.repeat(64)}${legacy ? "-r0-expression-finish-v1" : ""}.json`;

test("no login / denied access / invalid id never reads checkpoint storage", async () => {
  let reads = 0, requests = 0;
  const read = async () => { reads++; return { job, episodes: [], unreadableEpisodes: [] }; };
  const request = (async () => { requests++; return Response.json({ code: 403 }); }) as typeof fetch;
  assert.equal((await authorizedOutlinePreview("http://backend", "/private", id, null, request, read)).status, 401);
  assert.equal((await authorizedOutlinePreview("http://backend", "/private", "../other", "Bearer test", request, read)).status, 400);
  assert.equal((await authorizedOutlinePreview("http://backend", "/private", id, "Bearer test", request, read)).status, 403);
  assert.equal(reads, 0); assert.equal(requests, 1);
});

test("authorized response is private and forwards only the user's authorization", async () => {
  const request = (async (url, init) => {
    assert.equal(url, `http://backend/api/outline/workflow/jobs/${id}`);
    assert.deepEqual(init?.headers, { Authorization: "Bearer test" });
    assert.equal(init?.cache, "no-store");
    return Response.json({ code: 0, data: job });
  }) as typeof fetch;
  const result = await authorizedOutlinePreview("http://backend/", "/private", id, "Bearer test", request,
    async () => ({ job, episodes: [], unreadableEpisodes: [] }));
  assert.equal(result.status, 200);
  assert.match(result.headers.get("cache-control")!, /no-store/);
  assert.equal(result.headers.get("vary"), "Authorization");
});

test("reads the latest saved episode, both checkpoint formats, and keeps notes separate", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "outline-preview-test-"));
  try {
    const directory = path.join(root, id); await mkdir(directory);
    const save = async (episode: number, hash: string, text: string, time: number, legacy = false) => {
      const file = path.join(directory, filename(episode, hash, legacy));
      const result = { ...draft(episode, text), notes: episode === 2 ? ["待核对身份"] : [] };
      await writeFile(file, JSON.stringify({ identity: { episode }, result })); await utimes(file, time, time);
    };
    await save(2, "a", "第二集", 1, true);
    await save(1, "a", "旧稿", 1); await save(1, "b", "最新稿", 2);
    await save(99, "a", "不在任务清单", 1);
    await writeFile(path.join(directory, "secret.json"), "not a checkpoint");
    await symlink(path.join(directory, "secret.json"), path.join(directory, filename(3)));
    const result = await readOutlineLivePreview(root, job);
    assert.deepEqual(result.episodes.map(row => row.result.episodes[0].episode), [1, 2]);
    assert.equal(result.episodes[0].result.episodes[0].content, "最新稿");
    assert.equal(result.episodes[1].needsReview, true);
    assert.deepEqual(result.episodes[1].result.notes, ["待核对身份"]);
    assert.deepEqual(result.unreadableEpisodes, []);
    await writeFile(path.join(directory, filename(1, "c")), "broken JSON");
    const broken = await readOutlineLivePreview(root, job);
    assert.deepEqual(broken.unreadableEpisodes, [1]);
    assert.deepEqual(broken.episodes.map(row => row.result.episodes[0].episode), [2]);
  } finally { await rm(root, { recursive: true, force: true }); }
});

test("automatic review keeps saved Codex episodes visible instead of treating the pending result as final", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "outline-preview-review-test-"));
  try {
    const directory = path.join(root, id); await mkdir(directory);
    const pending = { ...job, status: "needs_review", result: draft(1, "待修订旧稿") } as OutlineJobDetail;
    const checkpoint = { identity: { episode: 1 }, result: draft(1, "已保存修订稿") };
    await writeFile(path.join(directory, `whole-episode-final-1-${"b".repeat(64)}-r1-codex-preview.json`), JSON.stringify(checkpoint));
    const result = await readOutlineLivePreview(root, pending);
    assert.equal(result.job.status, "needs_review");
    assert.deepEqual(result.episodes.map(row => row.result.episodes[0].episode), [1]);
    assert.equal(result.episodes[0].result.episodes[0].content, "已保存修订稿");
    assert.deepEqual(result.unreadableEpisodes, []);
  } finally { await rm(root, { recursive: true, force: true }); }
});

test("a completed job uses the final result without reading stored interim versions", async () => {
  const completed = { ...job, status: "completed", result: draft(1) } as OutlineJobDetail;
  const result = await readOutlineLivePreview("/nonexistent", completed);
  assert.deepEqual(result.job.result, draft(1));
  assert.deepEqual(result.episodes, []);
});

test("rejected project video revision zero displays the saved draft and distinct review issues without checkpoint access", async () => {
  const warning = "第1集 content：人物身份冲突（依据：甲称其为同伴；不是家人）";
  const failed = {
    ...job, status: "failed", executionEngine: "outline-project-video-v1", fileUrl: null,
    error: `第1集 summary为13字，要求45–55字；请审阅事实完整性后接受或重试；${warning}`,
    result: { ...draft(1), rejectedReviewRevision: 0, qualityWarnings: [warning] },
  } as OutlineJobDetail;
  const preview = await readOutlineLivePreview("/nonexistent", failed);
  const rejected = rejectedVideoDraft(preview.job);
  assert.ok(rejected);
  assert.equal(rejected.result.episodes[0].content, "测试剧情");
  assert.deepEqual(rejected.issues, ["第1集 剧情简介为13字，要求45–55字", "第1集 本集内容：人物身份冲突（依据：甲称其为同伴；不是家人）"]);
  assert.equal(preview.job.status, "failed");
  assert.equal(preview.job.fileUrl, null);
  assert.equal(isFailedProjectVideo({ ...failed, kind: "replacement" }), false);
  assert.equal(rejectedVideoDraft({ ...failed, status: "running" }), null);
  assert.equal(rejectedVideoDraft({ ...failed, status: "completed", fileUrl: "/download.xlsx" }), null);
  assert.equal(rejectedVideoDraft({ ...failed, executionEngine: "codex-v1" }), null);
  assert.equal(rejectedVideoDraft({ ...failed, result: { ...failed.result!, episodes: [] } }), null);
  assert.equal(rejectedVideoDraft({ ...failed, result: { ...failed.result!, rejectedReviewRevision: undefined } }), null);
  assert.equal(rejectedVideoDraft({ ...failed, result: null }), null);
});

test("only the current run, revision and input contribute to live progress", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "outline-preview-identity-test-"));
  try {
    const directory = path.join(root, id); await mkdir(directory);
    const current = { ...job, previewIdentity: {
      engine: "codex-v1", runId: "c".repeat(32), revision: 1, inputFingerprint: "b".repeat(64),
    } } as OutlineJobDetail;
    const save = async (episode: number, fingerprint: string, revision: number, runId: string, text: string, time: number) => {
      const file = path.join(directory, `whole-episode-final-${episode}-${fingerprint.repeat(64)}-r${revision}-codex-preview.json`);
      await writeFile(file, JSON.stringify({ identity: { episode, engine: "codex-v1", runId }, result: draft(episode, text) }));
      await utimes(file, time, time);
    };
    await save(1, "b", 1, "c".repeat(32), "当前稿", 1);
    await save(1, "b", 0, "d".repeat(32), "旧轮次但更新时间较新", 2);
    await save(2, "b", 0, "d".repeat(32), "旧轮次", 2);
    await save(2, "a", 1, "c".repeat(32), "旧输入", 2);
    await save(3, "b", 1, "d".repeat(32), "错误运行", 2);

    const result = await readOutlineLivePreview(root, current);

    assert.deepEqual(result.episodes.map(row => row.result.episodes[0].episode), [1]);
    assert.equal(result.episodes[0].result.episodes[0].content, "当前稿");
    assert.deepEqual(result.unreadableEpisodes, [3]);
    // Filtering is read-only: previous versions remain available on disk.
    assert.equal((await readdir(directory)).length, 5);
  } finally { await rm(root, { recursive: true, force: true }); }
});

test("a new revision without an execution identity cannot display old drafts", async () => {
  const pending = { ...job, status: "queued", previewIdentity: {
    engine: "codex-v1", runId: "", revision: 2, inputFingerprint: "",
  } } as OutlineJobDetail;
  const result = await readOutlineLivePreview("/nonexistent", pending);
  assert.deepEqual(result.episodes, []);
  assert.deepEqual(result.unreadableEpisodes, []);
});

test("rejects a symlinked job directory", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "outline-preview-path-test-"));
  try {
    await mkdir(path.join(root, "other")); await symlink(path.join(root, "other"), path.join(root, id));
    await assert.rejects(readOutlineLivePreview(root, job), /无效的任务目录/);
  } finally { await rm(root, { recursive: true, force: true }); }
});
