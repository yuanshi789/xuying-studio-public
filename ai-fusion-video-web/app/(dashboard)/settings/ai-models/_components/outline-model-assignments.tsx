"use client";

import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { AiModel, ApiConfig, ModelPreset } from "@/lib/api/ai-model";
import { outlineWorkflowApi, type OutlineCapabilities } from "@/lib/api/outline-workflow";
import { http } from "@/lib/api/client";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { getModelDisplayLabel, getModelDisplayParts } from "@/lib/model-display";
import {
  availableOutlineModels,
  extractionDescription,
  extractionModelLabel,
  OUTLINE_MODEL_CONFIG_KEYS,
  projectExtraction,
} from "@/app/(dashboard)/projects/[id]/outlines/_lib/outline-model-selection";

const assignments = [
  { mode: "extract", label: "原文大纲提取" },
  { mode: "replace", label: "大纲替换" },
] as const;

// 空字符串是后端的「成员手选」，在选择器里会被视为未选中。
const MANUAL_CHOICE = "manual";

type Defaults = Record<keyof typeof OUTLINE_MODEL_CONFIG_KEYS, string>;

// 只在管理员主动分配时启用。已有输入设置的模型由编辑器维护。
function canEnableFrames(model: AiModel, service: ApiConfig, presets: ModelPreset[]) {
  return model.status === 1 && model.modelType === 1 && !model.capabilityPresetCode && !model.supportVision &&
    model.multimodalInputTypes.length === 0 && Object.keys(model.multimodalInputTransports).length === 0 &&
    service.platform === "openai_compatible" && (model.modelProtocol || service.textProtocol) === "openai_compatible" &&
    presets.some((preset) => preset.frameInputOptIn && preset.code === model.code && preset.modelType === 1 &&
      preset.platform === service.platform && preset.multimodalInputTransports?.image?.includes("base64"));
}

export function OutlineModelAssignments({ models, configs, presets, loading, onReveal, onModelsChanged }: {
  models: AiModel[];
  configs: ApiConfig[];
  presets: ModelPreset[];
  onModelsChanged: () => Promise<void>;
  loading: boolean;
  onReveal: (configId: number) => void;
}) {
  const [capabilities, setCapabilities] = useState<OutlineCapabilities>();
  const [saved, setSaved] = useState<Defaults>();
  const [draft, setDraft] = useState<Defaults>();
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    const read = (mode: keyof Defaults) => http.get<never, string | null>(`/api/system/config/${OUTLINE_MODEL_CONFIG_KEYS[mode]}`);
    void Promise.all([read("extract"), read("replace")]).then(([extract, replace]) => {
      if (!active) return;
      const values = { extract: extract?.trim() ?? "", replace: replace?.trim() ?? "" };
      setSaved(values);
      setDraft(values);
    }).catch((cause) => { if (active) setError(getApiErrorMessage(cause)); });
    return () => { active = false; };
  }, [attempt]);

  useEffect(() => {
    if (loading) return;
    let active = true;
    void outlineWorkflowApi.capabilities().then((next) => {
      if (active) setCapabilities(next);
    }).catch((cause) => { if (active) setError(getApiErrorMessage(cause)); });
    return () => { active = false; };
  }, [attempt, loading, models, configs]);

  const services = new Map(configs.filter((config) => config.status === 1).map((config) => [config.id, config]));
  const enabled = models.filter((model) => model.apiConfigId != null && services.has(model.apiConfigId));
  const frameOptions = capabilities?.projectVideo && capabilities.maxFrameVideoBytes
    ? enabled.filter((model) => canEnableFrames(model, services.get(model.apiConfigId!)!, presets)) : [];
  const choices = assignments.map(({ mode, label }) => {
    const available = availableOutlineModels(enabled, mode, capabilities);
    const value = draft?.[mode];
    // 与已保存的数字编号区分，不能因加载旧配置而授权启用图片输入。
    const optIn = mode === "extract" ? frameOptions.find((model) => `frames:${model.id}` === value) : undefined;
    const selected = optIn ?? available.find((model) => String(model.id) === value);
    const invalid = Boolean(value && !selected);
    const items = available.map((model) => {
      const serviceName = services.get(model.apiConfigId!)!.name;
      const detail = `${getModelDisplayLabel(model)} · ${serviceName}`;
      return {
        value: String(model.id),
        label: `${getModelDisplayParts(model).name} · ${serviceName}`,
        detail: mode === "extract" ? extractionModelLabel(detail, model, capabilities) : detail,
      };
    });
    if (mode === "extract") {
      for (const model of frameOptions) {
        const name = `${getModelDisplayParts(model).name} · ${services.get(model.apiConfigId!)!.name}`;
        items.push({ value: `frames:${model.id}`, label: name, detail: `启用抽帧 · ${name}` });
      }
    }
    items.unshift({ value: MANUAL_CHOICE, label: "由成员手动选择", detail: "由成员手动选择" });
    return { mode, label, selected, optIn, invalid, items, changed: value !== saved?.[mode] };
  });
  const changed = choices.filter((choice) => choice.changed);
  const canSave = !!capabilities && changed.length > 0 && changed.every((choice) => !choice.invalid);

  async function save() {
    if (!draft || saving || !canSave) return;
    setSaving(true);
    setError("");
    try {
      const enable = changed.find((choice) => choice.optIn)?.optIn;
      const next = enable ? { ...draft, extract: String(enable.id) } : draft;
      const updates = Object.fromEntries(changed.map(({ mode }) => [OUTLINE_MODEL_CONFIG_KEYS[mode], next[mode]]));
      await http.put(enable ? "/api/system/config?enableFrameInput=true" : "/api/system/config", updates);
      setSaved(next);
      setDraft(next);
      if (enable) await onModelsChanged();
      toast.success("已保存大纲默认模型");
    } catch (cause) {
      setError(getApiErrorMessage(cause));
    } finally {
      setSaving(false);
    }
  }

  if (loading) return null;
  if (!error && draft && capabilities && choices.every(({ invalid, items, changed }) => !invalid && !changed && items.length === 1)) {
    return null;
  }

  return (
    <section aria-labelledby="model-defaults-heading" className="border-b border-border/40 py-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h2 id="model-defaults-heading" className="text-base font-semibold">默认模型</h2>
          <p className="text-xs leading-5 text-muted-foreground">仅对新任务生效</p>
        </div>
        <Button disabled={saving || !canSave} onClick={save}>
          {saving && <Loader2 className="animate-spin motion-reduce:animate-none" />}保存分配
        </Button>
      </div>
      {error && (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <p role="alert" className="text-sm text-destructive">{error}</p>
          {(!draft || !capabilities) && <Button variant="outline" onClick={() => { setError(""); setAttempt((value) => value + 1); }}>重新读取</Button>}
        </div>
      )}
      {(!draft || !capabilities) && !error && (
        <p role="status" className="mt-3 text-sm text-muted-foreground">正在读取模型配置…</p>
      )}
      {draft && capabilities && (
        <div className="mt-4 grid gap-5 md:grid-cols-2 md:gap-8">
          {choices.map(({ mode, label, selected, optIn, invalid, items }) => {
            const service = selected?.apiConfigId ? services.get(selected.apiConfigId) : undefined;
            const extraction = mode === "extract" && projectExtraction(selected, capabilities);
            const unavailable = items.length === 1 && !invalid;
            const hint = invalid ? "原模型已不可用，请重新选择。"
              : optIn ? "保存分配时将启用此模型的图片输入。"
              : extraction ? extractionDescription(extraction)
              : unavailable && mode === "extract"
                ? capabilities.projectVideo ? "请启用支持图片或视频 Base64 输入的对话模型。" : "请启用支持图片 Base64 输入的对话模型。"
                : unavailable ? "请添加并启用对话模型。" : null;
            return (
              <div key={mode} className="min-w-0 space-y-2">
                <div className="flex min-w-0 items-baseline justify-between gap-2">
                  <Label htmlFor={`default-${mode}`}>{label}</Label>
                  {service && (
                    <a href={`#api-config-${service.id}`} onClick={() => onReveal(service.id)}
                      aria-label={`查看${label}的服务：${service.name}`}
                      className="shrink-0 text-xs text-muted-foreground underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-ring">
                      查看服务
                    </a>
                  )}
                </div>
                <Select items={items} value={invalid ? null : draft[mode] || MANUAL_CHOICE} disabled={saving || unavailable}
                  onValueChange={(value) => {
                    if (value != null) setDraft({ ...draft, [mode]: value === MANUAL_CHOICE ? "" : value });
                  }}>
                  <SelectTrigger id={`default-${mode}`} aria-describedby={hint ? `${mode}-help` : undefined}
                    aria-invalid={invalid} className="w-full" title={items.find((item) => item.value === draft[mode])?.detail}>
                    <SelectValue className="studio-select-text" placeholder="原模型不可用，请重新选择" />
                  </SelectTrigger>
                  <SelectContent><SelectGroup>
                    {items.map((item) => (
                      <SelectItem key={item.value} value={item.value}><span className="whitespace-normal wrap-anywhere">{item.detail}</span></SelectItem>
                    ))}
                  </SelectGroup></SelectContent>
                </Select>
                {hint && (
                  <p id={`${mode}-help`} role="status" className={invalid ? "text-xs leading-5 text-destructive" : "text-xs leading-5 text-muted-foreground"}>
                    {hint}
                  </p>
                )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
