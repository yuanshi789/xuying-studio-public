import assert from "node:assert/strict";
import test from "node:test";
import type {
  OutlineJobDetail,
  OutlineJobStatus,
} from "@/lib/api/outline-workflow";
import type { Project } from "@/lib/api/project";
import {
  canStartUploadedExtraction,
  loadSavedExtraction,
  startUploadedExtraction,
} from "./extraction-upload-recovery";

function draft(changes: Partial<OutlineJobDetail> = {}): OutlineJobDetail {
  return {
    id: "saved-upload",
    projectId: 1,
    kind: "original",
    status: "draft",
    progress: "等待处理",
    error: null,
    fileUrl: null,
    sourceJobId: null,
    updatedAt: "2026-09-24T10:00:00",
    result: null,
    mapping: null,
    expectedEpisodes: [1, 2, 3],
    uploadedEpisodes: [3, 1, 2],
    uploadedVideos: [],
    ...changes,
  };
}

test("restores a fully uploaded draft without browser files and starts the same job", async () => {
  const saved = draft();
  const signal = new AbortController().signal;
  const queued = draft({ status: "queued" });
  const calls: string[] = [];
  const restored = await startUploadedExtraction(
    saved,
    async (id, receivedSignal) => {
      calls.push(id);
      assert.equal(receivedSignal, signal);
      return queued;
    },
    signal,
  );
  assert.equal(canStartUploadedExtraction(saved), true);
  assert.deepEqual(calls, [saved.id]);
  assert.equal(restored, queued);
  assert.equal(saved.status, "draft");
});

test("does not start incomplete, empty or mismatched uploads", async () => {
  for (const saved of [
    draft({ uploadedEpisodes: [1, 2] }),
    draft({ uploadedEpisodes: [1, 2, 4] }),
    draft({ uploadedEpisodes: [1, 1, 2] }),
    draft({ expectedEpisodes: [], uploadedEpisodes: [] }),
  ]) {
    assert.equal(canStartUploadedExtraction(saved), false);
    assert.equal(
      await startUploadedExtraction(saved, async () => assert.fail("must not start"), new AbortController().signal),
      saved,
    );
  }
});

test("respects stopped, stopping, cancelled and all other non-draft states", async () => {
  const states: OutlineJobStatus[] = [
    "queued", "running", "stopping", "stopped", "cancelled", "failed", "needs_review", "completed",
  ];
  for (const status of states) {
    const saved = draft({ status });
    assert.equal(canStartUploadedExtraction(saved), false, status);
    assert.equal(
      await startUploadedExtraction(saved, async () => assert.fail(`must not restart ${status}`), new AbortController().signal),
      saved,
    );
  }
  const replacement = draft({ kind: "replacement" });
  assert.equal(
    await startUploadedExtraction(replacement, async () => assert.fail("must not start replacement"), new AbortController().signal),
    replacement,
  );
});

test("does not issue start after restoration was aborted", async () => {
  const controller = new AbortController();
  controller.abort();
  const saved = draft();
  assert.equal(
    await startUploadedExtraction(saved, async () => assert.fail("must not start after abort"), controller.signal),
    saved,
  );
});

test("preserves the draft on failed start so the next recovery can retry safely", async () => {
  const saved = draft();
  const before = structuredClone(saved);
  const failure = new Error("temporary connection failure");
  await assert.rejects(
    startUploadedExtraction(saved, async () => { throw failure; }, new AbortController().signal),
    (error) => error === failure,
  );
  assert.deepEqual(saved, before);
  const current = draft({ status: "cancelled" });
  assert.equal(await startUploadedExtraction(saved, async () => current, new AbortController().signal), current);
});

test("a discarded saved upload no longer restores a homepage task or requests its project", async () => {
  const restored = await loadSavedExtraction(
    "saved-upload",
    async () => draft({ status: "cancelled" }),
    async () => assert.fail("a discarded upload must not restore its project"),
    new AbortController().signal,
  );
  assert.equal(restored, null);
});

test("only explicit missing task and matching missing project responses invalidate the saved reference", async () => {
  const signal = new AbortController().signal;
  assert.equal(await loadSavedExtraction(
    "saved-upload",
    async () => { throw new Error("大纲任务不存在"); },
    async () => assert.fail("missing task has no project to restore"),
    signal,
  ), null);
  assert.equal(await loadSavedExtraction(
    "saved-upload",
    async () => draft(),
    async () => { throw new Error("项目不存在: 1"); },
    signal,
  ), null);
  for (const message of ["Network Error", "无权限访问该项目", "请求失败", "项目不存在: 2"]) {
    const failure = new Error(message);
    await assert.rejects(loadSavedExtraction(
      "saved-upload", async () => draft(), async () => { throw failure; }, signal,
    ), (cause) => cause === failure);
  }
});

test("stopped and completed jobs remain available and never restart during restoration", async () => {
  const project = { id: 1, name: "已保存项目" } as Project;
  for (const status of ["stopped", "completed", "failed"] as const) {
    const job = draft({ status });
    const restored = await loadSavedExtraction(
      job.id, async () => job, async () => project, new AbortController().signal,
    );
    assert.deepEqual(restored, { job, project });
  }
});

test("aborted restoration does not mistake an absent or discarded response for permission to clear state", async () => {
  for (const absent of [true, false]) {
    const controller = new AbortController();
    await assert.rejects(loadSavedExtraction(
      "saved-upload",
      async () => {
        controller.abort();
        if (absent) throw new Error("大纲任务不存在");
        return draft({ status: "cancelled" });
      },
      async () => assert.fail("aborted recovery must not fetch the project"),
      controller.signal,
    ));
  }
});
