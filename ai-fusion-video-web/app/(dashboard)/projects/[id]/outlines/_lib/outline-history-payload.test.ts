import assert from "node:assert/strict";
import test from "node:test";
import type { OutlineHistoryMetadata } from "./outline-model";
import {
  createOutlineHistoryPayload,
  readOutlineHistoryMetadata,
} from "./outline-history-payload";

test("a complete source over 64 KB stays lossless in message content while references remain small", () => {
  const metadata: OutlineHistoryMetadata = {
    version: 1,
    workflow: "video-outline",
    mode: "replace",
    phase: "replacement",
    projectId: 17,
    templateUrl: "/media/template.xlsx",
    materials: [{ name: "原稿.xlsx", url: "/media/source.xlsx" }],
    rules: { summary: 50, synopsis: 200, content: 500, tolerance: 10 },
    mappings: [
      { sheetName: "替换", rowNumber: 10, episodes: [1], reason: "用户确认" },
    ],
    source: {
      kind: "original",
      title: "全集",
      events: [],
      characters: [],
      notes: ["保留来源"],
      episodes: Array.from({ length: 100 }, (_, index) => ({
        episode: index + 1,
        summary: "原".repeat(50),
        synopsis: "稿".repeat(200),
        content: "事".repeat(500),
      })),
    },
  };
  const encoded = createOutlineHistoryPayload(
    "原稿位于 outlineWorkflow.source",
    metadata,
  );
  assert.ok(Buffer.byteLength(encoded.message, "utf8") > 65535);
  assert.ok(Buffer.byteLength(encoded.referencesJson, "utf8") < 512);
  assert.equal(
    JSON.parse(encoded.referencesJson).outlineWorkflow.source,
    undefined,
  );
  const restored = readOutlineHistoryMetadata(
    encoded.message,
    encoded.referencesJson,
    { projectId: 17, mode: "replace" },
  );
  assert.deepEqual(restored, metadata);
  assert.throws(
    () =>
      readOutlineHistoryMetadata(encoded.message, encoded.referencesJson, {
        projectId: 18,
        mode: "replace",
      }),
    /当前项目/,
  );
  const mismatched = JSON.parse(encoded.referencesJson);
  mismatched.outlineWorkflow.phase = "mapping";
  assert.throws(
    () =>
      readOutlineHistoryMetadata(encoded.message, JSON.stringify(mismatched), {
        projectId: 17,
        mode: "replace",
      }),
    /不一致/,
  );
});

test("messages over the existing database byte limit fail before a run starts", () => {
  const metadata: OutlineHistoryMetadata = {
    version: 1,
    workflow: "video-outline",
    mode: "extract",
    phase: "original",
    projectId: 1,
    templateUrl: "/template.xlsx",
    materials: [],
    rules: { summary: 50, synopsis: 200, content: 500, tolerance: 10 },
  };
  assert.throws(
    () => createOutlineHistoryPayload("大".repeat(5600000), metadata),
    /16 MB/,
  );
});
