import assert from "node:assert/strict";
import test from "node:test";
import type { AiModel } from "@/lib/api/ai-model";
import {
  availableOutlineModels,
  extractionDescription,
  extractionFileIssue,
  OUTLINE_MODEL_CONFIG_KEYS,
  projectExtraction,
  resolveOutlineDefaultModel,
} from "./outline-model-selection";

const models = [
  {
    id: 11,
    modelType: 1,
    status: 1,
    defaultModel: false,
    multimodalInputTypes: ["image"],
    multimodalInputTransports: { image: ["base64"] },
  },
  {
    id: 22,
    modelType: 1,
    status: 1,
    defaultModel: true,
    multimodalInputTypes: [],
    multimodalInputTransports: {},
  },
] satisfies Array<
  Pick<
    AiModel,
    | "id"
    | "modelType"
    | "status"
    | "defaultModel"
    | "multimodalInputTypes"
    | "multimodalInputTransports"
  >
>;

test("each workflow reads its own configured default instead of the global default", () => {
  const config = {
    outline_extract_model_id: "11",
    outline_replace_model_id: "22",
  };
  for (const mode of ["extract", "replace"] as const) {
    const value = config[OUTLINE_MODEL_CONFIG_KEYS[mode]];
    assert.equal(
      resolveOutlineDefaultModel(
        mode,
        value,
        availableOutlineModels(models, mode),
      ),
      mode === "extract" ? 11 : 22,
    );
  }
  assert.equal(resolveOutlineDefaultModel("replace", "11", models), 11);
});

test("an unconfigured workflow stays unselected even when a global default exists", () => {
  for (const mode of ["extract", "replace"] as const) {
    for (const value of [null, "", "  "]) {
      assert.equal(resolveOutlineDefaultModel(mode, value, models), null);
    }
  }
});

test("extraction only offers active text models with inline image transport", () => {
  const candidates = [
    ...models,
    { ...models[0], id: 33, status: 0 },
    { ...models[0], id: 44, modelType: 3 },
    { ...models[0], id: 55, multimodalInputTransports: {} },
    {
      ...models[0],
      id: 66,
      multimodalInputTransports: { image: ["url"] as Array<"url"> },
    },
  ];
  assert.deepEqual(
    availableOutlineModels(candidates, "extract").map((m) => m.id),
    [11],
  );
  assert.deepEqual(
    availableOutlineModels(candidates, "replace").map((m) => m.id),
    [11, 22, 55, 66],
  );
  assert.throws(
    () =>
      resolveOutlineDefaultModel(
        "extract",
        "22",
        availableOutlineModels(candidates, "extract"),
      ),
    /原文提取默认模型.*不支持此功能.*手动选择/,
  );
});

test("direct MP4 extraction requires both the server protocol check and inline video support", () => {
  const video = { ...models[0], id: 33, multimodalInputTypes: ["video" as const],
    multimodalInputTransports: { video: ["base64" as const] } };
  const candidates = [...models, video, { ...video, id: 44 }];
  const caps = { projectVideo: true, maxVideoBytes: 10485760, projectVideoModelIds: [11, 33] };
  assert.deepEqual(availableOutlineModels(candidates, "extract", caps).map((m) => m.id), [33]);
  assert.deepEqual(availableOutlineModels(candidates, "extract", { ...caps, projectVideoModelIds: [] }), []);
  assert.deepEqual(availableOutlineModels(candidates, "replace", caps).map((m) => m.id), [11, 22, 33, 44]);
});

const MiB = 1024 * 1024;
const local = {
  projectVideo: true,
  projectFrameModelIds: [11, 22, 44, 55, 66, 77],
  projectVideoModelIds: [33, 44],
  maxVideoBytes: 10 * MiB,
  maxFrameVideoBytes: 100 * MiB,
};
const videoModel = {
  ...models[0], id: 33, multimodalInputTypes: ["video" as const],
  multimodalInputTransports: { video: ["base64" as const] },
};
const dualModel = {
  ...models[0], id: 44, multimodalInputTypes: ["image" as const, "video" as const],
  multimodalInputTransports: { image: ["base64" as const], video: ["base64" as const] },
};

test("frame input and direct video share the active text model picker but require independent server approval", () => {
  const candidates = [
    ...models, videoModel, dualModel,
    { ...models[0], id: 55, status: 0 },
    { ...models[0], id: 66, modelType: 3 },
    { ...models[0], id: 77, multimodalInputTransports: { image: ["url" as const] } },
    { ...models[0], id: 88 },
  ];
  const choices = availableOutlineModels(candidates, "extract", local);
  assert.deepEqual(choices.map(({ id }) => id), [11, 33, 44]);
  assert.equal(resolveOutlineDefaultModel("extract", "11", choices), 11);
  assert.equal(resolveOutlineDefaultModel("extract", null, choices), null);
  assert.equal(projectExtraction(dualModel, local)?.method, "frames");
  assert.equal(projectExtraction(dualModel, { ...local, projectFrameModelIds: [] })?.method, "video");
  assert.equal(projectExtraction(dualModel, { ...local, projectVideo: false }), null);
  assert.equal(projectExtraction(dualModel, { ...local, maxFrameVideoBytes: undefined }), null);
  assert.equal(projectExtraction(models[0], { ...local, projectFrameModelIds: [] }), null);
});

test("switching modes rechecks the same MP4 against that method's exact limit; the initial picker imposes neither cap", () => {
  const frames = projectExtraction(dualModel, local);
  const video = projectExtraction(videoModel, local);
  assert.ok(frames && video);
  const file = { name: "第1集.MP4", size: 10 * MiB + 1 };
  assert.equal(extractionFileIssue(file, null), null);
  assert.equal(extractionFileIssue(file, frames), null);
  assert.match(extractionFileIssue(file, video)!, /10 MiB/);
  assert.equal(extractionFileIssue({ ...file, size: 10 * MiB }, video), null);
  assert.equal(extractionFileIssue({ ...file, size: 100 * MiB }, frames), null);
  assert.match(extractionFileIssue({ ...file, size: 100 * MiB + 1 }, frames)!, /100 MiB/);
  assert.match(extractionFileIssue({ ...file, name: "1.mov" }, frames)!, /MP4/);
  assert.match(extractionFileIssue({ ...file, size: 0 }, video)!, /为空/);
  assert.match(extractionDescription(frames), /抽帧.*语音转写.*100 MiB.*4 分钟/);
  assert.match(extractionDescription(video), /原片直传.*10 MiB/);
  assert.doesNotMatch(extractionDescription(video), /4 分钟/);
});

test("invalid or unavailable configured models produce an actionable error", () => {
  for (const value of ["0", "-1", "1.5", "1e1", "abc", "9007199254740993"]) {
    assert.throws(
      () => resolveOutlineDefaultModel("replace", value, models),
      /配置无效.*手动选择/,
    );
  }
  assert.throws(
    () => resolveOutlineDefaultModel("replace", "99", models),
    /替换大纲默认模型.*手动选择/,
  );
  assert.equal(resolveOutlineDefaultModel("extract", " 11 ", models), 11);
});
