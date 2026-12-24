"use client";

import { useId, useRef, useState, type DragEvent } from "react";
import { Button } from "@/components/ui/button";
import { resolveMediaUrl } from "@/lib/api/client";
import { cn } from "@/lib/utils";

const MAX_WORKBOOK_BYTES = 10 * 1024 * 1024;

export function ReplacementWorkbookCell({
  projectId,
  projectName,
  replacementFile,
  blockedReason,
  onFile,
  onAuto,
  allowAuto,
  autoPlan,
}: {
  projectId: number;
  projectName: string;
  replacementFile?: { name: string; url: string } | null;
  blockedReason: string | null;
  onFile: (file: File) => void;
  onAuto: () => void;
  allowAuto: boolean;
  autoPlan: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  const depth = useRef(0);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const hintId = useId();
  const disabled = blockedReason !== null;
  const label = replacementFile && !autoPlan ? "上传新替换表" : "上传替换表";
  const acceptsDrag = (event: DragEvent<HTMLTableCellElement>) =>
    Array.from(event.dataTransfer.types).includes("Files");

  const selectFile = (files: File[]) => {
    if (blockedReason) {
      setError(blockedReason);
      return;
    }
    if (files.length !== 1) {
      setError("每次请拖入一份 .xlsx 替换表。");
      return;
    }
    const file = files[0];
    if (!file.name.toLowerCase().endsWith(".xlsx")) {
      setError("请选择 .xlsx 格式的 Excel 替换表。");
      return;
    }
    if (!file.size || file.size > MAX_WORKBOOK_BYTES) {
      setError(
        !file.size
          ? "替换表是空文件，请检查后重新上传。"
          : "替换表不能超过 10 MB。",
      );
      return;
    }
    setError(null);
    onFile(file);
  };

  return (
    <td
      data-label="替换方式"
      data-replacement-drop={projectId}
      aria-label={`${projectName}的替换表上传区`}
      aria-describedby={hintId}
      title={blockedReason ?? undefined}
      className={cn(
        "px-3 py-2 align-middle transition-colors duration-150 motion-reduce:transition-none @4xl:py-3 @4xl:pl-0",
        dragging &&
          !disabled &&
          "bg-primary/5 outline-2 -outline-offset-2 outline-primary",
      )}
      onDragEnter={(event) => {
        if (!acceptsDrag(event)) return;
        event.preventDefault();
        depth.current += 1;
        setDragging(true);
      }}
      onDragOver={(event) => {
        if (!acceptsDrag(event)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = disabled ? "none" : "copy";
      }}
      onDragLeave={(event) => {
        if (!acceptsDrag(event)) return;
        event.preventDefault();
        depth.current = Math.max(0, depth.current - 1);
        if (!depth.current) setDragging(false);
      }}
      onDrop={(event) => {
        if (!acceptsDrag(event)) return;
        event.preventDefault();
        depth.current = 0;
        setDragging(false);
        if (blockedReason) return;
        if (
          Array.from(event.dataTransfer.items).some(
            (item) =>
              item.kind === "file" && item.webkitGetAsEntry?.()?.isDirectory,
          )
        ) {
          setError("请拖入一份 .xlsx 文件，不能拖入文件夹。");
          return;
        }
        selectFile(Array.from(event.dataTransfer.files));
      }}
    >
      <div className="min-w-0">
        {replacementFile ? (
          <a
            href={resolveMediaUrl(replacementFile.url)!}
            target="_blank"
            rel="noopener noreferrer"
            download={replacementFile.name}
            title={`下载 ${replacementFile.name}`}
            className="block w-fit max-w-full pl-3 text-xs leading-6 wrap-anywhere text-muted-foreground underline decoration-border underline-offset-4 hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            {autoPlan ? "下载替换对照表" : replacementFile.name}
          </a>
        ) : null}
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="secondary" title="根据原文大纲拟定方案并生成新稿" disabled={!allowAuto} onClick={onAuto}>
            自动替换
          </Button>
          <Button size="sm" variant="ghost" title="选择或拖入 .xlsx 替换表，最大 10 MB" aria-describedby={hintId}
            disabled={disabled} onClick={() => input.current?.click()}>
            {label}
          </Button>
        </div>
        <input
          ref={input}
          id={`replacement-${projectId}`}
          aria-label={label}
          type="file"
          accept=".xlsx"
          className="sr-only"
          tabIndex={-1}
          disabled={disabled}
          onChange={(event) => {
            const files = Array.from(event.target.files ?? []);
            event.target.value = "";
            if (files.length) selectFile(files);
          }}
        />
        <p
          id={hintId}
          role="status"
          className={cn(
            "pl-3 text-xs leading-6",
            !dragging && "sr-only",
            dragging && !disabled ? "text-primary" : "text-muted-foreground",
          )}
        >
          {blockedReason ||
            (dragging
              ? "松开后按表生成替换稿"
              : "拖入 .xlsx 按表替换，最大 10 MB")}
        </p>
        {error && (
          <p
            role="alert"
            className="pl-3 text-xs leading-6 wrap-anywhere text-destructive"
          >
            {error}
          </p>
        )}
      </div>
    </td>
  );
}
