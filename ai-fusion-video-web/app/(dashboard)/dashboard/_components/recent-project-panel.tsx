"use client";

import Link from "next/link";
import { ArrowRight, Loader2, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { ReplacementSource } from "@/components/outline-workflow/automatic-replacement";
import type { Project } from "@/lib/api/project";
import { isFailedProjectVideo } from "@/lib/outline-review-draft";
import { isOutlineJobActive, OUTLINE_JOB_LABELS, type OutlineWorkflowRow } from "@/lib/api/outline-workflow";

interface RecentProjectPanelProps {
  projects: Project[];
  rows: OutlineWorkflowRow[];
  loading: boolean;
  error: string | null;
  onRefresh: () => void;
  onPreview: (id: string, name: string) => void;
  onAuto: (source: ReplacementSource) => void;
}

const dateFormatter = new Intl.DateTimeFormat("zh-CN", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });

export function RecentProjectPanel({ projects, rows, loading, error, onRefresh, onPreview, onAuto }: RecentProjectPanelProps) {
  const byProject = new Map(rows.map((row) => [row.projectId, row]));
  return (
    <section aria-labelledby="recent-projects-title" className="min-w-0">
      <div className="flex items-center justify-between gap-3 border-b border-border/60 pb-3">
        <div className="flex items-center gap-2">
          <h2 id="recent-projects-title" className="text-base font-semibold">最近项目</h2>
          <Button variant="ghost" size="icon-sm" aria-label="刷新最近项目" disabled={loading} onClick={onRefresh}>
            <RefreshCw className={loading ? "animate-spin motion-reduce:animate-none" : "text-muted-foreground"} />
          </Button>
        </div>
        <Link href="/projects" className="inline-flex items-center gap-2 text-sm hover:text-[var(--cinnabar)] focus-visible:outline-2 focus-visible:outline-ring">
          查看全部项目 <ArrowRight className="size-4" />
        </Link>
      </div>
      {error ? (
        <div className="space-y-3 py-5">
          <p role="alert" className="text-sm leading-6 text-destructive">{error}</p>
          <Button variant="outline" size="sm" disabled={loading} onClick={onRefresh}>重新加载</Button>
        </div>
      ) : loading && !projects.length ? (
        <p role="status" className="flex items-center gap-2 py-6 text-sm text-muted-foreground">
          <Loader2 className="size-4 animate-spin motion-reduce:animate-none" />正在加载项目
        </p>
      ) : projects.length ? (
        <ol className="divide-y divide-border/45 border-b border-border/45">
          {projects.slice(0, 6).map((project) => {
            const row = byProject.get(project.id);
            const original = row?.original;
            const replacement = row?.replacement?.sourceJobId === original?.id ? row?.replacement : null;
            const latest = replacement ?? original;
            const failedVideo = isFailedProjectVideo(latest);
            const updated = latest?.updatedAt ?? project.updateTime;
            const episodeCount = original?.pipelineProgress?.totalEpisodes;
            return (
              <li key={project.id} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-2 py-3 @3xl:grid-cols-[minmax(0,2fr)_1fr_1fr_minmax(13rem,auto)]">
                <Link href={`/projects?project=${project.id}`} className="flex min-w-0 items-baseline gap-3 hover:text-[var(--cinnabar)] focus-visible:outline-2 focus-visible:outline-ring">
                  <span className="studio-title truncate text-lg font-semibold">{project.name}</span>
                  {!!episodeCount && <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{episodeCount} 集</span>}
                </Link>
                <span className="text-sm text-muted-foreground max-sm:max-w-32 max-sm:text-right">{latest ? `${replacement ? "替换稿" : "原稿"} · ${latest.mappingReviewRequired ? "待核对集数" : OUTLINE_JOB_LABELS[latest.status]}` : "待导入原稿"}</span>
                <time className="text-xs tabular-nums text-muted-foreground" dateTime={updated}>{dateFormatter.format(new Date(updated))}</time>
                <div className="flex flex-wrap justify-end gap-2 max-sm:col-span-full max-sm:justify-start">
                  {latest && (failedVideo || latest.fileUrl || latest.mappingReviewRequired || latest.kind === "replacement") && (
                    <Button variant="ghost" size="sm" onClick={() => onPreview(latest.id, project.name)}>
                      {failedVideo ? "查看详情" : latest.mappingReviewRequired ? "核对集数" : latest.fileUrl ? (replacement ? "查看替换稿" : "查看原稿") : "查看进度"}
                    </Button>
                  )}
                  {original?.status === "completed" && !isOutlineJobActive(replacement) && (
                    <Button size="sm" variant="outline" onClick={() => onAuto({ projectId: project.id, originalJobId: original.id, name: project.name })}>
                      自动替换
                    </Button>
                  )}
                  {!original && <Button variant="outline" size="sm" nativeButton={false} render={<Link href={`/projects?project=${project.id}`} />}>导入原稿</Button>}
                </div>
              </li>
            );
          })}
        </ol>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border/40 py-8 text-sm text-muted-foreground">
          <p>暂无项目。</p>
          <a href="/templates/outline-template.xlsx" download className="text-foreground underline decoration-border underline-offset-4 hover:text-[var(--cinnabar)]">下载大纲模板</a>
        </div>
      )}
    </section>
  );
}
