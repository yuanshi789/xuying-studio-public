"use client";

import { useId, useRef, useState, type DragEvent } from "react";
import { FileSpreadsheet, Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { resolveMediaUrl } from "@/lib/api/client";
import { cn } from "@/lib/utils";

const MAX_WORKBOOK_BYTES = 10 * 1024 * 1024;

export function ReplacementWorkbookUpload({
  projectId,
  projectName,
  replacementFile,
  blockedReason,
  onFile,
}: {
  projectId: number;
  projectName: string;
  replacementFile?: { name: string; url: string } | null;
  blockedReason: string | null;
  onFile: (file: File) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const depth = useRef(0);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const hintId = useId();
  const disabled = blockedReason !== null;
  const acceptsDrag = (event: DragEvent<HTMLDivElement>) =>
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
    <div
      data-replacement-drop={projectId}
      role="group"
      aria-label={`${projectName}的替换表上传区`}
      aria-describedby={hintId}
      aria-disabled={disabled}
      className={cn(
        "rounded-lg border border-dashed border-border/40 bg-background/70 p-4 transition-colors duration-150 motion-reduce:transition-none",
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
        if (blockedReason) {
          setError(blockedReason);
          return;
        }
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
      <div className="space-y-3">
        {replacementFile ? (
          <a
            href={resolveMediaUrl(replacementFile.url)!}
            target="_blank"
            rel="noopener noreferrer"
            className="flex items-start gap-2 break-all text-sm text-primary underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring"
          >
            <FileSpreadsheet className="mt-0.5 size-4 shrink-0" />
            {replacementFile.name}
          </a>
        ) : (
          <p className="text-sm text-muted-foreground">拖入编剧替换表，或选择文件</p>
        )}
        <input
          ref={input}
          id={`replacement-${projectId}`}
          aria-label={replacementFile ? "上传新替换表" : "上传替换表"}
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
        <Button
          variant="outline"
          disabled={disabled}
          onClick={() => input.current?.click()}
        >
          <Upload />
          {replacementFile ? "上传新替换表" : "上传替换表"}
        </Button>
        <p
          id={hintId}
          role="status"
          className={cn(
            "text-xs leading-6",
            dragging && !disabled ? "text-primary" : "text-muted-foreground",
          )}
        >
          {blockedReason ||
            (dragging
              ? "松开鼠标，上传并生成替换大纲"
              : ".xlsx · 最大 10 MB，上传后自动生成新稿")}
        </p>
        {error && (
          <p
            role="alert"
            className="break-words text-xs leading-6 text-destructive"
          >
            {error}
          </p>
        )}
      </div>
    </div>
  );
}
