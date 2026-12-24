"use client";

import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { storageConfigApi, type StorageConfig } from "@/lib/api/storage";
import { agentConfigApi, type AgentWorkspaceConfig, type AgentStateCleanupPolicy } from "@/lib/api/agent-config";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { toastApiError } from "@/lib/api/toast-api-error";
import { WorkspaceStorageSection } from "../../settings/agents/_components/workspace-storage-section";
import { StateRetentionSection } from "../../settings/agents/_components/state-retention-section";

export default function AdminAgentsPage() {
  const [workspace, setWorkspace] = useState<AgentWorkspaceConfig | null>(null);
  const [statePolicy, setStatePolicy] = useState<AgentStateCleanupPolicy | null>(null);
  const [storageConfigs, setStorageConfigs] = useState<StorageConfig[]>([]);
  const [failure, setFailure] = useState("");
  const [attempt, setAttempt] = useState(0);

  const loadWorkspace = useCallback(async () => {
    setWorkspace(await agentConfigApi.workspace());
  }, []);

  useEffect(() => {
    let active = true;
    void Promise.all([agentConfigApi.workspace(), agentConfigApi.stateCleanupPolicy(), storageConfigApi.list()])
      .then(([config, policy, storage]) => {
        if (!active) return;
        setWorkspace(config);
        setStatePolicy(policy);
        setStorageConfigs(storage);
      })
      .catch((error) => { if (active) setFailure(getApiErrorMessage(error)); });
    return () => { active = false; };
  }, [attempt]);

  useEffect(() => {
    if (!workspace || !["copying", "verifying", "cutover"].includes(workspace.migrationStatus)) return;
    const timer = window.setInterval(() => {
      loadWorkspace().catch((error) => toastApiError(error, "刷新工作空间迁移状态失败"));
    }, 2000);
    return () => window.clearInterval(timer);
  }, [loadWorkspace, workspace]);

  if (failure) {
    return (
      <div className="space-y-3">
        <p role="alert" className="text-sm text-destructive">{failure}</p>
        <Button variant="outline" onClick={() => { setFailure(""); setAttempt((value) => value + 1); }}>重新加载</Button>
      </div>
    );
  }
  if (!workspace || !statePolicy) {
    return <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
      <Loader2 className="size-4 animate-spin motion-reduce:animate-none" />正在读取工作空间…
    </p>;
  }
  return (
    <div className="space-y-6">
      <h1 className="studio-page-title">工作空间与数据保留</h1>
      <WorkspaceStorageSection config={workspace} storageConfigs={storageConfigs} isAdmin onRefresh={loadWorkspace} />
      <StateRetentionSection policy={statePolicy} isAdmin onSaved={setStatePolicy} />
    </div>
  );
}
