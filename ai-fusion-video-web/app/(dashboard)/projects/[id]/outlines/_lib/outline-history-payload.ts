import type { OutlineHistoryMetadata, OutlineMode } from "./outline-model";

/** Large source outlines belong in the existing message content, not TEXT references_json. */
export function createOutlineHistoryPayload(
  task: string,
  metadata: OutlineHistoryMetadata,
): { message: string; referencesJson: string } {
  const message = JSON.stringify({ task, outlineWorkflow: metadata });
  if (new TextEncoder().encode(message).byteLength > 16777215) {
    throw new Error(
      "本次原稿与替换表合计超过消息保存限制（16 MB），请按剧集范围拆分材料后再生成",
    );
  }
  return {
    message,
    referencesJson: JSON.stringify({
      outlineWorkflow: {
        version: metadata.version,
        workflow: metadata.workflow,
        mode: metadata.mode,
        phase: metadata.phase,
        projectId: metadata.projectId,
        metadataStorage: "message",
      },
    }),
  };
}

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("历史记录中的大纲信息格式无效");
  }
  return value as Record<string, unknown>;
}

export function readOutlineHistoryMetadata(
  content: string,
  referencesJson: string,
  expected: { projectId: number; mode: OutlineMode },
): OutlineHistoryMetadata {
  const locator = object(object(JSON.parse(referencesJson)).outlineWorkflow);
  if (locator.metadataStorage !== "message") {
    throw new Error("历史记录缺少原稿在消息中的存储标识");
  }
  const envelope = object(JSON.parse(content));
  if (typeof envelope.task !== "string") {
    throw new Error("历史记录缺少大纲任务说明");
  }
  const metadata = object(envelope.outlineWorkflow);
  if (
    metadata.version !== 1 ||
    metadata.workflow !== "video-outline" ||
    metadata.projectId !== expected.projectId ||
    metadata.mode !== expected.mode ||
    ![
      "evidence",
      "original",
      "mapping",
      "replacement",
      "consolidation",
    ].includes(String(metadata.phase))
  ) {
    throw new Error("历史记录不属于当前项目与功能");
  }
  for (const key of ["version", "workflow", "mode", "phase", "projectId"]) {
    if (metadata[key] !== locator[key]) {
      throw new Error("历史记录的材料信息与会话引用不一致");
    }
  }
  const rules = object(metadata.rules);
  if (
    ["summary", "synopsis", "content"].some(
      (key) =>
        !Number.isSafeInteger(rules[key]) ||
        Number(rules[key]) < 1 ||
        Number(rules[key]) > 10000,
    ) ||
    !Number.isSafeInteger(rules.tolerance) ||
    Number(rules.tolerance) < 0 ||
    Number(rules.tolerance) > 99 ||
    typeof metadata.templateUrl !== "string" ||
    !Array.isArray(metadata.materials)
  ) {
    throw new Error("历史记录的模板或字数要求无效");
  }
  return metadata as unknown as OutlineHistoryMetadata;
}
