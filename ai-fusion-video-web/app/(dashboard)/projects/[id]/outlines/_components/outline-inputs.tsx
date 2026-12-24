"use client";

import type { ChangeEvent } from "react";
import { FileSpreadsheet, Loader2 } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import type { AiModel } from "@/lib/api/ai-model";
import type { OutlineWorkbook } from "@/lib/api/outline";
import { resolveMediaUrl } from "@/lib/api/client";
import type { OutlineRules } from "../_lib/outline-model";

export interface OutlineMaterial {
  file: File;
  workbook: OutlineWorkbook;
}

interface WorkbookInputProps {
  id: string;
  label: string;
  material: OutlineMaterial | null;
  disabled: boolean;
  loading?: boolean;
  onSelect: (file: File) => void;
}

export function WorkbookInput({
  id,
  label,
  material,
  disabled,
  loading,
  onSelect,
}: WorkbookInputProps) {
  return (
    <div className="min-w-0 space-y-2">
      <Label htmlFor={id}>
        <FileSpreadsheet className="size-4" />
        {label}
      </Label>
      <Input
        id={id}
        type="file"
        accept=".xlsx"
        disabled={disabled}
        onChange={(event) => {
          const file = event.target.files?.[0];
          if (file) onSelect(file);
          event.target.value = "";
        }}
      />
      {loading && (
        <p
          role="status"
          className="flex items-center gap-2 text-xs text-muted-foreground"
        >
          <Loader2 className="size-3 animate-spin motion-reduce:animate-none" />
          正在读取工作簿
        </p>
      )}
      {material && (
        <div className="space-y-2 text-xs text-muted-foreground">
          <p className="break-all leading-relaxed">
            {material.workbook.fileName} · {material.workbook.sheets.length}{" "}
            张工作表{" "}
            <a
              href={resolveMediaUrl(material.workbook.sourceUrl)!}
              target="_blank"
              rel="noopener noreferrer"
              className="text-primary underline underline-offset-4"
            >
              查看源文件
            </a>
          </p>
          <details>
            <summary className="cursor-pointer">查看文件内容</summary>
            <div className="mt-2 space-y-3">
              {material.workbook.sheets.map((sheet) => (
                <div key={sheet.name}>
                  <h3 className="font-medium text-foreground">{sheet.name}</h3>
                  <div className="mt-1 overflow-x-auto">
                    <table className="w-full text-left">
                      <tbody>
                        {sheet.rows
                          .filter((row) =>
                            row.cells.some((cell) => cell.trim()),
                          )
                          .map((row) => (
                            <tr
                              key={row.rowNumber}
                              className="border-b border-border/20"
                            >
                              <th className="whitespace-nowrap p-2 font-normal">
                                行 {row.rowNumber}
                              </th>
                              {row.cells.map((cell, index) => (
                                <td
                                  key={index}
                                  className="min-w-32 whitespace-pre-wrap p-2 align-top"
                                >
                                  {cell}
                                </td>
                              ))}
                            </tr>
                          ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              ))}
            </div>
          </details>
        </div>
      )}
    </div>
  );
}

export function OutlineModelField({
  models,
  value,
  disabled,
  onChange,
}: {
  models: AiModel[];
  value: number | null;
  disabled: boolean;
  onChange: (value: number) => void;
}) {
  const items = models.map((model) => ({
    value: String(model.id),
    label: model.name,
  }));
  return (
    <div className="space-y-2">
      <Label htmlFor="outline-model">分析模型</Label>
      <Select
        items={items}
        value={value === null ? null : String(value)}
        onValueChange={(next) => {
          if (next) onChange(Number(next));
        }}
        disabled={disabled || !models.length}
      >
        <SelectTrigger id="outline-model" className="w-full">
          <SelectValue placeholder="选择模型" />
        </SelectTrigger>
        <SelectContent>
          <SelectGroup>
            {items.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectGroup>
        </SelectContent>
      </Select>
      {!models.length && (
        <p className="text-xs text-muted-foreground">
          请先在 AI 配置中启用可用模型；原文提取需要能读取图片内容的对话模型。
        </p>
      )}
    </div>
  );
}

export function OutlineRuleFields({
  rules,
  onChange,
  disabled,
}: {
  rules: OutlineRules;
  onChange: (rules: OutlineRules) => void;
  disabled: boolean;
}) {
  return (
    <fieldset className="space-y-3 border-t border-border/20 pt-4" disabled={disabled}>
      <legend className="text-sm font-medium">字数要求</legend>
      <div className="grid grid-cols-2 gap-3">
        {(
          [
            ["summary", "剧情简介"],
            ["synopsis", "剧情梗概"],
            ["content", "本集内容"],
            ["tolerance", "浮动比例（%）"],
          ] as const
        ).map(([key, label]) => (
          <div key={key} className="space-y-1.5">
            <Label htmlFor={`rule-${key}`} className="text-xs">
              {label}
            </Label>
            <Input
              id={`rule-${key}`}
              type="number"
              min={key === "tolerance" ? 0 : 1}
              max={key === "tolerance" ? 99 : 10000}
              step={1}
              value={rules[key]}
              onChange={(event) =>
                onChange({ ...rules, [key]: Number(event.target.value) })
              }
            />
          </div>
        ))}
      </div>
      <p className="text-xs text-muted-foreground">
        汉字、字母、数字计入字数，标点和空白不计；生成后自动检查。
      </p>
    </fieldset>
  );
}

export function FileChoice({
  id,
  label,
  directory,
  disabled,
  onFiles,
}: {
  id: string;
  label: string;
  directory?: boolean;
  disabled: boolean;
  onFiles: (files: File[]) => void;
}) {
  const changed = (event: ChangeEvent<HTMLInputElement>) => {
    onFiles(Array.from(event.target.files ?? []));
    event.target.value = "";
  };
  return (
    <div className="min-w-0 space-y-2">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        type="file"
        multiple
        disabled={disabled}
        accept={directory ? undefined : ".mp4,.mov,.webm,.mpeg"}
        ref={(node) => {
          if (node && directory) node.setAttribute("webkitdirectory", "");
        }}
        onChange={changed}
      />
    </div>
  );
}

export function OutlineRunStatus({
  active,
  status,
  error,
  text,
  disconnected,
  onCancel,
  onReconnect,
}: {
  active: boolean;
  status: string;
  error: string | null;
  text: string;
  disconnected: boolean;
  onCancel: () => void;
  onReconnect: () => void;
}) {
  if (!status && !error) return null;
  return (
    <section aria-label="当前任务" className="rounded-xl bg-primary/5 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p role="status" className="flex items-center gap-2 text-sm">
          {active && <Loader2 className="size-4 animate-spin motion-reduce:animate-none" />}
          {status}
        </p>
        <div className="flex gap-2">
          {active && (
            <Button variant="outline" onClick={onCancel}>
              停止
            </Button>
          )}
          {disconnected && !active && (
            <Button variant="outline" onClick={onReconnect}>
              恢复连接
            </Button>
          )}
        </div>
      </div>
      {error && (
        <p role="alert" className="mt-2 text-sm text-destructive">
          {error}
        </p>
      )}
      {text && (
        <details className="mt-3">
          <summary className="cursor-pointer text-xs text-muted-foreground">
            查看模型回复
          </summary>
          <pre className="mt-2 whitespace-pre-wrap break-all text-xs leading-relaxed">
            {text}
          </pre>
        </details>
      )}
    </section>
  );
}
