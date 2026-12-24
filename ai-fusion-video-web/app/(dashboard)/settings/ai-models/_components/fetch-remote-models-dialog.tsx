"use client";

import { useEffect, useRef, useState } from "react";
import { Loader2, Search, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { aiModelApi, apiConfigApi, type ApiConfig, type RemoteModel } from "@/lib/api/ai-model";
import { getModelDisplayParts } from "@/lib/model-display";
import { cn } from "@/lib/utils";
import { modelDiscoveryError, remoteModelRequest } from "./remote-model-import";
import { RemoteModelOptions, RemoteModelRow } from "./remote-model-picker-parts";

interface FetchRemoteModelsDialogProps {
  service: Pick<ApiConfig, "id" | "name">;
  existingModelCodes: ReadonlySet<string>;
  onClose: () => void;
  onAdded: () => void;
}

export function FetchRemoteModelsDialog({ service, existingModelCodes, onClose, onAdded }: FetchRemoteModelsDialogProps) {
  const [attempt, setAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [remoteModels, setRemoteModels] = useState<RemoteModel[]>([]);
  const [loadError, setLoadError] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [showCodes, setShowCodes] = useState(false);
  const [multiple, setMultiple] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set());
  const [addedIds, setAddedIds] = useState<Set<string>>(() => new Set());
  const [pendingIds, setPendingIds] = useState<Set<string> | null>(null);
  const [addError, setAddError] = useState("");
  const [modelType, setModelType] = useState(1);
  const submitLock = useRef(false);
  const results = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void apiConfigApi.remoteModels(service.id, signal).then((models) => {
      if (!signal.aborted) setRemoteModels([...new Map(models.map((model) => [model.id, model])).values()]);
    }).catch((cause) => {
      if (!signal.aborted) setLoadError(modelDiscoveryError(cause));
    }).finally(() => {
      if (!signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [service.id, attempt]);

  const alreadyAdded = new Set([...existingModelCodes, ...addedIds]);
  const selected = [...selectedIds].filter((id) => !alreadyAdded.has(id));
  const adding = pendingIds !== null;
  const query = searchQuery.trim().toLowerCase();
  const displayNames = new Map<string, number>();
  const entries = remoteModels.map((model) => {
    const { name } = getModelDisplayParts({ name: model.displayName, code: model.id });
    displayNames.set(name, (displayNames.get(name) ?? 0) + 1);
    return { model, name };
  });
  const matches = entries.filter(({ model, name }) => !query ||
    [name, model.id, model.ownedBy].some((value) => value?.toLowerCase().includes(query)));
  const selectable = matches.filter(({ model }) => !alreadyAdded.has(model.id));
  const allSelected = selectable.length > 0 && selectable.every(({ model }) => selectedIds.has(model.id));
  const hasAliases = entries.some(({ name, model }) => name !== model.id);
  const canChooseType = remoteModels.some((model) => model.modelType == null && !alreadyAdded.has(model.id));

  function toggleModel(id: string, checked: boolean) {
    setSelectedIds((previous) => {
      const next = new Set(previous);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  function toggleAll() {
    setSelectedIds((previous) => {
      const next = new Set(previous);
      for (const { model } of selectable) {
        if (allSelected) next.delete(model.id);
        else next.add(model.id);
      }
      return next;
    });
  }

  async function addModels(ids: string[]) {
    if (submitLock.current) return;
    const requested = new Set(ids);
    const models = remoteModels.filter(({ id }) => requested.has(id) && !alreadyAdded.has(id));
    if (!models.length) return;
    submitLock.current = true;
    setPendingIds(new Set(models.map(({ id }) => id)));
    setAddError("");
    const added: string[] = [];
    try {
      const presets = models.some((model) => model.capabilityPresetCode) ? await aiModelApi.presets() : [];
      const byCode = new Map(presets.map((preset) => [preset.code, preset]));
      for (const model of models) {
        await aiModelApi.create(remoteModelRequest(model, service.id, modelType, byCode.get(model.capabilityPresetCode ?? "")));
        added.push(model.id);
      }
      toast.success(added.length === 1 ? "已添加模型" : `已添加 ${added.length} 个模型`);
      onClose();
    } catch (cause) {
      const message = getApiErrorMessage(cause);
      setAddError(added.length ? `已添加 ${added.length} 个，其余未添加：${message}` : `添加失败：${message}`);
    } finally {
      if (added.length) {
        setAddedIds((previous) => new Set([...previous, ...added]));
        setSelectedIds((previous) => new Set([...previous].filter((id) => !added.includes(id))));
        onAdded();
      }
      setPendingIds(null);
      submitLock.current = false;
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !submitLock.current) onClose(); }}>
      <DialogContent showCloseButton={false} className={cn(
        "flex max-h-[calc(100dvh-2rem)] flex-col gap-0 overflow-hidden p-0 sm:max-w-xl",
        remoteModels.length > 6 && "h-[32rem]",
      )}>
        <DialogHeader className="shrink-0 px-4 pt-3 pb-2 sm:px-5">
          <div className="flex min-w-0 items-center justify-between gap-3">
            <div className="flex min-w-0 items-baseline gap-3">
              <DialogTitle className="shrink-0">拉取模型</DialogTitle>
              <DialogDescription className="truncate" title={service.name}>{service.name}</DialogDescription>
              {!!remoteModels.length && (
                <span role="status" className="shrink-0 text-xs tabular-nums text-muted-foreground">
                  {query ? `${matches.length} / ${remoteModels.length}` : `${remoteModels.length} 个`}
                </span>
              )}
            </div>
            <DialogClose render={<Button variant="ghost" size="icon-sm" aria-label="关闭" title="关闭" disabled={adding} />}>
              <X aria-hidden="true" />
            </DialogClose>
          </div>
        </DialogHeader>
        {loading ? (
          <p role="status" className="flex items-center gap-2 px-4 pt-3 pb-6 text-sm text-muted-foreground sm:px-5">
            <Loader2 aria-hidden="true" className="size-4 animate-spin motion-reduce:animate-none" />正在拉取…
          </p>
        ) : loadError || !remoteModels.length ? (
          <div className="min-h-0 space-y-3 overflow-y-auto px-4 pt-2 pb-5 sm:px-5">
            <p role={loadError ? "alert" : "status"} className={loadError ? "text-destructive" : "text-muted-foreground"}>
              {loadError || "服务未返回可用模型，请检查服务地址和密钥权限。"}
            </p>
            <Button variant="outline" size="sm" onClick={() => {
              setLoading(true);
              setLoadError("");
              setAttempt((value) => value + 1);
            }}>重试</Button>
          </div>
        ) : (
          <>
            <div className="flex min-w-0 shrink-0 items-center gap-2 border-b border-border/50 px-4 pb-3 sm:px-5">
              <div className="relative min-w-0 flex-1">
                <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
                <Input type="search" aria-label="搜索模型" placeholder="搜索模型" value={searchQuery}
                  onChange={(event) => {
                    setSearchQuery(event.target.value);
                    results.current?.scrollTo({ top: 0 });
                  }} className="pl-9" />
              </div>
              <Button size="sm" variant={multiple ? "secondary" : "ghost"} aria-pressed={multiple}
                disabled={adding} onClick={() => setMultiple(!multiple)}>
                {multiple ? "退出多选" : "多选"}
              </Button>
              <RemoteModelOptions disabled={adding} type={canChooseType ? modelType : undefined} onTypeChange={setModelType}
                showCodes={hasAliases ? showCodes : undefined} onShowCodesChange={setShowCodes} />
            </div>
            {addError && <p role="alert" className="shrink-0 border-b border-border/40 px-4 py-2 text-sm wrap-anywhere text-destructive sm:px-5">{addError}</p>}
            <div ref={results} className="min-h-0 grow overflow-y-auto overscroll-contain px-4 sm:px-5">
              {!matches.length ? (
                <p role="status" className="py-6 text-sm text-muted-foreground">没有匹配的模型</p>
              ) : (
                <ul aria-label="可用模型" className="divide-y divide-border/40">
                  {matches.map(({ model, name }) => {
                    const duplicateName = (displayNames.get(name) ?? 0) > 1;
                    const showCode = showCodes || duplicateName || (!!query && !name.toLowerCase().includes(query) && model.id.toLowerCase().includes(query));
                    return <RemoteModelRow key={model.id} name={name} code={model.id} showCode={showCode} duplicateName={duplicateName}
                      type={model.modelType ?? modelType} existing={alreadyAdded.has(model.id)} multiple={multiple}
                      selected={selectedIds.has(model.id)} adding={adding} busy={!!pendingIds?.has(model.id)}
                      onToggle={(checked) => toggleModel(model.id, checked)} onAdd={() => void addModels([model.id])} />;
                  })}
                </ul>
              )}
            </div>
            {multiple && (
              <DialogFooter className="shrink-0 flex-row items-center justify-between border-t border-border/50 px-4 py-3 sm:justify-between sm:px-5">
                <Button variant="ghost" size="sm" title="只影响当前搜索结果" disabled={adding || !selectable.length} onClick={toggleAll}>
                  {allSelected ? "取消全选" : "全选"}
                </Button>
                <span className="sr-only" role="status">已选 {selected.length} 个</span>
                <Button onClick={() => void addModels(selected)} disabled={adding || !selected.length} aria-busy={adding}>
                  {adding && <Loader2 aria-hidden="true" className="animate-spin motion-reduce:animate-none" />}
                  {selected.length ? `添加 ${selected.length} 个` : "添加"}
                </Button>
              </DialogFooter>
            )}
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
