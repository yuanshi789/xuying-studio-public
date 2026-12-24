"use client";

import type { OutlineResult } from "@/app/(dashboard)/projects/[id]/outlines/_lib/outline-model";

export function OutlinePreview({ result, coreOnly = false }: { result: OutlineResult; coreOnly?: boolean }) {
  return (
    <div className="space-y-6">
      {!coreOnly && <><p className="border-b border-border/20 pb-4 text-xs leading-6 text-muted-foreground">
        共 {result.episodes.length} 集 · {result.events.length} 个核心事件 ·{" "}
        {result.characters.length} 位核心人物
      </p>
      <section className="divide-y divide-border/20 overflow-hidden rounded-lg border border-border/30 bg-background/70" aria-label="每集大纲">
        {result.episodes.map((episode) => (
          <details
            key={episode.episode}
            className="p-4 transition-colors open:bg-card hover:bg-card motion-reduce:transition-none"
          >
            <summary className="cursor-pointer text-sm font-semibold leading-7 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring">
              <span className="text-primary">第 {episode.episode} 集</span>
              <span className="ml-3 font-normal text-muted-foreground">
                {episode.summary}
              </span>
            </summary>
            <dl className="mt-4 space-y-4 border-t border-border/20 pt-4 text-sm leading-7">
              <div>
                <dt className="font-medium">剧情梗概</dt>
                <dd className="whitespace-pre-wrap text-muted-foreground">
                  {episode.synopsis}
                </dd>
              </div>
              <div>
                <dt className="font-medium">本集内容</dt>
                <dd className="whitespace-pre-wrap text-muted-foreground">
                  {episode.content}
                </dd>
              </div>
            </dl>
          </details>
        ))}
      </section></>}
      <details className="border-b border-border/20 pb-5">
        <summary className="cursor-pointer text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring">
          核心事件（{result.events.length}）
        </summary>
        <div className="mt-3 space-y-4">
          {result.events.map((event) => (
            <article
              key={event.id}
              className="space-y-1 border-b border-border/20 pb-3 text-sm"
            >
              <h3 className="font-medium">
                {event.id}. {event.event}
              </h3>
              <p className="text-xs text-muted-foreground">
                涉及集数：{event.episodes} · 关键人物：{event.characters}
              </p>
              <p className="whitespace-pre-wrap leading-7">
                {event.description}
              </p>
              <p className="text-muted-foreground">{event.result}</p>
            </article>
          ))}
        </div>
      </details>
      <details className="border-b border-border/20 pb-5">
        <summary className="cursor-pointer text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring">
          核心人物（{result.characters.length}）
        </summary>
        <div className="mt-3 space-y-4">
          {result.characters.map((person) => (
            <article
              key={person.id}
              className="space-y-1 border-b border-border/20 pb-3 text-sm"
            >
              <h3 className="font-medium">
                {person.name} · {person.identity}
              </h3>
              <p className="text-muted-foreground">{person.traits}</p>
              <p className="whitespace-pre-wrap leading-7">{person.arc}</p>
              <p className="text-muted-foreground">{person.outcome}</p>
            </article>
          ))}
        </div>
      </details>
      {!!result.notes.length && (
        <details className="text-xs leading-6 text-muted-foreground">
          <summary className="w-fit cursor-pointer font-medium focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring">
            生成备注（{result.notes.length}）
          </summary>
          <div className="mt-3 space-y-2">
            {result.notes.map((note, index) => (
              <p key={index}>{note}</p>
            ))}
          </div>
        </details>
      )}
    </div>
  );
}
