"use client";

import { Plus, Trash2 } from "lucide-react";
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
import type { OutlineWorkbook } from "@/lib/api/outline";
import type { OutlineMapping } from "../_lib/outline-model";

export interface MappingDraft extends Omit<OutlineMapping, "episodes"> {
  episodeText: string;
}

export function OutlineMappings({
  workbook,
  mappings,
  disabled,
  onChange,
}: {
  workbook: OutlineWorkbook;
  mappings: MappingDraft[];
  disabled: boolean;
  onChange: (mappings: MappingDraft[]) => void;
}) {
  const rows = workbook.sheets.flatMap((sheet) =>
    sheet.rows
      .filter((row) => row.cells.some((cell) => cell.trim()))
      .map((row) => ({
        value: JSON.stringify([sheet.name, row.rowNumber]),
        label: `${sheet.name} · 行 ${row.rowNumber}`,
        text: row.cells.filter(Boolean).join(" | "),
      })),
  );
  const update = (index: number, patch: Partial<MappingDraft>) =>
    onChange(
      mappings.map((row, at) => (at === index ? { ...row, ...patch } : row)),
    );
  return (
    <section className="space-y-5 border-t border-border/30 pt-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="qm-display text-xl">替换映射</h2>
          <p className="mt-1 text-xs text-muted-foreground">
            系统会自动识别规则与对应集数，并在校验通过后生成替换大纲。
          </p>
        </div>
        <Button
          variant="outline"
          disabled={disabled || !rows.length}
          onClick={() => {
            const first = JSON.parse(rows[0].value) as [string, number];
            onChange([
              ...mappings,
              {
                sheetName: first[0],
                rowNumber: first[1],
                episodeText: "",
                reason: "手动指定",
              },
            ]);
          }}
        >
          <Plus />
          添加映射
        </Button>
      </div>
      {!mappings.length && (
        <p className="text-sm text-muted-foreground">
          映射生成后会自动显示；如果需要补充规则，也可以在这里调整。
        </p>
      )}
      {mappings.map((mapping, index) => {
        const value = JSON.stringify([mapping.sheetName, mapping.rowNumber]);
        const material = rows.find((row) => row.value === value);
        return (
          <div key={index} className="grid gap-4 border-t border-border/20 pt-5 sm:grid-cols-[2rem_minmax(0,1fr)]">
            <span className="pt-1 font-mono text-xs text-muted-foreground">{String(index + 1).padStart(2, "0")}</span>
            <div className="min-w-0 space-y-3">
              <div className="grid items-end gap-3 @xl:grid-cols-[1fr_1fr_auto]">
                <div className="space-y-1.5">
                  <Label htmlFor={`mapping-row-${index}`}>替换表位置</Label>
                  <Select
                    items={rows}
                    value={value}
                    disabled={disabled}
                    onValueChange={(next) => {
                      if (next) {
                        const tuple = JSON.parse(next) as [string, number];
                        update(index, {
                          sheetName: tuple[0],
                          rowNumber: tuple[1],
                        });
                      }
                    }}
                  >
                    <SelectTrigger id={`mapping-row-${index}`} className="w-full">
                      <SelectValue placeholder="选择替换规则" />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectGroup>
                        {rows.map((row) => (
                          <SelectItem key={row.value} value={row.value}>
                            {row.label}
                          </SelectItem>
                        ))}
                      </SelectGroup>
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor={`mapping-episodes-${index}`}>对应集数</Label>
                  <Input
                    id={`mapping-episodes-${index}`}
                    disabled={disabled}
                    value={mapping.episodeText}
                    onChange={(event) =>
                      update(index, { episodeText: event.target.value })
                    }
                    placeholder="例如 1, 3, 5"
                  />
                </div>
                <Button
                  variant="destructive-ghost"
                  size="icon"
                  disabled={disabled}
                  aria-label={`移除第 ${index + 1} 项映射`}
                  onClick={() =>
                    onChange(mappings.filter((_, at) => at !== index))
                  }
                >
                  <Trash2 />
                </Button>
              </div>
              <details className="text-xs">
                <summary className="cursor-pointer text-muted-foreground">
                  规则内容与定位依据
                </summary>
                <p className="mt-2 whitespace-pre-wrap leading-relaxed">
                  {material?.text}
                </p>
                <p className="mt-2 text-muted-foreground">{mapping.reason}</p>
              </details>
            </div>
          </div>
        );
      })}
    </section>
  );
}
