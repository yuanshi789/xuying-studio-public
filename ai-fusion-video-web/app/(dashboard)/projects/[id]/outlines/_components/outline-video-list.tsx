"use client";

import {
  inspectEpisodeAssignments,
  type OutlineVideoFile,
} from "@/lib/outline-video-files";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export interface VideoSelection {
  video: OutlineVideoFile;
  episode: number | null;
  selected: boolean;
  status: "pending" | "running" | "done" | "error";
}

export function OutlineVideoList({
  videos,
  disabled,
  onChange,
}: {
  videos: VideoSelection[];
  disabled: boolean;
  onChange: (videos: VideoSelection[]) => void;
}) {
  const selected = videos.filter((row) => row.selected);
  const issues = inspectEpisodeAssignments(
    selected.map((row) => ({ id: row.video.id, episode: row.episode })),
  );
  const statuses = {
    pending: "待处理",
    running: "处理中",
    done: "已完成",
    error: "未完成",
  };
  const change = (index: number, patch: Partial<VideoSelection>) =>
    onChange(
      videos.map((row, at) => (at === index ? { ...row, ...patch } : row)),
    );
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm">
          共 {videos.length} 个视频，已选择 {selected.length} 集
        </p>
        <div className="flex gap-2">
          <Button
            variant="ghost"
            disabled={disabled}
            onClick={() =>
              onChange(videos.map((row) => ({ ...row, selected: true })))
            }
          >
            全选
          </Button>
          <Button
            variant="ghost"
            disabled={disabled}
            onClick={() =>
              onChange(videos.map((row) => ({ ...row, selected: false })))
            }
          >
            清空选择
          </Button>
        </div>
      </div>
      {(issues.invalidIds.length > 0 ||
        issues.duplicateEpisodes.length > 0) && (
        <p role="alert" className="text-sm text-destructive">
          {issues.invalidIds.length > 0
            ? `${issues.invalidIds.length} 个视频需要填写集号。`
            : ""}
          {issues.duplicateEpisodes.length > 0
            ? `集号重复：${issues.duplicateEpisodes.join("、")}。`
            : ""}
        </p>
      )}
      {issues.missingRanges.length > 0 && (
        <p className="text-xs text-muted-foreground">
          本次选择未包含：
          {issues.missingRanges
            .map((range) =>
              range.start === range.end
                ? `第${range.start}集`
                : `第${range.start}–${range.end}集`,
            )
            .join("、")}
          。可按选中范围提取。
        </p>
      )}
      <div className="overflow-x-auto rounded-lg border border-border/20">
        <table className="w-full text-left text-sm">
          <thead className="bg-muted/40">
            <tr>
              <th className="p-3">选中</th>
              <th className="p-3">视频文件</th>
              <th className="p-3">对应集号</th>
              <th className="p-3">状态</th>
            </tr>
          </thead>
          <tbody>
            {videos.map((row, index) => (
              <tr key={row.video.id} className="border-t border-border/20">
                <td className="p-3">
                  <input
                    type="checkbox"
                    aria-label={`选择 ${row.video.relativePath}`}
                    checked={row.selected}
                    disabled={disabled}
                    onChange={(event) =>
                      change(index, { selected: event.target.checked })
                    }
                    className="size-4 accent-primary"
                  />
                </td>
                <td className="min-w-48 p-3">
                  <p className="break-all">{row.video.relativePath}</p>
                  <span className="text-xs text-muted-foreground">
                    {(row.video.file.size / 1024 / 1024).toFixed(1)} MB
                  </span>
                </td>
                <td className="w-28 min-w-28 p-3">
                  <Input
                    type="number"
                    min={1}
                    aria-label={`${row.video.relativePath} 对应集号`}
                    value={row.episode ?? ""}
                    disabled={disabled || row.status === "done"}
                    onChange={(event) =>
                      change(index, {
                        episode: event.target.value
                          ? Number(event.target.value)
                          : null,
                      })
                    }
                  />
                </td>
                <td className="whitespace-nowrap p-3">
                  <span className={cn(
                    "inline-flex items-center rounded-full px-2 py-1 text-xs",
                    row.status === "done"
                      ? "bg-success text-success-foreground"
                      : row.status === "running"
                        ? "bg-primary/5 text-primary"
                        : row.status === "error"
                          ? "bg-destructive/10 text-destructive"
                          : "bg-muted/60 text-muted-foreground",
                  )}>
                    {statuses[row.status]}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted-foreground">
        集号由文件名建议，请检查后开始。系统逐集处理，单个视频最大 100
        MB；完成项可保留，失败项可重试。
      </p>
    </div>
  );
}
