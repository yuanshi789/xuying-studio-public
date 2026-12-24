"use client";

import { ChevronRight, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { MODEL_TYPE_LABELS, PLATFORM_LABELS, supportsModelDiscovery, type AiModel, type ApiConfig, type ModelPreset } from "@/lib/api/ai-model";
import { getModelDisplayParts } from "@/lib/model-display";
import { cn } from "@/lib/utils";
import {
  buildGenerationCapabilityView, findCapabilityPreset, formatSemanticLabel,
  getApiConfigDefaultProtocol, mergeConfigObjects, MODEL_PROTOCOL_LABELS, parseConfigJson,
} from "../../../settings/ai-models/_components/model-config-support";
import { ModelActionsMenu } from "./model-actions-menu";

interface ServicePanelProps {
  config: ApiConfig;
  models: AiModel[];
  presets: ModelPreset[];
  collapsed: boolean;
  testing: Set<number>;
  onToggle: () => void;
  onSync: () => void;
  onWorkflow: () => void;
  onEdit: () => void;
  onDelete: () => void;
  onTestModel: (model: AiModel) => void;
  onDeleteModel: (id: number) => void;
  onEditModel: (model: AiModel | null) => void;
}

type ModelRowProps = Pick<ServicePanelProps, "config" | "presets" | "testing" | "onTestModel" | "onDeleteModel" | "onEditModel"> & {
  model: AiModel;
};

function ModelRow({ config, model, presets, testing, onTestModel, onDeleteModel, onEditModel }: ModelRowProps) {
  const display = getModelDisplayParts(model);
  const chat = model.modelType === 1;
  const usable = config.status === 1 && model.status === 1;
  const busy = testing.has(model.id);
  const preset = findCapabilityPreset(model, presets);
  const capability = buildGenerationCapabilityView(model, mergeConfigObjects(preset?.config || {}, parseConfigJson(model.config)));
  const protocol = model.modelProtocol || getApiConfigDefaultProtocol(config, model.modelType);
  const inputs = model.multimodalInputTypes.map((type) => {
    const transports = (model.multimodalInputTransports[type] ?? []).map((item) => item === "url" ? "URL" : "Base64");
    const name = { image: "图片", video: "视频", audio: "音频", file: "文件" }[type];
    return transports.length ? `${name}（${transports.join(" / ")}）` : name;
  });

  return (
    <li className="flex min-w-0 flex-wrap items-start justify-between gap-x-4 gap-y-1 py-2.5">
      <details className="min-w-0 flex-1 basis-36">
        <summary className="cursor-pointer rounded-sm py-2 text-sm wrap-anywhere focus-visible:outline-2 focus-visible:outline-ring">
          <span className="font-medium">{display.name}</span>
          {!chat && <span className="ml-2 text-xs text-muted-foreground">{MODEL_TYPE_LABELS[model.modelType]}</span>}
          {!usable && <span className="ml-2 text-xs text-muted-foreground">已停用</span>}
        </summary>
        <div className="space-y-1 pb-2 pl-4 text-xs leading-relaxed wrap-anywhere text-muted-foreground">
          {display.code && <p>模型标识：{display.code}</p>}
          <p>能力预设：{preset?.name || model.capabilityPresetCode || "自定义"}</p>
          <p>请求协议：{protocol ? formatSemanticLabel(protocol, MODEL_PROTOCOL_LABELS) : "未设置"}</p>
          {inputs.length > 0 && <p>可用输入：{inputs.join("、")}</p>}
          {model.supportReasoning && <p>支持推理</p>}
          {Boolean(model.contextWindow) && <p>上下文：{model.contextWindow?.toLocaleString()}</p>}
          {capability && <p>{capability.chips.map((chip) => chip.label).join(" · ")}　{capability.summary}</p>}
        </div>
      </details>
      <div className="ml-auto flex flex-wrap items-center gap-2">
        {chat && <Button variant="ghost" size="sm" disabled={!usable || busy} aria-busy={busy}
          onClick={() => onTestModel(model)} aria-label={`测试模型 ${display.name}`} title="测试对话连接">
          {busy && <Loader2 className="animate-spin motion-reduce:animate-none" />}{busy ? "测试中" : "测试"}
        </Button>}
        <ModelActionsMenu compact label={`模型 ${display.name} 的更多操作`} actions={[
          { label: "编辑模型", onClick: () => onEditModel(model) },
          { label: "删除模型", destructive: true, onClick: () => onDeleteModel(model.id) },
        ]} />
      </div>
    </li>
  );
}

export function ServicePanel({ config, models, presets, collapsed, testing, onToggle, onSync, onWorkflow,
  onEdit, onDelete, onTestModel, onDeleteModel, onEditModel }: ServicePanelProps) {
  const chat = models.filter((model) => model.modelType === 1);
  const other = models.filter((model) => model.modelType !== 1);
  const workflow = config.platform === "comfyui";
  const canPull = supportsModelDiscovery(config.platform);
  const rowProps = { config, presets, testing, onTestModel, onDeleteModel, onEditModel };

  return (
    <section id={`api-config-${config.id}`} aria-label={config.name} className="min-w-0 scroll-mt-4 py-1">
      <header className="flex flex-wrap items-center justify-between gap-2 py-2">
        <div className="flex min-w-0 flex-1 basis-48 items-center gap-1">
          {models.length > 0 ? (
            <Button variant="ghost" size="icon-sm" onClick={onToggle} aria-expanded={!collapsed}
              aria-controls={`service-models-${config.id}`} aria-label={`${collapsed ? "展开" : "折叠"}${config.name}`}>
              <ChevronRight className={cn("transition-transform motion-reduce:transition-none", !collapsed && "rotate-90")} />
            </Button>
          ) : <span aria-hidden="true" className="w-8 shrink-0" />}
          <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
            <h3 className="text-sm font-semibold wrap-anywhere">{config.name}</h3>
            {config.platform && <span className="text-xs wrap-anywhere text-muted-foreground">{PLATFORM_LABELS[config.platform] || config.platform}</span>}
            <span className="text-xs text-muted-foreground">{config.status === 1 ? `已添加 ${models.length} 个` : "已停用"}</span>
          </div>
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {canPull && <Button variant="outline" size="sm" onClick={onSync}>拉取模型</Button>}
          {!canPull && !workflow && <Button variant="outline" size="sm" onClick={() => onEditModel(null)}>手动添加</Button>}
          <ModelActionsMenu compact label={`服务 ${config.name} 的更多操作`} actions={[
            ...(canPull ? [{ label: "手动添加", onClick: () => onEditModel(null) }] : []),
            { label: "编辑服务", onClick: onEdit },
            ...(workflow ? [{ label: "工作流配置", onClick: onWorkflow }] : []),
            { label: "删除服务", destructive: true, onClick: onDelete },
          ]} />
        </div>
      </header>
      <div hidden={collapsed} id={`service-models-${config.id}`} className="min-w-0 sm:pl-9">
        {chat.length > 0 ? (
          <ul aria-label={`${config.name} 的对话模型`} className="divide-y divide-border/25 border-t border-border/25">
            {chat.map((model) => <ModelRow key={model.id} model={model} {...rowProps} />)}
          </ul>
        ) : null}
        {other.length > 0 && (
          <details className="border-t border-border/25">
            <summary className="w-fit cursor-pointer rounded-sm py-3 text-sm text-muted-foreground focus-visible:outline-2 focus-visible:outline-ring">
              其他模型（{other.length}）
            </summary>
            <ul className="divide-y divide-border/25">
              {other.map((model) => <ModelRow key={model.id} model={model} {...rowProps} />)}
            </ul>
          </details>
        )}
      </div>
    </section>
  );
}
