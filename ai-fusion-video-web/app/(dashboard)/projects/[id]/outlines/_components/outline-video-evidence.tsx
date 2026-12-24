"use client";

import { FileAudio, Images } from "lucide-react";
import { resolveMediaUrl } from "@/lib/api/client";
import type { OutlineVideoEvidenceContext } from "../_lib/outline-video-evidence";

export function OutlineVideoEvidence({
  context,
}: {
  context: OutlineVideoEvidenceContext;
}) {
  return (
    <details className="border-t border-border/30 py-5">
      <summary className="cursor-pointer text-sm font-medium">
        <Images className="mr-2 inline size-4" />
        {context.fileName} · 画面与语音材料
      </summary>
      <div className="mt-4 space-y-4 text-sm">
        <p className="text-muted-foreground">
          时长 {context.durationSeconds.toFixed(1)} 秒 · 每约{" "}
          {context.sampleIntervalSeconds.toFixed(1)} 秒抽取一帧 ·{" "}
          {context.frames.length} 张画面 · {context.chunkCount} 个分析块
        </p>
        {context.warnings.length > 0 && (
          <ul className="space-y-1 rounded-lg border border-border/20 bg-background/70 p-3">
            {context.warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        )}
        <div className="flex flex-wrap gap-3">
          <a
            href={resolveMediaUrl(context.sourceUrl)!}
            target="_blank"
            rel="noopener noreferrer"
            className="text-primary underline underline-offset-4"
          >
            源视频
          </a>
          {context.transcriptUrl && (
            <a
              href={resolveMediaUrl(context.transcriptUrl)!}
              target="_blank"
              rel="noopener noreferrer"
              className="text-primary underline underline-offset-4"
            >
              语音转写文件
            </a>
          )}
        </div>
        <details>
          <summary className="cursor-pointer">
            <FileAudio className="mr-2 inline size-4" />
            语音转写 · {context.segments.length} 段
          </summary>
          {!context.segments.length ? (
            <p className="mt-2 text-muted-foreground">
              {context.hasAudio
                ? "未识别出可辨语音，本集依据画面证据整理。"
                : "源视频没有音轨，本集依据画面证据整理。"}
            </p>
          ) : (
            <ol className="mt-3 space-y-2">
              {context.segments.map((segment, index) => (
                <li key={index}>
                  <span className="mr-2 text-xs text-muted-foreground">
                    {segment.start.toFixed(1)}–{segment.end.toFixed(1)} 秒
                  </span>
                  {segment.text}
                </li>
              ))}
            </ol>
          )}
        </details>
        <details>
          <summary className="cursor-pointer">抽帧时间与事实依据</summary>
          <div className="mt-3 flex flex-wrap gap-3">
            {context.frames.map((frame, index) => (
              <a
                key={index}
                href={resolveMediaUrl(frame.resourceUrl)!}
                target="_blank"
                rel="noopener noreferrer"
                className="text-xs text-primary underline underline-offset-4"
              >
                {frame.timestampSeconds.toFixed(1)} 秒画面
              </a>
            ))}
          </div>
          {context.evidence.map((block) => (
            <div key={block.chunkIndex} className="mt-3 space-y-1">
              <h3 className="font-medium">证据块 {block.chunkIndex}</h3>
              {block.facts.map((fact, index) => (
                <p key={index}>
                  <span className="mr-2 text-xs text-muted-foreground">
                    {fact.timestampSeconds.toFixed(1)} 秒
                  </span>
                  {fact.description}
                </p>
              ))}
              {block.notes.map((note, index) => (
                <p key={index} className="text-xs text-muted-foreground">
                  待确认：{note}
                </p>
              ))}
            </div>
          ))}
        </details>
      </div>
    </details>
  );
}
