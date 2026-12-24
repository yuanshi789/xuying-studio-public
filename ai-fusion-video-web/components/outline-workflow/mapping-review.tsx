"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import type {
  WorkflowMapping,
  WorkflowMappingRow,
} from "@/lib/api/outline-workflow";

const rowTypes = [
  { value: "rule", label: "替换规则" },
  { value: "header", label: "表头" },
  { value: "title", label: "标题" },
  { value: "note", label: "说明" },
];

export function MappingReview({
  mapping,
  busy,
  onSubmit,
}: {
  mapping: WorkflowMapping;
  busy: boolean;
  onSubmit: (mapping: WorkflowMapping) => Promise<void>;
}) {
  const [rows, setRows] = useState(
    mapping.rows.map((row) => ({
      ...row,
      episodeText: row.episodes.join("、"),
    })),
  );
  const [error, setError] = useState<string | null>(null);
  const submit = async () => {
    setError(null);
    const updated: WorkflowMappingRow[] = [];
    for (const row of rows) {
      const segments = row.episodeText.trim()
        ? row.episodeText.trim().split(/[、,，\s]+/)
        : [];
      if (
        row.type === "rule" &&
        (!segments.length ||
          segments.some(
            (value) =>
              !/^\d+$/.test(value) ||
              !Number.isSafeInteger(Number(value)) ||
              Number(value) < 1,
          ))
      ) {
        setError(
          `${row.sheetName} 第 ${row.rowNumber} 行需要明确的集号，多个集号用逗号分隔`,
        );
        return;
      }
      updated.push({
        sheetName: row.sheetName,
        rowNumber: row.rowNumber,
        type: row.type,
        episodes: row.type === "rule" ? [...new Set(segments.map(Number))] : [],
        reason: row.reason,
        confidence: "clear",
      });
    }
    await onSubmit({ kind: "mapping", rows: updated, notes: mapping.notes });
  };
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        部分内容无法确定替换范围。请对照替换表核对每行类型与集号，然后继续生成。
      </p>
      {rows.map((row, index) => (
        <div
          key={`${row.sheetName}:${row.rowNumber}`}
          className="space-y-3 rounded-lg border border-border/30 p-4"
        >
          <p className="text-sm font-medium">
            {row.sheetName} · 第 {row.rowNumber} 行
            {row.confidence === "ambiguous" && (
              <span className="ml-2 text-xs text-destructive">需确认</span>
            )}
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor={`mapping-type-${index}`}>内容类型</Label>
              <Select
                items={rowTypes}
                value={row.type}
                disabled={busy}
                onValueChange={(value) => {
                  if (value)
                    setRows(
                      rows.map((item, i) =>
                        i === index
                          ? {
                              ...item,
                              type: value as WorkflowMappingRow["type"],
                            }
                          : item,
                      ),
                    );
                }}
              >
                <SelectTrigger id={`mapping-type-${index}`} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectGroup>
                    {rowTypes.map((item) => (
                      <SelectItem key={item.value} value={item.value}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-2">
              <Label htmlFor={`mapping-episodes-${index}`}>涉及集号</Label>
              <Input
                id={`mapping-episodes-${index}`}
                placeholder="例如：1, 2, 5"
                value={row.episodeText}
                disabled={busy || row.type !== "rule"}
                onChange={(event) =>
                  setRows(
                    rows.map((item, i) =>
                      i === index
                        ? { ...item, episodeText: event.target.value }
                        : item,
                    ),
                  )
                }
              />
            </div>
          </div>
          <p className="text-xs leading-6 text-muted-foreground">
            {row.reason}
          </p>
        </div>
      ))}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <Button disabled={busy} onClick={() => void submit()}>
        确认范围并继续生成
      </Button>
    </div>
  );
}
