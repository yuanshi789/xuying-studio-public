"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useConfirm } from "@/components/ui/confirm-dialog";
import { projectApi, type Project } from "@/lib/api/project";
import { getApiErrorMessage } from "@/lib/api/api-error";
import {
  outlineWorkflowApi,
  type OutlineWorkflowRow,
} from "@/lib/api/outline-workflow";
import { workbookIssue } from "./workbook-validation";

export function useWorkflowProjects() {
  const { confirm } = useConfirm();
  const [projects, setProjects] = useState<Project[]>([]);
  const [rows, setRows] = useState<OutlineWorkflowRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // 刷新片单成功不代表某个项目的导入或删除成功。
  const [actionErrors, setActionErrors] = useState<Record<number, string>>({});
  const setActionError = (id: number, message: string) => {
    setActionErrors((current) => ({ ...current, [id]: message }));
  };
  const [busyIds, setBusyIds] = useState<number[]>([]);
  const locks = useRef(new Set<number>());
  const revision = useRef(0);
  const refresh = useCallback(async () => {
    const current = ++revision.current;
    try {
      const [nextProjects, nextRows] = await Promise.all([
        projectApi.list(),
        outlineWorkflowApi.rows(),
      ]);
      if (current !== revision.current) return;
      setProjects(
        [...nextProjects].sort(
          (a, b) => Date.parse(b.createTime) - Date.parse(a.createTime) || b.id - a.id,
        ),
      );
      setRows(nextRows);
      setError(null);
    } catch (cause) {
      if (current === revision.current) setError(getApiErrorMessage(cause));
    } finally {
      if (current === revision.current) setLoading(false);
    }
  }, []);
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      await refresh();
      if (active) timer = setTimeout(poll, 5000);
    };
    void poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [refresh]);

  const perform = async (
    projectId: number,
    action: () => Promise<unknown>,
    message: string,
  ) => {
    if (locks.current.has(projectId)) return;
    locks.current.add(projectId);
    setActionError(projectId, "");
    setBusyIds([...locks.current]);
    try {
      await action();
      toast.success(message);
      await refresh();
    } catch (cause) {
      setActionError(projectId, getApiErrorMessage(cause));
    } finally {
      locks.current.delete(projectId);
      setBusyIds([...locks.current]);
    }
  };
  const upload = async (
    project: Project,
    kind: "original" | "replacement",
    file: File,
    modelId: number | null,
    tolerance: number,
  ) => {
    const issue = workbookIssue(file);
    if (issue) {
      setActionError(project.id, issue);
      return;
    }
    const row = rows.find((row) => row.projectId === project.id);
    const original = row?.original;
    if (kind === "original") {
      if (original && !await confirm({
        title: "重新导入原稿",
        description: `将用「${file.name}」替换《${project.name}》的当前原稿。`,
        note: row.replacement
          ? "导入成功后，片单将不再显示原来的原稿、替换表和替换稿。需要保留的文件请先下载。"
          : "导入成功后，片单将不再显示原来的原稿。需要保留的文件请先下载。",
        confirmText: "重新导入",
        variant: "warning",
      })) return;
      await perform(
        project.id,
        () => outlineWorkflowApi.importOriginal(project.id, file),
        "原版大纲已导入",
      );
      return;
    }
    if (!original || original.status !== "completed" || !modelId) {
      setActionError(project.id, "请先准备原版大纲并选择替换模型");
      return;
    }
    await perform(
      project.id,
      () =>
        outlineWorkflowApi.createReplacement(
          project.id,
          file,
          modelId,
          original.id,
          tolerance,
        ),
      "替换表已上传，正在自动生成替换大纲",
    );
  };
  return {
    projects,
    rows,
    loading,
    error,
    actionErrors,
    dismissError: (id: number) => setActionError(id, ""),
    busyIds,
    refresh,
    perform,
    upload,
  };
}
