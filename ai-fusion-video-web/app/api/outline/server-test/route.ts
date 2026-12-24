import { constants } from "node:fs";
import { open } from "node:fs/promises";
import path from "node:path";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  const headers = { "Cache-Control": "no-store, private", Vary: "Authorization" };
  const reply = (status: number, message: string) => Response.json({ code: status, message }, { status, headers });
  const authorization = request.headers.get("authorization");
  if (!authorization?.startsWith("Bearer ")) return reply(401, "请先登录");
  const backend = process.env.OUTLINE_BACKEND_URL;
  const root = process.env.OUTLINE_PREVIEW_ROOT;
  if (!backend || !root) return reply(503, "服务器进度服务未配置");
  try {
    const upstream = await fetch(`${backend.replace(/\/+$/, "")}/api/auth/user-info`, {
      headers: { Authorization: authorization }, cache: "no-store", signal: AbortSignal.timeout(10000),
    });
    const user = await upstream.json();
    if (!upstream.ok || user.code !== 0) return reply(401, "请重新登录");
    if (!user.data?.roles?.includes("admin")) return reply(403, "仅管理员可查看服务器测试");
    let file;
    try { file = await open(path.join(root, "server-test.json"), constants.O_RDONLY | constants.O_NOFOLLOW); }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return Response.json({ code: 0, data: null }, { headers });
      throw error;
    }
    let value;
    try {
      if ((await file.stat()).size > 2 * 1024 * 1024) throw new Error("进度文件过大");
      value = JSON.parse(await file.readFile("utf8"));
    } finally { await file.close(); }
    if (value.ownerId !== user.data.id) return reply(403, "无权访问此测试");
    if (value.profile !== "server-evidence-test-snapshot-v1" || !value.pipelineProgress
      || !Array.isArray(value.issues)) throw new Error("进度结构无效");
    const data = {
      title: value.title, status: value.status, progress: value.progress,
      snapshotAt: value.snapshotAt, firstStartedAt: value.firstStartedAt,
      priorActiveSeconds: value.priorActiveSeconds, pipelineProgress: value.pipelineProgress,
      result: value.result, issues: value.issues, fileUrl: value.fileUrl,
      executionManifest: value.executionManifest,
    };
    return Response.json({ code: 0, data }, { headers });
  } catch { return reply(503, "服务器进度暂不可读，正在保留最近结果"); }
}
