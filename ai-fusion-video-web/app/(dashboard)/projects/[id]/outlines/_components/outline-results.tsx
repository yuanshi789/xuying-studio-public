"use client";

import { useState } from "react";
import { Download, FileText, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { resolveEventEpisodes } from "@/lib/outline-episode-references";
import type { OutlineResult, OutlineRules } from "../_lib/outline-model";
import { countOutlineWords, wordCountIssues } from "../_lib/outline-model";

interface OutlineResultsProps {
  result: OutlineResult;
  rules: OutlineRules;
  source?: OutlineResult | null;
  busy: boolean;
  onExport: () => Promise<void>;
  onEdit: (result: OutlineResult) => void;
}

export function OutlineResults({
  result,
  rules,
  source,
  busy,
  onExport,
  onEdit,
}: OutlineResultsProps) {
  const [exporting, setExporting] = useState(false);
  const [editing, setEditing] = useState(false);
  const issues = wordCountIssues(result, rules);
  const eventIssues = result.events.flatMap((event) => {
    try {
      resolveEventEpisodes(
        event.episodes,
        result.episodes.map((row) => row.episode),
      );
      return [];
    } catch (error) {
      return [
        `事件 ${event.id}：${error instanceof Error ? error.message : "涉及集数无效"}`,
      ];
    }
  });
  const download = async () => {
    setExporting(true);
    try {
      await onExport();
    } finally {
      setExporting(false);
    }
  };
  const setText = (
    episode: number,
    field: "summary" | "synopsis" | "content",
    value: string,
  ) => {
    onEdit({
      ...result,
      episodes: result.episodes.map((row) =>
        row.episode === episode ? { ...row, [field]: value } : row,
      ),
    });
  };

  return (
    <section
      aria-labelledby="outline-result-title"
      className="@container/draft space-y-5"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-xs text-muted-foreground">当前稿件</p>
          <h2 id="outline-result-title" className="qm-work-title mt-2 text-2xl">
            {result.kind === "original" ? "原文大纲" : "替换后的大纲"}
          </h2>
          <p className="mt-2 text-xs text-muted-foreground">
            {result.episodes.length} 集 · {result.events.length} 个核心事件 ·{" "}
            {result.characters.length} 位核心人物
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            variant="outline"
            disabled={busy}
            onClick={() => setEditing((value) => !value)}
          >
            {editing ? "结束编辑" : "修订正文"}
          </Button>
          <Button
            disabled={
              busy || exporting || issues.length > 0 || eventIssues.length > 0
            }
            onClick={() => void download()}
          >
            {exporting ? <Loader2 className="animate-spin motion-reduce:animate-none" /> : <Download />}
            导出 Excel
          </Button>
        </div>
      </div>
      {issues.length > 0 && (
        <div
          role="alert"
          className="rounded-lg border border-destructive/30 bg-destructive/5 p-4 text-sm"
        >
          <p className="font-medium">有 {issues.length} 项字数未达到当前要求</p>
          <p className="mt-1 text-muted-foreground">
            可以点击“修订正文”逐集编辑，或调整创作设置中的字数目标与浮动比例；通过检查后即可导出。
          </p>
          <details className="mt-2">
            <summary className="cursor-pointer">查看字数检查</summary>
            <ul className="mt-2 space-y-1">
              {issues.map((issue) => (
                <li key={issue}>{issue}</li>
              ))}
            </ul>
          </details>
        </div>
      )}
      {eventIssues.length > 0 && (
        <div
          role="alert"
          className="rounded-lg border border-destructive/30 bg-destructive/5 p-4 text-sm"
        >
          <p className="font-medium">核心事件的涉及集数需要修订</p>
          <p className="mt-1 text-muted-foreground">
            点击“修订正文”，展开核心事件，填写本次大纲范围内的明确集数，例如“第1集、第3集”。
          </p>
          <ul className="mt-2 space-y-1">
            {eventIssues.map((issue) => (
              <li key={issue}>{issue}</li>
            ))}
          </ul>
        </div>
      )}
      {result.notes.length > 0 && (
        <div className="border-y border-border/30 py-4 text-sm">
          <h3 className="font-medium">系统处理说明</h3>
          <ul className="mt-2 space-y-1">
            {result.notes.map((note, index) => (
              <li key={index}>{note}</li>
            ))}
          </ul>
        </div>
      )}
      <nav aria-label="稿件目录" className="flex flex-wrap items-center gap-2 py-1">
        <span className="mr-2 text-xs text-muted-foreground">跳转至</span>
        {result.episodes.map((row) => (
          <a
            key={row.episode}
            href={`#draft-episode-${row.episode}`}
            className="rounded-lg px-2 py-1 font-mono text-xs text-muted-foreground transition-colors hover:bg-primary/5 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring motion-reduce:transition-none"
          >
            第 {row.episode} 集
          </a>
        ))}
        <a href="#draft-events" className="px-2 py-1 text-xs text-primary underline-offset-4 hover:underline">核心事件</a>
        <a href="#draft-characters" className="px-2 py-1 text-xs text-primary underline-offset-4 hover:underline">核心人物</a>
      </nav>
      <div className="divide-y divide-border/30 rounded-xl border border-border/30 bg-card">
        {result.episodes.map((row) => {
          const before = source?.episodes.find(
            (item) => item.episode === row.episode,
          );
          return (
            <article
              key={row.episode}
              id={`draft-episode-${row.episode}`}
              className="scroll-mt-6 p-5 sm:p-8"
            >
              <div className="mb-5 flex items-center justify-between gap-4 border-b border-border/20 pb-4">
                <h3 className="qm-work-title flex items-center gap-2 text-xl">
                  <FileText className="size-4 text-primary" />第 {row.episode} 集
                </h3>
                <span className="font-mono text-xs text-muted-foreground">{editing ? "编辑中" : "正文"}</span>
              </div>
              <div className="divide-y divide-border/20">
                {(
                  [
                    ["summary", "剧情简介"],
                    ["synopsis", "剧情梗概"],
                    ["content", "本集内容"],
                  ] as const
                ).map(([field, label]) => (
                  <div
                    key={field}
                    className="grid min-w-0 gap-3 py-5 first:pt-0 last:pb-0 @xl/draft:grid-cols-[6rem_minmax(0,1fr)] @xl/draft:gap-6"
                  >
                    <Label
                      htmlFor={`result-${row.episode}-${field}`}
                      className="flex flex-wrap items-start gap-2 self-start text-xs @xl/draft:flex-col"
                    >
                      {label}
                      <span className="font-normal text-muted-foreground">
                        {countOutlineWords(row[field])} 字
                        {before && before[field] !== row[field]
                          ? " · 已修改"
                          : ""}
                      </span>
                    </Label>
                    <div className="min-w-0 space-y-3">
                      {editing ? (
                        <Textarea
                          id={`result-${row.episode}-${field}`}
                          value={row[field]}
                          onChange={(event) =>
                            setText(row.episode, field, event.target.value)
                          }
                          className="min-h-40 bg-card text-sm leading-7"
                        />
                      ) : (
                        <p
                          id={`result-${row.episode}-${field}`}
                          className="whitespace-pre-wrap text-sm leading-7 text-foreground/85"
                        >
                          {row[field]}
                        </p>
                      )}
                      {before && (
                        <details className="text-xs text-muted-foreground">
                          <summary className="cursor-pointer">对照原文</summary>
                          <p className="mt-2 whitespace-pre-wrap leading-relaxed">
                            {before[field]}
                          </p>
                        </details>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </article>
          );
        })}
      </div>
      <details id="draft-events" className="scroll-mt-6 border-t border-border/30 py-5">
        <summary className="cursor-pointer font-medium">
          核心事件 · {result.events.length}
        </summary>
        <div className="mt-4 space-y-4">
          {result.events.map((row) => (
            <article
              key={row.id}
              className="border-t border-border/20 pt-3 text-sm first:border-0 first:pt-0"
            >
              {editing ? (
                <div className="grid gap-3 md:grid-cols-2">
                  {(
                    [
                      ["event", "核心事件"],
                      ["episodes", "涉及集数"],
                      ["characters", "关键人物"],
                      ["description", "事件概述"],
                      ["result", "推动作用 / 结果"],
                    ] as const
                  ).map(([field, label]) => (
                    <div key={field} className="space-y-1.5">
                      <Label htmlFor={`event-${row.id}-${field}`}>
                        {label}
                      </Label>
                      <Input
                        id={`event-${row.id}-${field}`}
                        value={row[field]}
                        onChange={(event) =>
                          onEdit({
                            ...result,
                            events: result.events.map((item) =>
                              item.id === row.id
                                ? { ...item, [field]: event.target.value }
                                : item,
                            ),
                          })
                        }
                      />
                    </div>
                  ))}
                </div>
              ) : (
                <>
                  <h3 className="font-medium">
                    {row.id}. {row.event}
                  </h3>
                  <p className="mt-1 text-xs text-muted-foreground">
                    涉及集数：{row.episodes} · 关键人物：{row.characters}
                  </p>
                  <p className="mt-2 whitespace-pre-wrap">{row.description}</p>
                  <p className="mt-2 whitespace-pre-wrap text-muted-foreground">
                    推动作用 / 结果：{row.result}
                  </p>
                </>
              )}
            </article>
          ))}
        </div>
      </details>
      <details id="draft-characters" className="scroll-mt-6 border-t border-border/30 py-5">
        <summary className="cursor-pointer font-medium">
          核心人物 · {result.characters.length}
        </summary>
        <div className="mt-4 grid gap-4 md:grid-cols-2">
          {result.characters.map((row) => (
            <article key={row.id} className="text-sm">
              {editing ? (
                <div className="space-y-3">
                  {(
                    [
                      ["name", "人物"],
                      ["identity", "身份 / 关系"],
                      ["traits", "人物特征"],
                      ["arc", "核心行动 / 人物弧光"],
                      ["outcome", "最终状态 / 剧情作用"],
                    ] as const
                  ).map(([field, label]) => (
                    <div key={field} className="space-y-1.5">
                      <Label htmlFor={`character-${row.id}-${field}`}>
                        {label}
                      </Label>
                      <Input
                        id={`character-${row.id}-${field}`}
                        value={row[field]}
                        onChange={(event) =>
                          onEdit({
                            ...result,
                            characters: result.characters.map((item) =>
                              item.id === row.id
                                ? { ...item, [field]: event.target.value }
                                : item,
                            ),
                          })
                        }
                      />
                    </div>
                  ))}
                </div>
              ) : (
                <>
                  <h3 className="font-medium">
                    {row.id}. {row.name}
                  </h3>
                  <p className="mt-1 text-muted-foreground">{row.identity}</p>
                  <p className="mt-2">{row.traits}</p>
                  <p className="mt-2">{row.arc}</p>
                  <p className="mt-2 text-muted-foreground">{row.outcome}</p>
                </>
              )}
            </article>
          ))}
        </div>
      </details>
      {editing && (
        <p className="text-xs text-muted-foreground">
          手动修订用于本次导出；服务器历史保留模型最初生成的版本。
        </p>
      )}
    </section>
  );
}
