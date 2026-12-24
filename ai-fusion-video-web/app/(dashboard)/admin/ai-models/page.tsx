"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Download, Plus } from "lucide-react";
import { toastApiError } from "@/lib/api/toast-api-error";
import { useConfirm } from "@/components/ui/confirm-dialog";
import { getModelDisplayParts } from "@/lib/model-display";
import {
  aiModelApi,
  apiConfigApi,
  type AiModel,
  type ApiConfig,
  type ModelPreset,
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
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { AiModelDialog } from "../../settings/ai-models/_components/ai-model-dialog";
import { ApiConfigDialog } from "../../settings/ai-models/_components/api-config-dialog";
import { FetchRemoteModelsDialog } from "../../settings/ai-models/_components/fetch-remote-models-dialog";
import { ComfyUiWorkflowManagerDialog } from "../../settings/ai-models/_components/comfyui-workflow-manager-dialog";
import { OutlineModelAssignments } from "../../settings/ai-models/_components/outline-model-assignments";
import { ModelActionsMenu } from "./_components/model-actions-menu";
import { ServicePanel } from "./_components/service-panel";

export default function AiModelsPage() {
  const { confirm } = useConfirm();

  // AI 模型列表
  const [models, setModels] = useState<AiModel[]>([]);
  const [modelsLoading, setModelsLoading] = useState(true);
  const [modelsError, setModelsError] = useState(false);
  const [modelPresets, setModelPresets] = useState<ModelPreset[]>([]);

  // API 配置列表
  const [configs, setConfigs] = useState<ApiConfig[]>([]);
  const [configsLoading, setConfigsLoading] = useState(true);
  const [configsError, setConfigsError] = useState(false);

  // Dialog 状态
  const [configDialogOpen, setConfigDialogOpen] = useState(false);
  const [editingConfig, setEditingConfig] = useState<ApiConfig | null>(null);
  const [modelDialogOpen, setModelDialogOpen] = useState(false);
  const [editingModel, setEditingModel] = useState<AiModel | null>(null);
  const [modelDialogApiConfigId, setModelDialogApiConfigId] = useState<number | undefined>(undefined);
  const [fetchModelsConfig, setFetchModelsConfig] = useState<Pick<ApiConfig, "id" | "name"> | null>(null);
  const [testingModelIds, setTestingModelIds] = useState<Set<number>>(new Set());
  const [collapsedConfigIds, setCollapsedConfigIds] = useState<Set<number>>(new Set());
  const importInputRef = useRef<HTMLInputElement>(null);
  const [exportDialogOpen, setExportDialogOpen] = useState(false);
  const [exportIncludeSecrets, setExportIncludeSecrets] = useState(false);
  const [workflowManagerConfig, setWorkflowManagerConfig] = useState<ApiConfig | null>(null);

  const modelLoadVersion = useRef(0);
  const loadModels = useCallback(async () => {
    // 保存服务和添加模型可以相继刷新列表，旧请求不得覆盖最新结果。
    const version = ++modelLoadVersion.current;
    try {
      setModelsLoading(true);
      const data = await aiModelApi.listForAdmin();
      if (version !== modelLoadVersion.current) return;
      setModelsError(false);
      setModels(data);
    } catch (err) {
      if (version !== modelLoadVersion.current) return;
      setModelsError(true);
      toastApiError(err, "加载模型失败");
    } finally {
      if (version === modelLoadVersion.current) setModelsLoading(false);
    }
  }, []);

  const loadConfigs = useCallback(async () => {
    try {
      setConfigsLoading(true);
      const data = await apiConfigApi.listForAdmin();
      setConfigsError(false);
      setConfigs(data);
    } catch (err) {
      setConfigsError(true);
      toastApiError(err, "加载服务失败");
    } finally {
      setConfigsLoading(false);
    }
  }, []);

  const handleConfigSaved = (service: Pick<ApiConfig, "id" | "name">, pullModels: boolean) => {
    if (pullModels) setFetchModelsConfig(service);
    void loadConfigs();
    void loadModels();
  };

  const loadModelPresets = useCallback(async () => {
    try {
      const data = await aiModelApi.presets();
      setModelPresets(data);
    } catch (err) {
      console.error("加载模型预设失败:", err);
      toastApiError(err, "加载模型预设失败");
    }
  }, []);

  useEffect(() => {
    loadModels();
    loadConfigs();
    loadModelPresets();
  }, [loadConfigs, loadModelPresets, loadModels]);

  const handleTestTextModel = async (model: AiModel) => {
    setTestingModelIds((prev) => {
      const next = new Set(prev);
      next.add(model.id);
      return next;
    });

    try {
      const result = await aiModelApi.testTextConnectivity(model.id);
      const preview = result.responseText.replace(/\s+/g, " ").trim();
      const summary = preview.length > 120 ? `${preview.slice(0, 120)}...` : preview;
      const description = [
        summary ? `回复：${summary}` : "已收到模型响应",
        typeof result.durationMs === "number" ? `${result.durationMs} ms` : "",
      ].filter(Boolean).join(" · ");

      toast.success(`${result.modelName} 连通正常`, {
        description,
      });
    } catch (err) {
      toast.error(`${getModelDisplayParts(model).name} 检测失败`, {
        description: err instanceof Error ? err.message : "请求失败",
      });
    } finally {
      setTestingModelIds((prev) => {
        const next = new Set(prev);
        next.delete(model.id);
        return next;
      });
    }
  };

  const handleDeleteModel = async (id: number) => {
    const model = models.find((item) => item.id === id);
    if (!model) return;
    const ok = await confirm({
      title: "删除模型",
      description: `确定删除模型“${getModelDisplayParts(model).name}”吗？`,
      variant: "destructive", confirmText: "确定删除",
    });
    if (!ok) return;
    try {
      await aiModelApi.delete(id);
      await loadModels();
    } catch (err) {
      console.error("删除模型失败:", err);
      toastApiError(err, "删除模型失败");
    }
  };

  const handleDeleteConfig = async (id: number) => {
    const config = configs.find((item) => item.id === id);
    if (!config) return;
    const linkedModels = models.filter((model) => model.apiConfigId === id).length;
    const ok = await confirm({
      title: "删除服务",
      description: linkedModels
        ? `“${config.name}”关联了 ${linkedModels} 个模型。删除服务会影响这些模型的使用，确定删除吗？`
        : `确定删除服务“${config.name}”吗？`,
      variant: "destructive", confirmText: "确定删除",
    });
    if (!ok) return;
    try {
      await apiConfigApi.delete(id);
      await loadConfigs();
    } catch (err) {
      console.error("删除配置失败:", err);
      toastApiError(err, "删除配置失败");
    }
  };

  const handleToggleConfigCollapse = (configId: number) => {
    setCollapsedConfigIds(prev => {
      const next = new Set(prev);
      if (next.has(configId)) {
        next.delete(configId);
      } else {
        next.add(configId);
      }
      return next;
    });
  };

  const handleExport = (includeSecrets: boolean) => {
    const exportedConfigs = configs.map(config => ({
      ...config,
      ...(includeSecrets ? {} : { apiKey: undefined, appSecret: undefined, proxyPassword: undefined }),
    }));
    const payload = {
      version: 1,
      exportedAt: new Date().toISOString(),
      apiConfigs: exportedConfigs,
      models,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `ai-fusion-config-${new Date().toISOString().slice(0, 10)}.json`;
    anchor.click();
    URL.revokeObjectURL(url);
    toast.success(includeSecrets ? "配置已导出（含密钥）" : "配置已导出");
    setExportDialogOpen(false);
  };

  const handleImport = async (file: File) => {
    try {
      const parsed = JSON.parse(await file.text()) as { apiConfigs?: ApiConfig[]; models?: AiModel[] };
      if (!Array.isArray(parsed.apiConfigs) || !Array.isArray(parsed.models)) throw new Error("配置文件结构不正确");
      const configIdMap = new Map<number, number>();
      for (const source of parsed.apiConfigs) {
        const createdId = await apiConfigApi.create({
          name: source.name,
          platform: source.platform || undefined,
          textProtocol: source.textProtocol || undefined,
          imageProtocol: source.imageProtocol || undefined,
          videoProtocol: source.videoProtocol || undefined,
          apiUrl: source.apiUrl || undefined,
          autoAppendV1Path: source.autoAppendV1Path,
          proxyType: source.proxyType || "none",
          proxyHost: source.proxyHost || undefined,
          proxyPort: source.proxyPort || undefined,
          proxyUsername: source.proxyUsername || undefined,
          proxyPassword: source.proxyPassword || undefined,
          apiKey: source.apiKey || undefined,
          appId: source.appId || undefined,
          appSecret: source.appSecret || undefined,
          status: source.status,
          remark: source.remark || undefined,
        });
        if (typeof source.id === "number") configIdMap.set(source.id, createdId);
      }
      for (const source of parsed.models) {
        const apiConfigId = source.apiConfigId ? configIdMap.get(source.apiConfigId) : undefined;
        if (!apiConfigId) continue;
        await aiModelApi.create({
          name: source.name,
          code: source.code,
          capabilityPresetCode: source.capabilityPresetCode || undefined,
          modelProtocol: source.modelProtocol || undefined,
          modelType: source.modelType,
          icon: source.icon || undefined,
          description: source.description || undefined,
          sort: source.sort,
          config: source.config || undefined,
          maxConcurrency: source.maxConcurrency || undefined,
          defaultModel: false,
          supportVision: source.supportVision,
          multimodalInputTypes: source.multimodalInputTypes,
          multimodalInputTransports: source.multimodalInputTransports,
          supportReasoning: source.supportReasoning,
          reasoningEffortLevels: source.reasoningEffortLevels ?? [],
          contextWindow: source.contextWindow || undefined,
          apiConfigId,
        });
      }
      await Promise.all([loadConfigs(), loadModels()]);
      toast.success("配置已导入", { description: "已添加服务和模型，原配置仍保留。" });
    } catch (error) {
      toast.error("导入失败", { description: error instanceof Error ? error.message : "请检查 JSON 文件" });
    } finally {
      if (importInputRef.current) importInputRef.current.value = "";
    }
  };

  const loading = modelsLoading || configsLoading;
  const loadError = modelsError || configsError;
  return (
    <div className="min-w-0">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border/50 pb-4">
        <h1 className="studio-page-title">模型</h1>
        {!loadError && (
          <div className="flex items-center gap-2">
            <input ref={importInputRef} type="file" accept="application/json,.json" className="hidden"
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) void handleImport(file);
              }} />
            <ModelActionsMenu label="更多配置操作" actions={[
              { label: "导入配置", onClick: () => importInputRef.current?.click(), disabled: loading },
              { label: "导出配置", disabled: loading || !configs.length, onClick: () => {
                setExportIncludeSecrets(false);
                setExportDialogOpen(true);
              } },
            ]} />
            <Button variant={configs.length ? "outline" : "default"} disabled={loading}
              onClick={() => { setEditingConfig(null); setConfigDialogOpen(true); }}>
              <Plus aria-hidden="true" />添加服务
            </Button>
          </div>
        )}
      </header>
      {loadError ? (
        <div className="space-y-3 py-6">
          <p role="alert" className="text-sm text-destructive">暂时无法读取模型和服务配置。</p>
          <Button variant="outline" disabled={loading}
            onClick={() => { void loadModels(); void loadConfigs(); }}>重新加载</Button>
        </div>
      ) : !configs.length ? (
        <p role="status" className="py-6 text-sm text-muted-foreground">
          {loading ? "正在读取服务…" : "添加服务后即可拉取模型。"}
        </p>
      ) : (
        <>
          <section aria-labelledby="services-heading" className="mt-6">
            <h2 id="services-heading" className="pb-3 text-base font-semibold">模型服务</h2>
            <div className="divide-y divide-border/40 border-y border-border/40">
              {loading ? (
                <p role="status" className="py-5 text-sm text-muted-foreground">正在读取模型…</p>
              ) : configs.map((config) => (
                <ServicePanel
                  key={config.id}
                  config={config}
                  models={models.filter((model) => model.apiConfigId === config.id)}
                  presets={modelPresets}
                  collapsed={collapsedConfigIds.has(config.id)}
                  testing={testingModelIds}
                  onToggle={() => handleToggleConfigCollapse(config.id)}
                  onSync={() => setFetchModelsConfig(config)}
                  onWorkflow={() => setWorkflowManagerConfig(config)}
                  onEdit={() => { setEditingConfig(config); setConfigDialogOpen(true); }}
                  onDelete={() => handleDeleteConfig(config.id)}
                  onTestModel={handleTestTextModel}
                  onDeleteModel={handleDeleteModel}
                  onEditModel={(model) => {
                    setEditingModel(model);
                    setModelDialogApiConfigId(model ? undefined : config.id);
                    setModelDialogOpen(true);
                  }}
                />
              ))}
            </div>
          </section>
          <OutlineModelAssignments
            models={models}
            configs={configs}
            presets={modelPresets}
            onModelsChanged={loadModels}
            loading={loading}
            onReveal={(id) => setCollapsedConfigIds((previous) => {
              const next = new Set(previous);
              next.delete(id);
              return next;
            })}
          />
        </>
      )}

      <Dialog open={exportDialogOpen} onOpenChange={setExportDialogOpen}>
        <DialogContent className="flex max-h-[calc(100vh-2rem)] flex-col overflow-hidden sm:max-w-md">
          <DialogHeader className="shrink-0">
            <DialogTitle>导出配置</DialogTitle>
            <DialogDescription>导出所有服务和模型的配置文件，默认不含密钥。</DialogDescription>
          </DialogHeader>
          <div className="min-h-0 overflow-y-auto">
            <label className="flex cursor-pointer items-center gap-2 py-2 text-sm">
              <Checkbox aria-label="包含密钥" checked={exportIncludeSecrets}
                onCheckedChange={(checked) => setExportIncludeSecrets(checked === true)} />
              包含密钥
            </label>
            {exportIncludeSecrets && <p className="text-xs text-muted-foreground">导出文件含明文密钥，仅在可信环境中使用。</p>}
          </div>
          <DialogFooter className="shrink-0">
            <DialogClose render={<Button variant="outline" />}>取消</DialogClose>
            <Button onClick={() => handleExport(exportIncludeSecrets)}>
              <Download aria-hidden="true" />导出
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <ApiConfigDialog
        open={configDialogOpen}
        onOpenChange={setConfigDialogOpen}
        editingConfig={editingConfig}
        onSaved={handleConfigSaved}
      />
      <ComfyUiWorkflowManagerDialog
        open={workflowManagerConfig !== null}
        onOpenChange={open => { if (!open) setWorkflowManagerConfig(null); }}
        apiConfig={workflowManagerConfig}
        onChanged={() => { loadModels(); }}
      />
      <AiModelDialog
        open={modelDialogOpen}
        onOpenChange={setModelDialogOpen}
        editingModel={editingModel}
        apiConfigs={configs}
        defaultApiConfigId={modelDialogApiConfigId}
        onSaved={() => { loadModels(); }}
      />
      {fetchModelsConfig && (
        <FetchRemoteModelsDialog
          key={fetchModelsConfig.id}
          onClose={() => setFetchModelsConfig(null)}
          service={fetchModelsConfig}
          existingModelCodes={new Set(models.filter(m => m.apiConfigId === fetchModelsConfig.id).map(m => m.code))}
          onAdded={() => {
            setCollapsedConfigIds((current) => {
              const expanded = new Set(current);
              expanded.delete(fetchModelsConfig.id);
              return expanded;
            });
            void loadModels();
          }}
        />
      )}
    </div>
  );
}
