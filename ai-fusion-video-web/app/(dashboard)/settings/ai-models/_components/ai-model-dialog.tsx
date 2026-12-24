"use client";

import { useEffect, useState } from "react";
import { ChevronRight, Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { toastApiError } from "@/lib/api/toast-api-error";
import {
  aiModelApi,
  PLATFORM_LABELS,
  MODEL_TYPE_OPTIONS,
  MODEL_TYPE_LABELS,
  type AiModel,
  type ApiConfig,
  type AiModelCreateReq,
  type AiModelUpdateReq,
  type ModelPreset,
  type MultimodalInputTransports,
  type MultimodalInputType,
} from "@/lib/api/ai-model";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
  DialogClose,
} from "@/components/ui/dialog";
import {
  Select,
  SelectTrigger,
  SelectValue,
  SelectContent,
  SelectGroup,
  SelectItem,
} from "@/components/ui/select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { CapabilityPresetSelect } from "./capability-preset-select";
import { ModelConfigForm } from "./model-config-form";
import { MultimodalCapabilityEditor } from "./multimodal-capability-editor";
import { ReasoningEffortLevelsEditor } from "./reasoning-effort-levels-editor";
import { ComfyUiModelWorkflowField } from "./comfyui-model-workflow-field";
import {
  parseConfigJson,
  mergeConfigObjects,
  stringifyConfigObject,
  formatSemanticLabel,
  OPENAI_RESPONSE_MODE_CONFIG_KEYS,
  MODEL_PROTOCOL_LABELS,
  INHERIT_PROVIDER_PROTOCOL_VALUE,
  getProtocolOptionsForModelType,
  getApiConfigDefaultProtocol,
  supportsReasoningConfig,
  supportsOpenAiResponsesMode,
  stripReasoningConfig,
  sanitizeModelConfigJson,
  getPositiveNumberValue,
  getFirstConfigString,
  isCapabilityPresetCompatible,
  ToggleSettingCard,
} from "./model-config-support";

export interface AiModelDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  editingModel: AiModel | null;
  apiConfigs: ApiConfig[];
  defaultApiConfigId?: number;
  onSaved: () => void;
}

type AiModelFormState = AiModelCreateReq & { id?: number; status?: number };

export function AiModelDialog({ open, onOpenChange, editingModel, apiConfigs, defaultApiConfigId, onSaved }: AiModelDialogProps) {
  const [saving, setSaving] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [form, setForm] = useState<AiModelFormState>({
    name: "",
    code: "",
    capabilityPresetCode: "",
    modelProtocol: "",
    modelType: 1,
    maxConcurrency: 5,
    supportVision: false,
    multimodalInputTypes: [],
    multimodalInputTransports: {},
    supportReasoning: false,
    reasoningEffortLevels: [],
    contextWindow: 0,
  });
  const [presets, setPresets] = useState<ModelPreset[]>([]);

  useEffect(() => {
    if (open) {
      aiModelApi.presets().then(setPresets).catch((error) => {
        console.error("加载模型预设失败:", error);
        toastApiError(error, "加载模型预设失败");
      });
      if (editingModel) {
        setForm({
          id: editingModel.id,
          name: editingModel.name,
          code: editingModel.code,
          capabilityPresetCode: editingModel.capabilityPresetCode || "",
          modelProtocol: editingModel.modelProtocol || "",
          modelType: editingModel.modelType,
          description: editingModel.description || "",
          config: editingModel.config || "",
          maxConcurrency: editingModel.maxConcurrency ?? 5,
          defaultModel: editingModel.defaultModel,
          supportVision: editingModel.supportVision,
          multimodalInputTypes: editingModel.multimodalInputTypes,
          multimodalInputTransports: editingModel.multimodalInputTransports,
          supportReasoning: editingModel.supportReasoning,
          reasoningEffortLevels: editingModel.reasoningEffortLevels ?? [],
          contextWindow: editingModel.contextWindow ?? 0,
          apiConfigId: editingModel.apiConfigId ?? undefined,
          comfyuiWorkflowId: editingModel.comfyuiWorkflowId ?? undefined,
          status: editingModel.status,
        });
      } else {
        setForm({
          name: "",
          code: "",
          capabilityPresetCode: "",
          modelProtocol: "",
          modelType: 1,
          maxConcurrency: 5,
          defaultModel: false,
          supportVision: false,
          multimodalInputTypes: [],
          multimodalInputTransports: {},
          supportReasoning: false,
          reasoningEffortLevels: [],
          contextWindow: 0,
          apiConfigId: defaultApiConfigId,
          comfyuiWorkflowId: undefined,
        });
      }
      setShowAdvanced(false);
    }
  }, [open, editingModel, defaultApiConfigId]);

  const updateField = <K extends keyof typeof form>(key: K, value: (typeof form)[K]) => {
    setForm(prev => ({ ...prev, [key]: value }));
  };

  const updateMetaNumberField = (key: "maxConcurrency" | "contextWindow", rawValue: string) => {
    if (!rawValue.trim()) {
      updateField(key, 0);
      return;
    }
    const parsed = Number.parseInt(rawValue, 10);
    updateField(key, Number.isNaN(parsed) ? 0 : parsed);
  };

  const selectedApiConfig = apiConfigs.find(c => c.id === form.apiConfigId);
  const selectedPlatform = selectedApiConfig?.platform;
  const requiresComfyUiWorkflow = selectedPlatform === "comfyui" && (form.modelType === 2 || form.modelType === 3);

  const selectedCapabilityPreset = form.capabilityPresetCode
    ? presets.find(p => p.code === form.capabilityPresetCode) || null
    : null;
  const visiblePresets = presets.filter(preset => preset.modelType === form.modelType);
  const selectedPresetConfig = selectedCapabilityPreset?.config as Record<string, unknown> | undefined;
  const effectiveModelConfig = mergeConfigObjects(selectedPresetConfig || {}, parseConfigJson(form.config));
  const showOpenAiResponsesMode = form.modelType === 1 && supportsOpenAiResponsesMode(selectedPlatform);
  const apiModeValue = getFirstConfigString(effectiveModelConfig, OPENAI_RESPONSE_MODE_CONFIG_KEYS) ?? "__unset__";
  const hasRequestProtocol = form.modelType >= 1 && form.modelType <= 3;
  const apiConfigDefaultProtocol = getApiConfigDefaultProtocol(selectedApiConfig, form.modelType);
  const protocolOptions = getProtocolOptionsForModelType(form.modelType);
  const modelProtocolOverride = form.modelProtocol?.trim() || "";
  const effectiveModelProtocol = modelProtocolOverride || apiConfigDefaultProtocol;
  const modelProtocolSelectOptions = [
    {
      value: INHERIT_PROVIDER_PROTOCOL_VALUE,
      label: apiConfigDefaultProtocol
        ? `默认 · ${formatSemanticLabel(apiConfigDefaultProtocol, MODEL_PROTOCOL_LABELS)}`
        : "沿用服务设置（当前未配置）",
    },
    ...protocolOptions,
  ];
  const protocolConfigured = !hasRequestProtocol || Boolean(effectiveModelProtocol);
  const comfyUiWorkflowConfigured = !requiresComfyUiWorkflow || Boolean(form.comfyuiWorkflowId);
  const compatibleCapabilityPresets = presets.filter(preset => isCapabilityPresetCompatible({
    preset,
    modelType: form.modelType,
    platform: selectedPlatform,
    effectiveProtocol: effectiveModelProtocol,
  }));
  const hasCustomCapabilityConfig = Boolean(form.config?.trim() && form.config.trim() !== "{}");

  const materializeEffectiveConfig = (source: AiModelFormState): string => {
    const preset = source.capabilityPresetCode
      ? presets.find(item => item.code === source.capabilityPresetCode)
      : null;
    return stringifyConfigObject(mergeConfigObjects(preset?.config || {}, parseConfigJson(source.config)));
  };

  const detachIncompatibleCapabilityPreset = (
    previous: AiModelFormState,
    next: AiModelFormState,
    nextApiConfig: ApiConfig | undefined
  ): AiModelFormState => {
    if (!previous.capabilityPresetCode) return next;
    const preset = presets.find(item => item.code === previous.capabilityPresetCode);
    if (!preset) return next;
    const nextProtocol = next.modelProtocol?.trim()
      || getApiConfigDefaultProtocol(nextApiConfig, next.modelType);
    if (isCapabilityPresetCompatible({
      preset,
      modelType: next.modelType,
      platform: nextApiConfig?.platform,
      effectiveProtocol: nextProtocol,
    })) {
      return next;
    }
    return {
      ...next,
      capabilityPresetCode: "",
      config: materializeEffectiveConfig(previous),
    };
  };

  const selectCustomCapabilities = () => {
    setForm(previous => previous.capabilityPresetCode
      ? {
          ...previous,
          capabilityPresetCode: "",
          config: materializeEffectiveConfig(previous),
        }
      : previous);
  };

  const applyCapabilityPreset = (preset: ModelPreset) => {
    setForm(previous => ({
      ...previous,
      capabilityPresetCode: preset.code,
      config: "",
      supportReasoning: preset.supportReasoning ?? previous.supportReasoning,
      reasoningEffortLevels: preset.reasoningEffortLevels ?? previous.reasoningEffortLevels,
      contextWindow: preset.contextWindow ?? previous.contextWindow,
      multimodalInputTypes: preset.multimodalInputTypes ?? previous.multimodalInputTypes,
      multimodalInputTransports: preset.multimodalInputTransports ?? previous.multimodalInputTransports,
      supportVision: (preset.multimodalInputTypes ?? previous.multimodalInputTypes)?.includes("image") ?? false,
    }));
  };

  const updateCustomCapabilityConfig = (config: string) => {
    setForm(previous => ({
      ...previous,
      capabilityPresetCode: "",
      config,
    }));
  };

  const updateOpenAiResponsesMode = (rawValue: string) => {
    const next = { ...effectiveModelConfig };
    OPENAI_RESPONSE_MODE_CONFIG_KEYS.forEach((key) => {
      delete next[key];
    });
    if (rawValue !== "__unset__") {
      next[OPENAI_RESPONSE_MODE_CONFIG_KEYS[0]] = rawValue;
    }

    const cleaned = Object.fromEntries(
      Object.entries(next).filter(([, value]) => value !== "" && value !== undefined && value !== null)
    );
    updateCustomCapabilityConfig(stringifyConfigObject(cleaned));
  };

  const handleSave = async () => {
    if (!form.name.trim() || !form.code.trim() || !form.apiConfigId || !protocolConfigured || !comfyUiWorkflowConfigured) return;
    setSaving(true);
    try {
      const normalizedConfig = sanitizeModelConfigJson({
        configJson: form.config,
        modelType: form.modelType,
        platform: selectedPlatform,
        supportReasoning: !!form.supportReasoning,
      });
      const normalizedCapabilityPresetCode = form.capabilityPresetCode?.trim() || "";
      const normalizedModelProtocol = hasRequestProtocol
        ? form.modelProtocol?.trim() || ""
        : undefined;

      if (editingModel) {
        const updateReq: AiModelUpdateReq = {
          id: editingModel.id,
          name: form.name,
          code: form.code,
          capabilityPresetCode: normalizedCapabilityPresetCode,
          modelProtocol: normalizedModelProtocol,
          modelType: form.modelType,
          description: form.description,
          config: normalizedConfig,
          maxConcurrency: form.maxConcurrency,
          defaultModel: form.defaultModel,
          supportVision: form.supportVision,
          multimodalInputTypes: form.multimodalInputTypes,
          multimodalInputTransports: form.multimodalInputTransports,
          supportReasoning: form.supportReasoning,
          reasoningEffortLevels: form.reasoningEffortLevels,
          contextWindow: form.contextWindow,
          apiConfigId: form.apiConfigId,
          comfyuiWorkflowId: requiresComfyUiWorkflow
            ? form.comfyuiWorkflowId
            : editingModel.comfyuiWorkflowId
              ? 0
              : undefined,
          status: form.status,
        };
        await aiModelApi.update(updateReq);
      } else {
        await aiModelApi.create({
          ...form,
          capabilityPresetCode: normalizedCapabilityPresetCode || undefined,
          modelProtocol: normalizedModelProtocol,
          config: normalizedConfig,
        });
      }
      onSaved();
      onOpenChange(false);
    } catch (err) {
      console.error("保存 AI 模型失败:", err);
      toastApiError(err, "保存 AI 模型失败");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl max-h-[calc(100dvh-2rem)] flex flex-col overflow-hidden">
        <DialogHeader className="shrink-0">
          <DialogTitle>{editingModel ? "编辑模型" : "添加模型"}</DialogTitle>
          <DialogDescription className="sr-only">填写模型名称、标识并选择接入服务。</DialogDescription>
        </DialogHeader>

        <div className="min-h-0 min-w-0 space-y-4 overflow-y-auto px-1 py-1">
          {!editingModel && visiblePresets.length > 0 && (
            <div className="space-y-1.5">
              <Label htmlFor="model-fill-preset" className="text-xs text-muted-foreground">快速填写（选填）</Label>
              <Select items={visiblePresets.map(({ code, name }) => ({ value: code, label: name }))}
                value={null}
                onValueChange={(code) => {
                  const preset = visiblePresets.find((item) => item.code === code);
                  if (!preset) return;
                  setForm(prev => ({
                    ...prev,
                    name: preset.name,
                    code: preset.modelCode || preset.code,
                    capabilityPresetCode: preset.code,
                    modelProtocol: preset.modelProtocol || "",
                    modelType: preset.modelType,
                    description: preset.description,
                    config: "",
                    supportReasoning: preset.supportReasoning ?? false,
                    reasoningEffortLevels: preset.reasoningEffortLevels ?? [],
                    contextWindow: preset.contextWindow ?? 0,
                    multimodalInputTypes: preset.multimodalInputTypes ?? [],
                    multimodalInputTransports: preset.multimodalInputTransports ?? {},
                    supportVision: preset.multimodalInputTypes?.includes("image") ?? false,
                  }));
                }}>
                <SelectTrigger id="model-fill-preset" className="w-full">
                  <SelectValue className="studio-select-text" placeholder="从预设填写模型信息" />
                </SelectTrigger>
                <SelectContent><SelectGroup>
                  {visiblePresets.map(({ code, name }) => (
                    <SelectItem key={code} value={code}>{name}</SelectItem>
                  ))}
                </SelectGroup></SelectContent>
              </Select>
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="min-w-0 space-y-1.5">
              <Label htmlFor="model-name" className="text-xs text-muted-foreground">模型名称 <span className="text-destructive">*</span></Label>
              <Input id="model-name"
                placeholder="例如：claude-sonnet-4.5"
                value={form.name}
                onChange={e => updateField("name", e.target.value)}
                className="text-sm"
              />
            </div>

            <div className="min-w-0 space-y-1.5">
              <Label htmlFor="model-code" className="text-xs text-muted-foreground">模型标识 <span className="text-destructive">*</span></Label>
              <Input id="model-code"
                placeholder="例如：claude-sonnet-4.5"
                value={form.code}
                onChange={e => updateField("code", e.target.value)}
                className="text-sm font-mono"
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="min-w-0 space-y-1.5">
              <Label htmlFor="model-type" className="text-xs text-muted-foreground">模型类型</Label>
              <Select
                value={form.modelType}
                onValueChange={v => {
                  const nextType = v as number;
                  setForm(prev => {
                    let next: AiModelFormState = { ...prev, modelType: nextType };
                    if (nextType !== 1) {
                      next.supportVision = false;
                      next.multimodalInputTypes = [];
                      next.multimodalInputTransports = {};
                      next.supportReasoning = false;
                      next.reasoningEffortLevels = [];
                      next.contextWindow = 0;
                    }
                    if (nextType !== prev.modelType) {
                      next.modelProtocol = "";
                      next.comfyuiWorkflowId = undefined;
                    }
                    next = detachIncompatibleCapabilityPreset(prev, next, selectedApiConfig);
                    next.config = sanitizeModelConfigJson({
                      configJson: next.config,
                      modelType: nextType,
                      platform: selectedPlatform,
                      supportReasoning: nextType === 1 ? !!prev.supportReasoning : false,
                    });
                    return next;
                  });
                }}
                items={MODEL_TYPE_OPTIONS.map(o => ({ value: o.value, label: o.label }))}
              >
                <SelectTrigger id="model-type" className="w-full text-sm">
                  <SelectValue className="studio-select-text" placeholder="选择类型" />
                </SelectTrigger>
                <SelectContent className="text-sm">
                  <SelectGroup>
                    {MODEL_TYPE_OPTIONS.map(opt => (
                      <SelectItem key={opt.value} value={opt.value} className="text-sm">
                        {opt.label}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </div>

            <div className="min-w-0 space-y-1.5">
              <Label htmlFor="model-service" className="text-xs text-muted-foreground">所属服务 <span className="text-destructive">*</span></Label>
              <Select
                value={form.apiConfigId}
                onValueChange={v => {
                  const nextApiConfigId = v as number;
                  const nextApiConfig = apiConfigs.find(c => c.id === nextApiConfigId);
                  const nextPlatform = nextApiConfig?.platform;
                  setForm(prev => {
                    const nextModelType = nextPlatform === "comfyui" && prev.modelType !== 2 && prev.modelType !== 3
                      ? 2
                      : prev.modelType;
                    let next: AiModelFormState = {
                      ...prev,
                      apiConfigId: nextApiConfigId,
                      modelType: nextModelType,
                      modelProtocol: nextPlatform === "comfyui" ? "" : prev.modelProtocol,
                      comfyuiWorkflowId: undefined,
                      maxConcurrency: nextPlatform === "comfyui" ? 1 : prev.maxConcurrency,
                    };
                    if (!supportsReasoningConfig(nextPlatform)) {
                      next.supportReasoning = false;
                      next.reasoningEffortLevels = [];
                    }
                    next = detachIncompatibleCapabilityPreset(prev, next, nextApiConfig);
                    next.config = sanitizeModelConfigJson({
                      configJson: next.config,
                      modelType: prev.modelType,
                      platform: nextPlatform,
                      supportReasoning: prev.modelType === 1 && supportsReasoningConfig(nextPlatform)
                        ? !!prev.supportReasoning
                        : false,
                    });
                    return next;
                  });
                }}
                items={apiConfigs.map(c => ({ value: c.id, label: `${c.name}${c.platform ? ` (${PLATFORM_LABELS[c.platform] || c.platform})` : ""}` }))}
              >
                <SelectTrigger id="model-service" className="w-full text-sm">
                  <SelectValue className="studio-select-text" placeholder="选择服务" />
                </SelectTrigger>
                <SelectContent className="text-sm">
                  <SelectGroup>
                    {apiConfigs.map(c => (
                      <SelectItem key={c.id} value={c.id} className="text-sm">
                        {c.name}
                        {c.platform && <span className="text-muted-foreground ml-1">({PLATFORM_LABELS[c.platform] || c.platform})</span>}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </div>
          </div>

          {requiresComfyUiWorkflow && (
            <ComfyUiModelWorkflowField
              apiConfigId={form.apiConfigId!}
              modelType={form.modelType as 2 | 3}
              value={form.comfyuiWorkflowId}
              configJson={form.config}
              onChange={(workflowId, config) => setForm(previous => ({
                ...previous,
                comfyuiWorkflowId: workflowId,
                capabilityPresetCode: "",
                config,
              }))}
            />
          )}

          <div className="grid gap-3 sm:grid-cols-2">
            {hasRequestProtocol && (
              <div className="min-w-0 space-y-1.5">
                <Label htmlFor="model-protocol" className="text-xs text-muted-foreground">请求协议</Label>
                <Select
                  value={form.modelProtocol || INHERIT_PROVIDER_PROTOCOL_VALUE}
                  onValueChange={value => {
                    const modelProtocol = value === INHERIT_PROVIDER_PROTOCOL_VALUE ? "" : String(value);
                    setForm(previous => detachIncompatibleCapabilityPreset(
                      previous,
                      { ...previous, modelProtocol },
                      selectedApiConfig
                    ));
                  }}
                  items={modelProtocolSelectOptions.map(option => ({ value: option.value, label: option.label }))}
                >
                  <SelectTrigger id="model-protocol" className="w-full text-sm" aria-invalid={!protocolConfigured}>
                    <SelectValue className="studio-select-text" placeholder={modelProtocolSelectOptions[0]?.label || "沿用服务设置"} />
                  </SelectTrigger>
                  <SelectContent className="text-sm">
                    <SelectGroup>
                      {modelProtocolSelectOptions.map(option => (
                        <SelectItem key={option.value} value={option.value} className="text-sm">
                          {option.label}
                        </SelectItem>
                      ))}
                    </SelectGroup>
                  </SelectContent>
                </Select>
                {!protocolConfigured && (
                  <p role="alert" className="text-xs leading-5 text-destructive">
                    请为{MODEL_TYPE_LABELS[form.modelType]}选择请求协议。
                  </p>
                )}
              </div>
            )}
            <CapabilityPresetSelect
              selectedCode={form.capabilityPresetCode}
              presets={compatibleCapabilityPresets}
              hasCustomConfig={hasCustomCapabilityConfig}
              onSelectCustom={selectCustomCapabilities}
              onApplyPreset={applyCapabilityPreset}
            />
          </div>

          {form.modelType === 1 && (
            <MultimodalCapabilityEditor
              inputTypes={form.multimodalInputTypes ?? []}
              transports={form.multimodalInputTransports ?? {}}
              onChange={(inputTypes: MultimodalInputType[], transports: MultimodalInputTransports) => {
                setForm(previous => ({
                  ...previous,
                  supportVision: inputTypes.includes("image"),
                  multimodalInputTypes: inputTypes,
                  multimodalInputTransports: transports,
                }));
              }}
            />
          )}

          <button type="button" aria-expanded={showAdvanced} onClick={() => setShowAdvanced(value => !value)}
            className="flex min-h-9 w-full items-center justify-between border-t border-border/40 pt-3 text-left text-sm font-medium focus-visible:outline-2 focus-visible:outline-ring">
            高级设置
            <ChevronRight className={cn("size-4 text-muted-foreground transition-transform motion-reduce:transition-none", showAdvanced && "rotate-90")} />
          </button>
          {showAdvanced && (
            <label className="flex flex-wrap items-center gap-2 text-sm">
              <Checkbox checked={!!form.defaultModel} onCheckedChange={(checked) => updateField("defaultModel", checked === true)} />
              设为通用默认模型
              <span className="text-xs text-muted-foreground">大纲提取与替换单独分配</span>
            </label>
          )}

          {showAdvanced && showOpenAiResponsesMode && (
            <div className="rounded-lg border border-border/40 bg-muted/20 p-3 space-y-3">
              <div>
                <Label className="text-[11px] text-muted-foreground">OpenAI 兼容对话接口</Label>
              </div>

              <Select
                value={apiModeValue}
                onValueChange={v => updateOpenAiResponsesMode(String(v))}
                items={[
                  { value: "__unset__", label: "自动" },
                  { value: "chat_completions", label: "Chat Completions" },
                  { value: "responses", label: "Responses API" },
                ]}
              >
                <SelectTrigger className="w-full text-sm">
                  <SelectValue className="studio-select-text" placeholder="选择对话接口模式" />
                </SelectTrigger>
                <SelectContent className="text-sm">
                  <SelectGroup>
                    <SelectItem value="__unset__" className="text-sm">自动</SelectItem>
                    <SelectItem value="chat_completions" className="text-sm">Chat Completions</SelectItem>
                    <SelectItem value="responses" className="text-sm">Responses API</SelectItem>
                  </SelectGroup>
                </SelectContent>
              </Select>
            </div>
          )}

          {showAdvanced && <div className="rounded-lg border border-border/40 bg-muted/20 p-3 space-y-3">
            <div className="flex items-center justify-between gap-3">
              <Label className="text-xs text-muted-foreground">高级能力</Label>
              {selectedPlatform && (
                <span className="px-2 py-1 rounded-md bg-background/80 text-xs text-muted-foreground">
                  {PLATFORM_LABELS[selectedPlatform] || selectedPlatform}
                </span>
              )}
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label className="text-xs text-muted-foreground">最大并发数</Label>
                <Input
                  type="number"
                  min={0}
                  step={1}
                  placeholder="默认 5"
                  value={getPositiveNumberValue(form.maxConcurrency)}
                  onChange={e => updateMetaNumberField("maxConcurrency", e.target.value)}
                  className="text-sm font-mono"
                />
              </div>

              {form.modelType === 1 && (
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">上下文窗口</Label>
                  <Input
                    type="number"
                    min={0}
                    step={1}
                    placeholder="例如：128000"
                    value={getPositiveNumberValue(form.contextWindow)}
                    onChange={e => updateMetaNumberField("contextWindow", e.target.value)}
                    className="text-sm font-mono"
                  />
                </div>
              )}
            </div>

            {form.modelType === 1 && (
              <div className="space-y-2.5">
                <ToggleSettingCard
                  checked={!!form.supportReasoning}
                  title="支持思考"
                  description="控制推理能力。"
                  onToggle={() => {
                    setForm(prev => {
                      const nextSupportReasoning = !prev.supportReasoning;
                      return {
                        ...prev,
                        supportReasoning: nextSupportReasoning,
                        reasoningEffortLevels: nextSupportReasoning
                          ? prev.reasoningEffortLevels?.length
                            ? prev.reasoningEffortLevels
                            : selectedCapabilityPreset?.reasoningEffortLevels ?? []
                          : [],
                        config: nextSupportReasoning ? prev.config : stripReasoningConfig(prev.config),
                      };
                    });
                  }}
                />

                {form.supportReasoning ? (
                  <ReasoningEffortLevelsEditor
                    levels={form.reasoningEffortLevels ?? []}
                    onChange={(levels) => updateField("reasoningEffortLevels", levels)}
                  />
                ) : null}
              </div>
            )}
          </div>}

          {/* 模型配置 */}
          {showAdvanced && <ModelConfigForm
            modelType={form.modelType}
            platform={selectedPlatform}
            supportReasoning={!!form.supportReasoning}
            configJson={stringifyConfigObject(effectiveModelConfig)}
            onChange={updateCustomCapabilityConfig}
          />}
        </div>

        <DialogFooter className="shrink-0 flex-row flex-wrap justify-end">
          <DialogClose render={<Button variant="outline" />}>
            取消
          </DialogClose>
          <Button onClick={handleSave} disabled={saving || !form.name.trim() || !form.code.trim() || !form.apiConfigId || !protocolConfigured || !comfyUiWorkflowConfigured}>
            {saving && <Loader2 className="animate-spin motion-reduce:animate-none" />}
            {editingModel ? "保存" : "添加"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
