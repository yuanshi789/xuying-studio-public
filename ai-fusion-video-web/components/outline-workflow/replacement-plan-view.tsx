import { ArrowRight, FileSpreadsheet } from "lucide-react";
import { resolveMediaUrl } from "@/lib/api/client";
import type { OutlineJobDetail } from "@/lib/api/outline-workflow";

export function ReplacementPlanView({ job }: { job: OutlineJobDetail }) {
  const rules = job.replacementPlan?.rules;
  return (
    <section aria-label="自动替换方案" className="space-y-3">
      {job.direction && <p className="whitespace-pre-wrap break-words text-sm leading-6">替换方向：{job.direction}</p>}
      {!!rules?.length && (
        <details className="rounded-lg border border-border/40" open={!job.result}>
          <summary className="cursor-pointer p-3 font-semibold focus-visible:outline-2 focus-visible:outline-ring">
            替换对照表（{rules.length} 条）
          </summary>
          <ul className="divide-y divide-border/30 border-t border-border/30">
            {rules.map((rule) => (
              <li key={rule.source} className="space-y-2 break-words p-3 text-sm">
                <p className="flex flex-wrap items-center gap-2 font-medium">
                  <span>{rule.source}</span><ArrowRight className="size-4 shrink-0 text-muted-foreground" aria-label="替换为" />
                  <span className="text-primary">{rule.target}</span>
                </p>
                <p className="leading-6">{rule.reason}</p>
                <p className="text-xs leading-5 text-muted-foreground">第 {rule.episodes.join("、")} 集</p>
              </li>
            ))}
          </ul>
        </details>
      )}
      {job.replacementFile && (
        <a href={resolveMediaUrl(job.replacementFile.url)!} download={job.replacementFile.name}
          className="inline-flex items-center gap-2 text-sm text-primary underline underline-offset-4">
          <FileSpreadsheet className="size-4" />下载替换对照表
        </a>
      )}
    </section>
  );
}
