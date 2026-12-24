import { constants } from "node:fs";
import { open, readdir, realpath, stat } from "node:fs/promises";
import path from "node:path";
import type { OutlineJobDetail, OutlineLivePreview } from "../api/outline-workflow";
import { rejectedVideoDraft } from "../outline-review-draft";
import { parseOutlineResult } from "../../app/(dashboard)/projects/[id]/outlines/_lib/outline-model";

const checkpointName = /^(?:whole-episode-final|episode-final)-([1-9]\d*)-([a-f0-9]{64})(?:-r(\d+)(?:-[a-z0-9-]+)?)?\.json$/;
export const validPreviewJobId = (id: string) => /^[a-f0-9]{32}$/.test(id);

/** 仅在后端完成当前用户的项目权限检查后调用；检查点卷在前端容器中只读挂载。 */
export async function readOutlineLivePreview(root: string, job: OutlineJobDetail): Promise<OutlineLivePreview> {
  if (!validPreviewJobId(job.id)) throw new Error("无效的任务编号");
  const response: OutlineLivePreview = { job, episodes: [], unreadableEpisodes: [] };
  if (job.kind !== "original" || ["completed", "cancelled", "draft"].includes(job.status) || rejectedVideoDraft(job)) return response;
  const current = job.previewIdentity;
  if (current && (!validPreviewJobId(current.runId) || !/^[a-f0-9]{64}$/.test(current.inputFingerprint)
    || !Number.isInteger(current.revision) || current.revision < 0)) return response;
  const base = await realpath(root);
  const directory = path.join(base, job.id);
  if (await realpath(directory) !== directory) throw new Error("无效的任务目录");
  const expected = new Set(job.expectedEpisodes);
  const latest = new Map<number, { name: string; modified: number }>();
  // 只列当前任务的顶层检查点，不读取源视频、截图、字幕或其他用户目录。
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    const match = checkpointName.exec(entry.name);
    if (!entry.isFile() || !match || !expected.has(Number(match[1]))) continue;
    if (current && (match[2] !== current.inputFingerprint || match[3] !== String(current.revision))) continue;
    const episode = Number(match[1]);
    const info = await stat(path.join(directory, entry.name));
    const previous = latest.get(episode);
    if (!previous || info.mtimeMs > previous.modified || info.mtimeMs === previous.modified && entry.name > previous.name) {
      latest.set(episode, { name: entry.name, modified: info.mtimeMs });
    }
  }
  for (const [episode, entry] of [...latest].sort(([a], [b]) => a - b)) {
    try {
      const file = await open(path.join(directory, entry.name), constants.O_RDONLY | constants.O_NOFOLLOW);
      let checkpoint;
      try {
        if ((await file.stat()).size > 2 * 1024 * 1024) throw new Error("检查点过大");
        checkpoint = JSON.parse(await file.readFile("utf8"));
      } finally { await file.close(); }
      if (checkpoint.identity?.episode !== episode) throw new Error("检查点集号不一致");
      if (current && (checkpoint.identity?.engine !== current.engine || checkpoint.identity?.runId !== current.runId))
        throw new Error("检查点不属于当前运行");
      const result = parseOutlineResult(JSON.stringify(checkpoint.result), "original");
      if (result.episodes.length !== 1 || result.episodes[0].episode !== episode) throw new Error("稿件集号不一致");
      const warnings = checkpoint.result.qualityWarnings;
      response.episodes.push({ result, updatedAt: new Date(entry.modified).toISOString(),
        needsReview: result.notes.length > 0 || Array.isArray(warnings) && warnings.length > 0 });
    } catch {
      // 明确报告损坏的分集，不把旧稿伪装为最新稿，也不影响其他集的只读查看。
      response.unreadableEpisodes.push(episode);
    }
  }
  return response;
}

export async function authorizedOutlinePreview(
  backendUrl: string, root: string, id: string, authorization: string | null,
  request: typeof fetch = fetch,
  read: typeof readOutlineLivePreview = readOutlineLivePreview,
): Promise<Response> {
  const reply = (status: number, message: string) => Response.json({ code: status, message }, { status, headers: { "Cache-Control": "no-store" } });
  if (!authorization?.startsWith("Bearer ")) return reply(401, "请先登录");
  if (!validPreviewJobId(id)) return reply(400, "无效的任务编号");
  const upstream = await request(`${backendUrl.replace(/\/+$/, "")}/api/outline/workflow/jobs/${id}`, {
    headers: { Authorization: authorization }, cache: "no-store", signal: AbortSignal.timeout(15000),
  });
  const value = await upstream.json();
  if (!upstream.ok || value.code !== 0) {
    const status = [401, 403, 404].includes(value.code) ? value.code : [401, 403, 404].includes(upstream.status) ? upstream.status : 502;
    return reply(status, status === 401 ? "请重新登录" : status === 403 ? "无权访问此项目" : status === 404 ? "大纲任务不存在" : "读取任务失败");
  }
  if (value.data?.id !== id) return reply(502, "任务信息不一致");
  const data = await read(root, value.data);
  return Response.json({ code: 0, data }, { headers: { "Cache-Control": "no-store, private", Vary: "Authorization" } });
}
