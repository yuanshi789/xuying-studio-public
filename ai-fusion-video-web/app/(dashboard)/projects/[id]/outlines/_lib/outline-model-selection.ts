import type { AiModel } from "@/lib/api/ai-model";
import type { OutlineCapabilities } from "@/lib/api/outline-workflow";
import type { OutlineMode } from "./outline-model";

export const OUTLINE_MODEL_CONFIG_KEYS = {
  extract: "outline_extract_model_id",
  replace: "outline_replace_model_id",
} as const satisfies Record<OutlineMode, string>;

type SelectableModel = Pick<
  AiModel,
  | "id"
  | "modelType"
  | "status"
  | "multimodalInputTypes"
  | "multimodalInputTransports"
>;

export type ProjectExtraction = {
  method: "frames" | "video";
  maxBytes: number;
};

function hasInlineInput(model: SelectableModel, input: "image" | "video") {
  return model.multimodalInputTypes.includes(input) && model.multimodalInputTransports[input]?.includes("base64");
}

// 服务端分别校验两种协议。一个模型同时可用时，执行器优先抽帧。
export function projectExtraction(
  model: SelectableModel | undefined,
  capabilities: OutlineCapabilities | undefined,
): ProjectExtraction | null {
  if (!capabilities?.projectVideo || model?.modelType !== 1 || model.status !== 1) return null;
  const { projectFrameModelIds, projectVideoModelIds, maxFrameVideoBytes, maxVideoBytes } = capabilities;
  if (projectFrameModelIds?.includes(model.id) && hasInlineInput(model, "image")) {
    return maxFrameVideoBytes !== undefined && maxFrameVideoBytes > 0
      ? { method: "frames", maxBytes: maxFrameVideoBytes } : null;
  }
  if (projectVideoModelIds?.includes(model.id) && hasInlineInput(model, "video") && maxVideoBytes > 0) {
    return { method: "video", maxBytes: maxVideoBytes };
  }
  return null;
}

export function extractionModelLabel(label: string, model: SelectableModel, capabilities?: OutlineCapabilities) {
  const extraction = projectExtraction(model, capabilities);
  if (!extraction) return label;
  return `${extraction.method === "frames" ? "抽帧转写" : "原片直传"} · ${label}`;
}

export function extractionDescription(extraction: ProjectExtraction) {
  const limit = `MP4，每集不超过 ${extraction.maxBytes / 1048576} MiB`;
  return extraction.method === "frames"
    ? `本机抽帧和语音转写 · ${limit}，最长 4 分钟`
    : `原片直传 · ${limit}`;
}

export function extractionFileIssue(file: Pick<File, "name" | "size">, extraction: ProjectExtraction | null) {
  if (!/\.mp4$/i.test(file.name)) return "请转换为 MP4 后重新选择。";
  if (!file.size) return "文件为空，请更换视频。";
  if (extraction && file.size > extraction.maxBytes) {
    return `超过当前提取方式的单集上限 ${extraction.maxBytes / 1048576} MiB。`;
  }
  return null;
}

export function availableOutlineModels<T extends SelectableModel>(
  models: T[],
  mode: OutlineMode,
  capabilities?: OutlineCapabilities,
): T[] {
  return models.filter(
    (model) =>
      model.modelType === 1 &&
      model.status === 1 &&
      (mode === "replace" || (capabilities?.projectVideo
        ? projectExtraction(model, capabilities) !== null
        : hasInlineInput(model, "image"))),
  );
}

export function resolveOutlineDefaultModel(
  mode: OutlineMode,
  configuredId: string | null,
  models: Pick<AiModel, "id">[],
): number | null {
  const value = configuredId?.trim();
  if (!value) return null;

  const label = mode === "extract" ? "原文提取" : "替换大纲";
  const id = Number(value);
  if (!/^\d+$/.test(value) || !Number.isSafeInteger(id) || id <= 0) {
    throw new Error(`${label}默认模型配置无效，请手动选择模型并联系管理员修正`);
  }
  if (!models.some((model) => model.id === id)) {
    throw new Error(
      `${label}默认模型已停用、删除或不支持此功能，请手动选择其他模型`,
    );
  }
  return id;
}
