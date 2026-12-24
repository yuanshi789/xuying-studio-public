import type { rejectedVideoDraft } from "@/lib/outline-review-draft";
import { OutlinePreview } from "./outline-preview";

export function RejectedVideoDraft({ draft }: { draft: NonNullable<ReturnType<typeof rejectedVideoDraft>> }) {
  return (
    <section aria-label="未通过审校的阶段稿" className="min-w-0 space-y-4 wrap-anywhere">
      <div className="space-y-2 text-sm leading-6">
        <h3 className="font-semibold text-destructive">未通过审校 · 只读阶段稿</h3>
        <p className="text-muted-foreground">这份稿件仅供核对，不能导出或用于替换。</p>
        {!!draft.issues.length && (
          <ul aria-label="审校问题" className="list-disc space-y-1 pl-5">
            {draft.issues.map((issue, index) => <li key={index} className="whitespace-pre-wrap">{issue}</li>)}
          </ul>
        )}
      </div>
      <OutlinePreview result={draft.result} />
    </section>
  );
}
