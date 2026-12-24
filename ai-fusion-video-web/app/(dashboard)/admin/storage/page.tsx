"use client";

import { useEffect, useState, useCallback } from "react";
import { Loader2, Plus, Trash2, Edit2, Star, HardDrive } from "lucide-react";
import { toastApiError } from "@/lib/api/toast-api-error";
import { useConfirm } from "@/components/ui/confirm-dialog";
import { cn } from "@/lib/utils";
import {
  storageConfigApi, STORAGE_PROVIDER_LABELS, STORAGE_TYPE_LABELS, type StorageConfig as StorageConfigType,
} from "@/lib/api/storage";
import { Button } from "@/components/ui/button";
import { StorageConfigDialog } from "./_components/storage-config-dialog";
import { normalizeStorageType } from "./_components/storage-support";

export default function StoragePage() {
  const { confirm } = useConfirm();
  const [storageConfigs, setStorageConfigs] = useState<StorageConfigType[]>([]);
  const [storageLoading, setStorageLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [storageDialogOpen, setStorageDialogOpen] = useState(false);
  const [editingStorageConfig, setEditingStorageConfig] = useState<StorageConfigType | null>(null);

  const loadStorageConfigs = useCallback(async () => {
    try {
      setStorageLoading(true);
      const data = await storageConfigApi.list();
      setStorageConfigs(data);
      setLoadError(false);
    } catch (err) {
      setLoadError(true);
      toastApiError(err, "加载存储配置列表失败");
    } finally {
      setStorageLoading(false);
    }
  }, []);

  useEffect(() => {
    loadStorageConfigs();
  }, [loadStorageConfigs]);

  const handleDeleteStorageConfig = async (id: number) => {
    const ok = await confirm({ title: "删除存储配置", description: "确定要删除该存储配置吗？此操作不可撤销。", variant: "destructive", confirmText: "确定删除" }); if (!ok) return;
    try {
      await storageConfigApi.delete(id);
      await loadStorageConfigs();
    } catch (err) {
      console.error("删除存储配置失败:", err);
      toastApiError(err, "删除存储配置失败");
    }
  };

  const handleSetDefaultStorage = async (id: number) => {
    try {
      await storageConfigApi.setDefault(id);
      await loadStorageConfigs();
    } catch (err) {
      console.error("设置默认存储失败:", err);
      toastApiError(err, "设置默认存储失败");
    }
  };

  return (
    <section aria-label="文件存储" className="overflow-hidden rounded-xl border border-border/30 bg-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/30 p-5">
        <h1 className="studio-page-title">
          存储位置
        </h1>
        <Button onClick={() => { setEditingStorageConfig(null); setStorageDialogOpen(true); }}>
          <Plus />
          添加存储
        </Button>
      </div>
      <div className="divide-y divide-border/30">
        {storageLoading ? (
          <p role="status" className="flex items-center justify-center gap-2 py-8 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin motion-reduce:animate-none" />正在读取存储位置…
          </p>
        ) : loadError ? (
          <div className="space-y-3 p-5 text-center">
            <p role="alert" className="text-sm text-destructive">无法读取存储位置。</p>
            <Button variant="outline" onClick={loadStorageConfigs}>重新加载</Button>
          </div>
        ) : storageConfigs.length === 0 ? (
          <div className={cn(
            "rounded-xl border border-dashed border-border/30 py-10 text-center",
            "bg-card/30"
          )}>
            <HardDrive className="h-8 w-8 text-muted-foreground/20 mx-auto mb-2" />
            <p className="text-sm text-muted-foreground">尚未添加存储位置</p>
            <p className="text-xs text-muted-foreground mt-1">点击上方「添加存储」开始</p>
          </div>
        ) : (
          storageConfigs.map((sc) => {
            const isLocal = normalizeStorageType(sc) === "local";
            const providerLabel = !isLocal
              ? STORAGE_PROVIDER_LABELS[sc.provider || "generic_s3"] || sc.provider || "S3 兼容"
              : STORAGE_TYPE_LABELS[sc.type] || sc.type;
            return (
              <div
                key={sc.id}
                className="min-w-0"
              >
                <div className="flex flex-wrap items-center gap-4 p-5">
                  <div className={cn(
                    "h-9 w-9 rounded-lg flex items-center justify-center shrink-0",
                    "bg-primary/5"
                  )}>
                    <HardDrive className={cn(
                      "h-4.5 w-4.5",
                      "text-primary"
                    )} />
                  </div>
                  <div className="min-w-36 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <p className="break-all text-sm font-medium">{sc.name}</p>
                      <span className="px-1.5 py-0.5 rounded bg-muted/50 text-xs text-muted-foreground">
                        {providerLabel}
                      </span>
                      {sc.isDefault && (
                        <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-primary/10 text-xs text-primary font-medium">
                          <Star className="h-2.5 w-2.5" />
                          默认
                        </span>
                      )}
                      <span className="text-xs text-muted-foreground">{sc.status === 1 ? "已启用" : "已停用"}</span>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                      {isLocal && sc.basePath && (
                        <span className="break-all font-mono text-xs">{sc.basePath}</span>
                      )}
                      {!isLocal && sc.endpoint && (
                        <span className="break-all font-mono text-xs">{sc.endpoint}</span>
                      )}
                      {!isLocal && sc.bucketName && (
                        <span className="break-all font-mono text-xs">/ {sc.bucketName}</span>
                      )}
                    </div>
                  </div>
                  {/* 右侧操作区 */}
                  <div className="flex flex-wrap items-center gap-2">
                    {!sc.isDefault && (
                      <Button variant="outline" size="sm" onClick={() => handleSetDefaultStorage(sc.id)}>
                        <Star />
                        设为默认
                      </Button>
                    )}
                    <Button variant="ghost" size="icon-sm" aria-label={`编辑 ${sc.name}`} onClick={() => { setEditingStorageConfig(sc); setStorageDialogOpen(true); }}>
                      <Edit2 />
                    </Button>
                    <Button variant="destructive-ghost" size="icon-sm" aria-label={`删除 ${sc.name}`} onClick={() => handleDeleteStorageConfig(sc.id)}>
                      <Trash2 />
                    </Button>
                  </div>
                </div>
              </div>
            );
          })
        )}
      </div>

      {/* Dialog */}
      <StorageConfigDialog
        open={storageDialogOpen}
        onOpenChange={setStorageDialogOpen}
        editingConfig={editingStorageConfig}
        onSaved={() => { loadStorageConfigs(); }}
      />
    </section>
  );
}
