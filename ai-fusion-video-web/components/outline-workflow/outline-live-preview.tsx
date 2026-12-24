"use client";

import type { OutlineLivePreview as PreviewData, OutlineJobStatus } from "@/lib/api/outline-workflow";
import { countOutlineWords } from "@/app/(dashboard)/projects/[id]/outlines/_lib/outline-model";
import { OutlinePreview } from "./outline-preview";
import { useOutlineLivePreview } from "./use-outline-live-preview";
import { rejectedVideoDraft } from "@/lib/outline-review-draft";
import { RejectedVideoDraft } from "./rejected-video-draft";

export function LiveOutlineResult({ data }: { data: PreviewData }) {
  const final = data.job.status === "completed" && data.job.result;
  if (final) return <OutlinePreview result={final} />;
  const draft = rejectedVideoDraft(data.job);
  if (draft) return <RejectedVideoDraft draft={draft} />;
  if (data.job.kind !== "original") return null;
  return (
    <section aria-label="已生成的分集大纲" className="space-y-4">
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-semibold">{data.job.previewIdentity ? "本轮已生成" : "已生成"} {data.episodes.length} / {data.job.expectedEpisodes.length} 集</h3>
        <p className="text-xs text-muted-foreground">{data.job.modelReviewPerformed === false ? "单次生成，未进行模型复核" : "阶段稿，以最终导出为准"}</p>
      </header>
      {data.unreadableEpisodes.length > 0 && <p role="alert" className="text-xs text-destructive">第 {data.unreadableEpisodes.join("、")} 集预览暂不可读，原文件已保留。</p>}
      {!data.episodes.length && <p className="text-sm text-muted-foreground">分集稿保存后会自动显示。</p>}
      <div className="divide-y divide-border/20">
        {data.episodes.map(({ result, needsReview }) => {
          const episode = result.episodes[0];
          return (
            <details key={episode.episode} className="py-4">
              <summary className="cursor-pointer text-sm leading-7 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring">
                <span className="font-semibold text-primary">第 {episode.episode} 集</span>
                <span className="ml-3 text-xs text-muted-foreground">{data.job.modelReviewPerformed === false ? "已生成" : needsReview ? "含备注" : "阶段稿"}</span>
                <span className="mt-1 block text-muted-foreground">{episode.summary}</span>
              </summary>
              <dl className="mt-4 space-y-4 text-sm leading-7">
                {([ ["summary", "剧情简介"], ["synopsis", "剧情梗概"], ["content", "本集内容"] ] as const).map(([field, label]) => (
                  <div key={field}>
                    <dt className="font-medium">{label}<span className="ml-2 text-xs font-normal text-muted-foreground">{countOutlineWords(episode[field])} 字</span></dt>
                    <dd className="whitespace-pre-wrap break-words">{episode[field]}</dd>
                  </div>
                ))}
              </dl>
              <div className="mt-4"><OutlinePreview result={result} coreOnly /></div>
            </details>
          );
        })}
      </div>
    </section>
  );
}

export function OutlineLivePreview({ jobId, status }: { jobId: string; status: OutlineJobStatus }) {
  const { data, error } = useOutlineLivePreview(jobId, status);
  return <div className="space-y-3">
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {data ? <LiveOutlineResult data={data} /> : !error && <p role="status" className="text-sm text-muted-foreground">正在读取分集稿…</p>}
  </div>;
}
