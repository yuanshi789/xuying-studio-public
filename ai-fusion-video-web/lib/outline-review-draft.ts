import type { OutlineJobDetail, OutlineJobSummary } from "./api/outline-workflow";

// 列表只有任务摘要，不能在打开详情前把网络失败等情况误报为审校失败。
export function isFailedProjectVideo(job: OutlineJobSummary | null | undefined) {
  return job?.kind === "original" && job.executionEngine === "outline-project-video-v1" &&
    job.status === "failed" && !job.fileUrl;
}

const fieldNames: Record<string, string> = {
  summary: "剧情简介", synopsis: "剧情梗概", content: "本集内容", events: "核心事件", characters: "核心人物",
};

export function projectVideoIssue(text: string) {
  return text.replace(/；请审阅事实完整性后接受或重试/g, "")
    .replace(/(第\d+集|核心表) (summary|synopsis|content|events|characters)(?=为|：)/g,
      (_, where, field) => `${where} ${fieldNames[field]}`);
}

export function rejectedVideoDraft(job: OutlineJobDetail | null) {
  if (!isFailedProjectVideo(job)) return null;
  const result = job?.result;
  const revision = result?.rejectedReviewRevision;
  if (!job || result?.kind !== "original" || !result.episodes?.length || revision == null ||
    !Number.isSafeInteger(revision) || revision < 0) return null;

  // error 还包含长度问题；qualityWarnings 包含完整审校意见。保留意见中的分号与引用原文。
  const warnings = [...new Set(result.qualityWarnings ?? [])];
  let other = job.error ?? "";
  for (const warning of warnings) other = other.replace(warning, "");
  const issues = [other.replace(/^；+|；+$/g, ""), ...warnings].filter(Boolean).map(projectVideoIssue);
  return { result, issues };
}
