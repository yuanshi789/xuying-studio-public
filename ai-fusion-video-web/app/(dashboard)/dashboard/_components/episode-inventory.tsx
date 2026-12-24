"use client";

import { Input } from "@/components/ui/input";
import type { AssignedVideo } from "./use-extraction-upload";
import type { inspectEpisodeAssignments } from "@/lib/outline-video-files";

export function EpisodeInventory({
  videos,
  onChange,
  disabled,
  assignments,
  ignored,
  unsupported,
}: {
  videos: AssignedVideo[];
  onChange: (videos: AssignedVideo[]) => void;
  disabled: boolean;
  assignments: ReturnType<typeof inspectEpisodeAssignments>;
  ignored: string[];
  unsupported: string[];
}) {
  if (!videos.length && !unsupported.length) return null;
  return (
    <div className="space-y-3 border-t border-border/20 pt-5 text-sm">
      {!!unsupported.length && (
        <p role="alert" className="text-destructive">
          以下视频格式暂不支持，请转为 MP4 后重新选择：
          {unsupported.join("、")}
        </p>
      )}
      {!!assignments.invalidIds.length && (
        <p role="alert" className="text-destructive">
          有 {assignments.invalidIds.length}{" "}
          个文件无法确定集号，请展开清单填写。
        </p>
      )}
      {!!assignments.duplicateEpisodes.length && (
        <p role="alert" className="text-destructive">
          集号重复：{assignments.duplicateEpisodes.join("、")}，请核对。
        </p>
      )}
      {!!videos.length && !videos.some((video) => video.episode === 1) && (
        <p role="alert" className="text-destructive">
          全集视频需要从第 1 集开始，请补齐文件或核对集号。
        </p>
      )}
      {!!assignments.missingRanges.length && (
        <p className="text-muted-foreground">
          集号存在间隔：
          {assignments.missingRanges
            .map(({ start, end }) =>
              start === end ? start : `${start}–${end}`,
            )
            .join("、")}
          ，请补齐缺少的视频后再提取。
        </p>
      )}
      <details
        className="group"
        open={
          !!assignments.invalidIds.length ||
          !!assignments.duplicateEpisodes.length
        }
      >
        <summary className="w-fit cursor-pointer font-medium underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring">
          核对 {videos.length} 集视频
        </summary>
        <div className="mt-4 divide-y divide-border/20 rounded-lg border border-border/20 bg-background/70">
          {videos.map((video) => (
            <div key={video.id} className="flex items-center gap-3 p-3 transition-colors hover:bg-muted/30 motion-reduce:transition-none">
              <span className="min-w-0 flex-1 break-all text-xs text-muted-foreground">
                {video.relativePath}
              </span>
              <span className="text-xs">第</span>
              <Input
                type="number"
                min={1}
                step={1}
                className="w-20"
                aria-label={`${video.file.name} 的集号`}
                value={video.episode ?? ""}
                disabled={disabled}
                onChange={(event) =>
                  onChange(
                    videos.map((item) =>
                      item.id === video.id
                        ? {
                            ...item,
                            episode: event.target.value
                              ? Number(event.target.value)
                              : null,
                          }
                        : item,
                    ),
                  )
                }
              />
              <span className="text-xs">集</span>
            </div>
          ))}
        </div>
      </details>
      {!!ignored.length && (
        <details className="text-xs text-muted-foreground">
          <summary className="w-fit cursor-pointer">
            已忽略 {ignored.length} 项非视频或隐藏文件
          </summary>
          <p className="mt-2 break-all">{ignored.join("、")}</p>
        </details>
      )}
    </div>
  );
}
