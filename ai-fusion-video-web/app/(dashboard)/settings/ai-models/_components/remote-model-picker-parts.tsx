"use client";

import { useId } from "react";
import { Menu } from "@base-ui/react/menu";
import { Check, Loader2, Plus, Settings2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { MODEL_TYPE_LABELS, MODEL_TYPE_OPTIONS } from "@/lib/api/ai-model";
import { cn } from "@/lib/utils";

export function RemoteModelOptions({ type, onTypeChange, showCodes, onShowCodesChange, disabled }: {
  type?: number;
  onTypeChange: (value: number) => void;
  showCodes?: boolean;
  onShowCodesChange: (value: boolean) => void;
  disabled: boolean;
}) {
  if (type == null && showCodes == null) return null;
  const itemClass = "flex min-h-10 cursor-pointer items-center justify-between gap-3 rounded-lg px-3 text-sm outline-none data-highlighted:bg-muted";
  return (
    <Menu.Root>
      <Menu.Trigger render={<Button variant="ghost" size="icon" aria-label="添加选项" title="添加选项" disabled={disabled} />}>
        <Settings2 aria-hidden="true" />
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Positioner align="end" sideOffset={4} className="z-[70]">
          <Menu.Popup className="max-h-[var(--available-height)] min-w-40 overflow-y-auto rounded-xl border border-border/40 bg-popover p-1 text-popover-foreground shadow-sm outline-none">
            {showCodes != null && (
              <Menu.CheckboxItem checked={showCodes} onCheckedChange={onShowCodesChange} closeOnClick className={itemClass}>
                显示模型标识
                <Menu.CheckboxItemIndicator><Check className="size-4" aria-hidden="true" /></Menu.CheckboxItemIndicator>
              </Menu.CheckboxItem>
            )}
            {type != null && (
              <>
                {showCodes != null && <Menu.Separator className="my-1 border-t border-border/50" />}
                <p className="px-3 py-2 text-xs text-muted-foreground">未标注模型的默认类型</p>
                <Menu.RadioGroup value={type} onValueChange={onTypeChange} aria-label="未标注模型的默认类型">
                  {MODEL_TYPE_OPTIONS.map(({ value, label }) => (
                    <Menu.RadioItem key={value} value={value} closeOnClick className={itemClass}>
                      {label}
                      <Menu.RadioItemIndicator><Check className="size-4" aria-hidden="true" /></Menu.RadioItemIndicator>
                    </Menu.RadioItem>
                  ))}
                </Menu.RadioGroup>
              </>
            )}
          </Menu.Popup>
        </Menu.Positioner>
      </Menu.Portal>
    </Menu.Root>
  );
}

export function RemoteModelRow({ name, code, showCode, duplicateName, type, existing, multiple, selected, adding, busy, onToggle, onAdd }: {
  name: string;
  code: string;
  showCode: boolean;
  duplicateName: boolean;
  type: number;
  existing: boolean;
  multiple: boolean;
  selected: boolean;
  adding: boolean;
  busy: boolean;
  onToggle: (checked: boolean) => void;
  onAdd: () => void;
}) {
  const checkboxId = useId();
  const label = duplicateName ? `${name}（${code}）` : name;
  const rowClass = "flex min-h-11 min-w-0 items-center gap-3 px-2 py-1.5";
  const title = name === code ? code : `${name} · ${code}`;
  const description = (
    <>
      <span className="min-w-0 flex-1 wrap-anywhere" title={title}>
        <span className="block text-sm leading-5 text-foreground">{name}</span>
        {showCode && name !== code && <span className="block text-xs leading-5 text-muted-foreground">{code}</span>}
      </span>
      {existing ? (
        <span className="shrink-0 text-xs text-muted-foreground">已添加</span>
      ) : type !== 1 && MODEL_TYPE_LABELS[type] ? (
        <span className="shrink-0 text-xs text-muted-foreground">{MODEL_TYPE_LABELS[type]}</span>
      ) : null}
    </>
  );
  return (
    <li>
      {multiple ? (
        <label htmlFor={checkboxId} className={cn(rowClass,
          existing || adding ? "cursor-default" : "cursor-pointer hover:bg-muted/60",
          existing && "[&_[data-slot=checkbox]]:opacity-40",
          selected && !existing && "bg-accent/40")}>
          <Checkbox id={checkboxId} aria-label={label} checked={selected || existing} disabled={existing || adding}
            onCheckedChange={onToggle} />
          {description}
        </label>
      ) : (
        <div className={rowClass}>
          {description}
          {!existing && (
            <Button variant="ghost" size="icon-sm" aria-label={`添加 ${label}`} title={`添加 ${title}`}
              disabled={adding} aria-busy={busy} onClick={onAdd}>
              {busy ? <Loader2 className="animate-spin motion-reduce:animate-none" /> : <Plus aria-hidden="true" />}
            </Button>
          )}
        </div>
      )}
    </li>
  );
}
