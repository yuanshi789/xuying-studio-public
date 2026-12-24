import assert from "node:assert/strict";
import test from "node:test";
import {
  canReuseEmptyUploadSession, createUploadSession, findUploadSessionForJob, readUploadSessions,
  NEW_EXTRACTION_SELECTION,
  uploadSessionStorageKey, uploadSessionsStorageKey,
} from "./extraction-upload-sessions";

const second = { id: "session-12345678-abcd", initialModelId: 8, initialTolerance: "15" };

test("session IDs work on the HTTP intranet without randomUUID", () => {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  try {
    Object.defineProperty(globalThis, "crypto", { configurable: true, value: {
      getRandomValues: (values: Uint8Array) => values.fill(171),
    } });
    const session = createUploadSession(8, "0");
    assert.equal(session.id, `session-${"ab".repeat(16)}`);
    assert.equal(readUploadSessions(JSON.stringify({ sessions: [session] })).sessions[1].id, session.id);
  } finally {
    if (descriptor) Object.defineProperty(globalThis, "crypto", descriptor);
    else Reflect.deleteProperty(globalThis, "crypto");
  }
});

test("session metadata preserves active session while rejecting duplicates and invalid IDs", () => {
  const restored = readUploadSessions(JSON.stringify({
    sessions: [second, second, { id: "arbitrary" }, null], activeSessionId: second.id,
  }));
  assert.deepEqual(restored.sessions.map(({ id }) => id), ["primary", second.id]);
  assert.deepEqual(restored.sessions[1], second);
  assert.equal(restored.activeSessionId, second.id);
});

test("damaged metadata does not suppress legacy primary job recovery", () => {
  for (const raw of [null, "broken", "null", "{}", '{"sessions":[]}']) {
    const restored = readUploadSessions(raw);
    assert.deepEqual(restored.sessions.map(({ id }) => id), ["primary"]);
    assert.equal(restored.activeSessionId, "primary");
  }
});

test("tolerance uses the workflow's inclusive 0–99 range", () => {
  for (const [value, expected] of [["0", "0"], ["99", "99"], ["100", "10"], ["-1", "10"]]) {
    const restored = readUploadSessions(JSON.stringify({ sessions: [{ ...second, initialTolerance: value }] }));
    assert.equal(restored.sessions[1].initialTolerance, expected);
  }
});

test("legacy primary and independent sessions stay isolated by user", () => {
  assert.equal(uploadSessionStorageKey(7, "primary"), "fusion-outline-upload:7");
  assert.notEqual(uploadSessionStorageKey(7, second.id), uploadSessionStorageKey(8, second.id));
  assert.notEqual(uploadSessionsStorageKey(7), uploadSessionsStorageKey(8));
  assert.notEqual(uploadSessionStorageKey(7, "primary"), uploadSessionStorageKey(7, second.id));
});

test("restoration reuses declared ownership before loading finishes or active session changes", () => {
  const definitions = readUploadSessions(JSON.stringify({ sessions: [second] })).sessions;
  const saved = new Map([[second.id, "upload-b"]]);
  const readSaved = (id: string) => saved.get(id) ?? null;
  assert.equal(findUploadSessionForJob(definitions, "upload-b", readSaved, () => undefined), second.id);
  assert.equal(findUploadSessionForJob(definitions, "upload-a", readSaved, (id) => id === "primary" ? "upload-a" : undefined), "primary");
  assert.equal(findUploadSessionForJob(definitions, "unknown", readSaved, () => undefined), undefined);
});

test("new sessions never reuse a saved job whose restore failed before receiving details", () => {
  const empty = {
    job: null, busy: false, readingFolder: false, restoring: false,
    videos: [], title: "", projectId: null,
  };
  assert.equal(canReuseEmptyUploadSession("saved-job", empty), false);
  assert.equal(canReuseEmptyUploadSession("saved-job"), false);
  assert.equal(canReuseEmptyUploadSession(null, empty), true);
  assert.equal(canReuseEmptyUploadSession(NEW_EXTRACTION_SELECTION, empty), true);
  assert.equal(canReuseEmptyUploadSession(NEW_EXTRACTION_SELECTION), true);
  for (const change of [
    { job: {} }, { busy: true }, { readingFolder: true }, { restoring: true },
    { videos: [{}] }, { title: "已命名" }, { projectId: 7 },
  ]) assert.equal(canReuseEmptyUploadSession(NEW_EXTRACTION_SELECTION, { ...empty, ...change }), false);
});
