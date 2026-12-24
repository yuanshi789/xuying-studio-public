"use client";

import type { AiModel } from "@/lib/api/ai-model";
import type { OutlineCapabilities } from "@/lib/api/outline-workflow";
import { extractionModelLabel } from "@/app/(dashboard)/projects/[id]/outlines/_lib/outline-model-selection";
import { getModelDisplayLabel } from "@/lib/model-display";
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

export function WorkflowSettings({
  id,
  models,
  modelId,
  onModelChange,
  tolerance,
  onToleranceChange,
  disabled,
  label,
  capabilities,
}: {
  id: string;
  models: AiModel[];
  modelId: number | null;
  onModelChange: (value: number) => void;
  tolerance: string;
  onToleranceChange: (value: string) => void;
  disabled?: boolean;
  label: string;
  capabilities?: OutlineCapabilities;
}) {
  const items = models.map((model) => ({
    value: String(model.id),
    label: extractionModelLabel(getModelDisplayLabel(model), model, capabilities),
  }));
  return (
    <div className="flex flex-wrap items-end gap-4">
      <div className="min-w-48 flex-1 space-y-2">
        <Label htmlFor={`${id}-model`}>{label}</Label>
        <Select
          items={items}
          value={modelId === null ? null : String(modelId)}
          onValueChange={(value) => {
            if (value) onModelChange(Number(value));
          }}
          disabled={disabled || !models.length}
        >
          <SelectTrigger id={`${id}-model`} className="w-full [&_[data-slot=select-value]]:truncate">
            <SelectValue
              placeholder={models.length ? "选择模型" : "暂无可用模型"}
            />
          </SelectTrigger>
          <SelectContent>
            <SelectGroup>
              {items.map((item) => (
                <SelectItem key={item.value} value={item.value}>
                  <span className="break-all">{item.label}</span>
                </SelectItem>
              ))}
            </SelectGroup>
          </SelectContent>
        </Select>
      </div>
      <div className="w-36 space-y-2">
        <Label htmlFor={`${id}-tolerance`}>字数浮动（%）</Label>
        <Input
          id={`${id}-tolerance`}
          type="number"
          min={0}
          max={99}
          step={1}
          value={tolerance}
          disabled={disabled}
          onChange={(event) => onToleranceChange(event.target.value)}
        />
      </div>
    </div>
  );
}

export function validTolerance(value: string) {
  return /^\d+$/.test(value) && Number(value) >= 0 && Number(value) <= 99;
}
