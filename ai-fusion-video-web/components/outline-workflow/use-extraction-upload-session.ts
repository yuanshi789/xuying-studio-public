"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { projectApi } from "@/lib/api/project";
import { getApiErrorMessage } from "@/lib/api/api-error";
import {
  outlineWorkflowApi,
  isOutlineJobActive,
  type OutlineJobDetail,
} from "@/lib/api/outline-workflow";
import {
  buildVideoInventory,
  inspectEpisodeAssignments,
  type OutlineFileSelection,
  type OutlineVideoFile,
} from "@/lib/outline-video-files";
import { readDroppedFiles } from "@/lib/outline-folder-drop";
import { validTolerance } from "@/components/outline-workflow/workflow-settings";
import type { ExtractionUploadLimiter } from "./extraction-upload-limiter";
import { NEW_EXTRACTION_SELECTION } from "./extraction-upload-sessions";
import {
  canStartUploadedExtraction,
  loadSavedExtraction,
  startUploadedExtraction,
} from "./extraction-upload-recovery";

export interface AssignedVideo extends OutlineVideoFile {
  episode: number | null;
}

export interface ExtractionUploadSessionOptions {
  sessionId: string;
  enabled: boolean;
  storageKey: string;
  primary: boolean;
  limiter: ExtractionUploadLimiter;
  isJobActionPending: (id: string) => boolean;
  initialModelId: number | null;
  initialTolerance: string;
  isJobAssignedElsewhere: (jobId: string, sessionId: string) => boolean;
}

export function useExtractionUploadSession({
  sessionId, enabled, storageKey, primary, limiter, isJobActionPending,
  initialModelId, initialTolerance, isJobAssignedElsewhere,
}: ExtractionUploadSessionOptions) {
  const [title, setTitle] = useState("");
  const [videos, setVideos] = useState<AssignedVideo[]>([]);
  const [ignored, setIgnored] = useState<string[]>([]);
  const [unsupported, setUnsupported] = useState<string[]>([]);
  const [job, setJob] = useState<OutlineJobDetail | null>(null);
  const [restoring, setRestoring] = useState(false);
  const [busy, setBusy] = useState(false);
  const [queued, setQueued] = useState(false);
  const [readingFolder, setReadingFolder] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const [percent, setPercent] = useState(0);
  const projectId = useRef<number | null>(null);
  const [knownProjectId, setKnownProjectId] = useState<number | null>(null);
  const lock = useRef(false);
  const transfer = useRef<AbortController | null>(null);
  const folderLock = useRef(false);
  const folderRevision = useRef(0);
  const mounted = useRef(false);
  const recoveryLock = useRef(false);
  const recoveryTransfer = useRef<AbortController | null>(null);
  const pendingRestore = useRef<string | null>(null);
  const jobRef = useRef<OutlineJobDetail | null>(null);
  const jobRevision = useRef(0);
  const [tolerance, setTolerance] = useState(initialTolerance);
  const [modelId, setModelId] = useState<number | null>(initialModelId);
  const clearTask = useCallback(() => {
    transfer.current?.abort();
    recoveryTransfer.current?.abort();
    transfer.current = null;
    recoveryTransfer.current = null;
    lock.current = false;
    recoveryLock.current = false;
    folderLock.current = false;
    folderRevision.current += 1;
    pendingRestore.current = null;
    jobRevision.current += 1;
    jobRef.current = null;
    setJob(null);
    // An explicit new task must survive router remounts and page refreshes.
    // Removing the key makes automatic recovery rediscover the stopped task.
    sessionStorage.setItem(storageKey, NEW_EXTRACTION_SELECTION);
    projectId.current = null;
    setKnownProjectId(null);
    setTitle("");
    setVideos([]);
    setIgnored([]);
    setUnsupported([]);
    setStatus("");
    setError(null);
    setPollError(null);
    setPercent(0);
    setBusy(false);
    setQueued(false);
    setRestoring(false);
    setReadingFolder(false);
  }, [storageKey]);
  const updateJob = useCallback(
    (value: OutlineJobDetail | null) => {
      if (value?.status === "cancelled") {
        clearTask();
        return;
      }
      jobRevision.current += 1;
      jobRef.current = value;
      setJob(value);
      if (value) sessionStorage.setItem(storageKey, value.id);
      else sessionStorage.removeItem(storageKey);
    },
    [storageKey, clearTask],
  );
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      transfer.current?.abort();
      recoveryTransfer.current?.abort();
      transfer.current = null;
      recoveryTransfer.current = null;
      lock.current = false;
      recoveryLock.current = false;
      folderLock.current = false;
      folderRevision.current += 1;
    };
  }, []);

  const restoreJob = useCallback(
    async function restore(requestedId?: string): Promise<void> {
      if (!enabled || !mounted.current) return;
      const savedSelection = sessionStorage.getItem(storageKey);
      if (!requestedId && savedSelection === NEW_EXTRACTION_SELECTION) return;
      if (!requestedId && !savedSelection && !primary) return;
      if (recoveryLock.current) {
        if (requestedId) pendingRestore.current = requestedId;
        return;
      }
      if (lock.current || folderLock.current) {
        if (requestedId && requestedId !== jobRef.current?.id)
          toast.info("当前文件仍在读取或上传，请完成后再继续其他上传任务");
        return;
      }
      if (
        jobRef.current &&
        (!requestedId || requestedId === jobRef.current.id) &&
        !canStartUploadedExtraction(jobRef.current)
      )
        return;
      recoveryLock.current = true;
      const controller = new AbortController();
      recoveryTransfer.current = controller;
      setRestoring(true);
      setError(null);
      let revision = jobRevision.current;
      try {
        let id = requestedId || savedSelection;
        if (!id) {
          const rows = await outlineWorkflowApi.rows(controller.signal);
          id =
            rows
              .map((row) => row.original)
              .filter(
                (value) =>
                  value && !isJobAssignedElsewhere(value.id, sessionId) &&
                  (isOutlineJobActive(value) ||
                    value.status === "draft" ||
                    value.status === "stopped"),
              )
              .sort(
                (a, b) => Date.parse(b!.updatedAt) - Date.parse(a!.updatedAt),
              )[0]?.id ?? null;
        }
        if (!id || !mounted.current || controller.signal.aborted) return;
        if (isJobAssignedElsewhere(id, sessionId)) return;
        sessionStorage.setItem(storageKey, id);
        const saved = await loadSavedExtraction(
          id,
          outlineWorkflowApi.job,
          projectApi.get,
          controller.signal,
        );
        if (!mounted.current || controller.signal.aborted || revision !== jobRevision.current) return;
        if (pendingRestore.current && pendingRestore.current !== id) return;
        if (!saved) {
          clearTask();
          return;
        }
        const { job: existing, project } = saved;
        projectId.current = project.id;
        setKnownProjectId(project.id);
        setTitle(project.name);
        setVideos([]);
        setIgnored([]);
        setUnsupported([]);
        setError(null);
        setPollError(null);
        updateJob(existing);
        revision = jobRevision.current;
        setStatus(
          existing.status === "draft"
            ? `已保存 ${existing.uploadedEpisodes.length} / ${existing.expectedEpisodes.length} 集，请重新选择原视频文件夹继续上传`
            : "",
        );
        if (canStartUploadedExtraction(existing)) {
          setStatus("视频已全部上传，正在恢复提取");
          const started = await startUploadedExtraction(
            existing,
            outlineWorkflowApi.start,
            controller.signal,
          );
          if (!mounted.current || controller.signal.aborted) return;
          if (jobRef.current?.id !== id) return;
          if (pendingRestore.current && pendingRestore.current !== id) return;
          updateJob(started);
          setPercent(100);
          setStatus("");
        }
      } catch (cause) {
        if (mounted.current && !controller.signal.aborted && revision === jobRevision.current)
          setError(getApiErrorMessage(cause));
      } finally {
        if (recoveryTransfer.current === controller) {
          recoveryLock.current = false;
          recoveryTransfer.current = null;
        }
        if (mounted.current && !controller.signal.aborted) {
          setRestoring(false);
          const pending = pendingRestore.current;
          pendingRestore.current = null;
          if (pending) void restore(pending);
        }
      }
    },
    [enabled, storageKey, updateJob, clearTask, primary, isJobAssignedElsewhere, sessionId],
  );

  useEffect(() => {
    void restoreJob();
  }, [restoreJob]);

  const trackedJobId = job?.id;
  const trackedJobStatus = job?.status;
  useEffect(() => {
    if (
      !trackedJobId ||
      trackedJobStatus === "completed" ||
      trackedJobStatus === "cancelled" ||
      busy ||
      restoring ||
      !enabled
    )
      return;
    let active = true;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const revision = jobRevision.current;
      try {
        const current = await outlineWorkflowApi.job(
          trackedJobId,
          controller.signal,
        );
        if (
          !active ||
          lock.current ||
          recoveryLock.current ||
          isJobActionPending(trackedJobId) ||
          revision !== jobRevision.current
        )
          return;
        updateJob(current);
        setPollError(null);
        if (canStartUploadedExtraction(current)) void restoreJob(current.id);
      } catch (cause) {
        if (active)
          setPollError(`更新任务进度失败：${getApiErrorMessage(cause)}`);
      } finally {
        if (active) timer = setTimeout(poll, 5000);
      }
    };
    timer = setTimeout(poll, 3000);
    return () => {
      active = false;
      controller.abort();
      clearTimeout(timer);
    };
  }, [
    trackedJobId,
    trackedJobStatus,
    busy,
    restoring,
    enabled,
    updateJob,
    isJobActionPending,
    restoreJob,
  ]);

  useEffect(() => {
    if (!busy) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [busy]);

  const applyFiles = (
    files: readonly OutlineFileSelection[],
    ignoredPaths: readonly string[] = [],
  ) => {
    const inventory = buildVideoInventory(files);
    setVideos(
      inventory.videos.map((video) => ({
        ...video,
        episode: video.suggestedEpisode,
      })),
    );
    setIgnored([...ignoredPaths, ...inventory.ignoredFiles]);
    setUnsupported(inventory.unsupportedVideoFiles);
    setError(
      !inventory.videos.length && !inventory.unsupportedVideoFiles.length
        ? "未找到可提取的视频，请检查文件夹内容后重新选择。"
        : null,
    );
    const firstVideo = inventory.videos[0];
    if (firstVideo) {
      setTitle(
        (current) =>
          current ||
          (firstVideo.relativePath.includes("/")
            ? firstVideo.relativePath.split("/")[0]
            : firstVideo.file.name.replace(/\.[^.]+$/, "")),
      );
    }
  };
  const selectFiles = (files: readonly OutlineFileSelection[]) => {
    if (
      !enabled || !mounted.current ||
      lock.current ||
      folderLock.current ||
      recoveryLock.current ||
      isOutlineJobActive(jobRef.current) ||
      !files.length
    )
      return;
    applyFiles(files);
  };
  const dropFiles = async (dataTransfer: DataTransfer) => {
    if (
      !enabled || !mounted.current ||
      lock.current ||
      folderLock.current ||
      recoveryLock.current ||
      isOutlineJobActive(jobRef.current)
    )
      return;
    folderLock.current = true;
    const revision = ++folderRevision.current;
    setReadingFolder(true);
    setError(null);
    try {
      const { files, ignoredPaths } = await readDroppedFiles(dataTransfer);
      if (mounted.current && revision === folderRevision.current) applyFiles(files, ignoredPaths);
    } catch (cause) {
      if (mounted.current && revision === folderRevision.current) {
        setVideos([]);
        setIgnored([]);
        setUnsupported([]);
        setError(getApiErrorMessage(cause));
      }
    } finally {
      if (revision === folderRevision.current) {
        folderLock.current = false;
        if (mounted.current) setReadingFolder(false);
      }
    }
  };
  const assignments = inspectEpisodeAssignments(videos);
  const invalid =
    !videos.length ||
    assignments.invalidIds.length > 0 ||
    assignments.duplicateEpisodes.length > 0 ||
    assignments.missingRanges.length > 0 ||
    (videos.length > 0 && !videos.some((video) => video.episode === 1)) ||
    unsupported.length > 0;

  const start = async (modelId: number | null, tolerance: string) => {
    if (
      !enabled || !mounted.current ||
      lock.current ||
      folderLock.current ||
      recoveryLock.current ||
      isOutlineJobActive(jobRef.current) ||
      invalid ||
      !title.trim() ||
      (!modelId && !job) ||
      !validTolerance(tolerance)
    )
      return;
    lock.current = true;
    const controller = new AbortController();
    transfer.current = controller;
    setBusy(true);
    setQueued(true);
    setStatus("等待上传，最多同时上传 3 部剧");
    setError(null);
    let release: (() => void) | undefined;
    try {
      release = await limiter.acquire(controller.signal);
      if (!mounted.current || controller.signal.aborted) return;
      setQueued(false);
      let current = job
        ? await outlineWorkflowApi.job(job.id, controller.signal)
        : null;
      if (!mounted.current || controller.signal.aborted) return;
      if (current && current.status !== "draft") {
        if (mounted.current) updateJob(current);
        return;
      }
      const episodes = videos
        .map((video) => video.episode!)
        .sort((a, b) => a - b);
      if (
        current &&
        JSON.stringify([...current.expectedEpisodes].sort((a, b) => a - b)) !==
          JSON.stringify(episodes)
      ) {
        throw new Error(
          "此文件夹的集号与已创建任务不一致，请选择原文件夹并核对集号",
        );
      }
      if (!current) {
        setStatus("正在创建项目");
        if (!projectId.current) {
          const created = await projectApi.create({ name: title.trim() }, controller.signal);
          if (!mounted.current || controller.signal.aborted) return;
          projectId.current = created.id;
          setKnownProjectId(created.id);
        }
        if (!mounted.current || controller.signal.aborted) return;
        current = await outlineWorkflowApi.createExtraction(
          projectId.current,
          {
            title: title.trim(),
            modelId: modelId!,
            tolerancePercent: Number(tolerance),
            episodes,
          },
          controller.signal,
        );
        if (!mounted.current || controller.signal.aborted) return;
        updateJob(current);
      }
      for (const saved of current.uploadedVideos) {
        const selected = videos.find(
          (video) => video.episode === saved.episode,
        );
        if (
          !selected ||
          selected.file.name !== saved.name ||
          selected.file.size !== saved.size
        ) {
          throw new Error(
            `第 ${saved.episode} 集与之前上传的视频不一致，请重新选择原视频文件夹`,
          );
        }
      }
      const uploaded = new Set(current.uploadedEpisodes);
      for (const video of videos) {
        if (!mounted.current || controller.signal.aborted) return;
        if (uploaded.has(video.episode!)) continue;
        const completed = uploaded.size;
        setStatus(
          `上传第 ${video.episode} 集 · ${completed + 1} / ${videos.length}`,
        );
        setPercent(Math.round((completed / videos.length) * 100));
        current = await outlineWorkflowApi.uploadVideo(
          current.id,
          video.episode!,
          video.file,
          (value) => {
            if (!mounted.current || controller.signal.aborted) return;
            setPercent(
              Math.round(((completed + value / 100) / videos.length) * 100),
            );
          },
          controller.signal,
        );
        uploaded.add(video.episode!);
        if (!mounted.current || controller.signal.aborted) return;
        updateJob(current);
      }
      setStatus("视频已上传，正在开始提取");
      const started = await outlineWorkflowApi.start(
        current.id,
        controller.signal,
      );
      if (!mounted.current || controller.signal.aborted) return;
      updateJob(started);
      setPercent(100);
      setStatus("");
      setVideos([]);
      setIgnored([]);
      setUnsupported([]);
      toast.success("已开始提取，处理进度会保存在项目列表");
    } catch (cause) {
      if (mounted.current && !controller.signal.aborted) setError(getApiErrorMessage(cause));
    } finally {
      release?.();
      if (transfer.current === controller) {
        lock.current = false;
        transfer.current = null;
      }
      if (mounted.current && !controller.signal.aborted) {
        setBusy(false);
        setQueued(false);
      }
    }
  };
  const reset = () => {
    if (lock.current || folderLock.current || recoveryLock.current) return;
    clearTask();
  };
  const forgetProject = (removedProjectId: number) => {
    if (jobRef.current?.projectId === removedProjectId || projectId.current === removedProjectId)
      clearTask();
  };
  const syncJob = (value: OutlineJobDetail) => {
    if (jobRef.current?.id === value.id) updateJob(value);
  };
  return {
    title,
    setTitle,
    videos,
    setVideos,
    ignored,
    unsupported,
    job,
    busy,
    queued,
    readingFolder,
    restoring,
    status,
    error: error || pollError,
    percent,
    selectFiles,
    dropFiles,
    assignments,
    invalid,
    start,
    restoreJob,
    reset,
    forgetProject,
    syncJob,
    tolerance,
    setTolerance,
    modelId,
    setModelId,
    projectId: job?.projectId ?? knownProjectId,
  };
}

export type ExtractionUploadSessionController = ReturnType<typeof useExtractionUploadSession>;
