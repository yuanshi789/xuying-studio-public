import { authorizedOutlinePreview } from "@/lib/server/outline-live-preview";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request, context: { params: Promise<{ id: string }> }) {
  const { id } = await context.params;
  const backend = process.env.OUTLINE_BACKEND_URL;
  const root = process.env.OUTLINE_PREVIEW_ROOT;
  if (!backend || !root) return Response.json({ code: 503, message: "大纲预览服务未配置" }, { status: 503 });
  try {
    return await authorizedOutlinePreview(backend, root, id, request.headers.get("authorization"));
  } catch {
    return Response.json({ code: 503, message: "暂时无法读取分集稿，请稍后重试" }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
