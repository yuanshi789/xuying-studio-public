"use client";

import { memo, useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import type { OutlineJobDetail } from "@/lib/api/outline-workflow";
import { useOutlineJobActions } from "./use-outline-job-actions";
import { ExtractionUploadLimiter } from "./extraction-upload-limiter";
import {
  createUploadSession,
  canReuseEmptyUploadSession,
  findUploadSessionForJob,
  NEW_EXTRACTION_SELECTION,
  PRIMARY_UPLOAD_SESSION,
  readUploadSessions,
  uploadSessionStorageKey,
  uploadSessionsStorageKey,
  type SavedUploadSessions,
  type UploadSessionDefinition,
} from "./extraction-upload-sessions";
import {
  useExtractionUploadSession,
  type ExtractionUploadSessionController,
} from "./use-extraction-upload-session";

export interface ExtractionUploadSessionSummary {
  id: string;
  title: string;
  job: OutlineJobDetail | null;
  busy: boolean;
  queued: boolean;
  readingFolder: boolean;
  restoring: boolean;
  percent: number;
  status: string;
  error: string | null;
  videoCount: number;
  projectId: number | null;
}

export type ExtractionUploadState = ExtractionUploadSessionController & {
  jobActions: ReturnType<typeof useOutlineJobActions>;
  sessions: ExtractionUploadSessionSummary[];
  activeSessionId: string;
  selectSession: (id: string) => void;
  newSession: () => string;
  uploadingProjectIds: number[];
  hasUploads: boolean;
};

type PublishSession = (id: string, state: ExtractionUploadSessionController | null) => void;

const SessionHost = memo(function SessionHost({
  definition, enabled, userId, limiter, isJobActionPending, isJobAssignedElsewhere, publish,
}: {
  definition: UploadSessionDefinition;
  enabled: boolean;
  userId?: number;
  limiter: ExtractionUploadLimiter;
  isJobActionPending: (id: string) => boolean;
  isJobAssignedElsewhere: (jobId: string, sessionId: string) => boolean;
  publish: PublishSession;
}) {
  const controller = useExtractionUploadSession({
    sessionId: definition.id,
    enabled,
    storageKey: uploadSessionStorageKey(userId, definition.id),
    primary: definition.id === PRIMARY_UPLOAD_SESSION,
    limiter,
    isJobActionPending,
    isJobAssignedElsewhere,
    initialModelId: definition.initialModelId,
    initialTolerance: definition.initialTolerance,
  });
  useEffect(() => { publish(definition.id, controller); }, [controller, definition.id, publish]);
  useEffect(() => () => publish(definition.id, null), [definition.id, publish]);
  return null;
});

function updateResumeJob(jobId?: string) {
  if (window.location.pathname !== "/dashboard") return;
  const url = new URL(window.location.href);
  if (!url.searchParams.has("resumeJob")) return;
  if (jobId) url.searchParams.set("resumeJob", jobId);
  else url.searchParams.delete("resumeJob");
  window.history.replaceState(null, "", url.pathname + url.search + url.hash);
}

/** Keeps every session mounted independently of the selected route or composer. */
export function ExtractionUploadRuntime({
  children, enabled, userId, render,
}: {
  children: ReactNode;
  enabled: boolean;
  userId?: number;
  render: (value: ExtractionUploadState, children: ReactNode) => ReactNode;
}) {
  const [saved, setSaved] = useState<SavedUploadSessions | null>(null);
  const definitions = useRef<SavedUploadSessions | null>(null);
  const registry = useRef(new Map<string, ExtractionUploadSessionController>());
  const [controllers, setControllers] = useState<Record<string, ExtractionUploadSessionController>>({});
  const [visibleSessionId, setVisibleSessionId] = useState(PRIMARY_UPLOAD_SESSION);
  const [limiter] = useState(() => new ExtractionUploadLimiter(3));
  const mounted = useRef(true);
  const restoringJobs = useRef(new Map<string, string>());
  const metadataKey = uploadSessionsStorageKey(userId);

  useEffect(() => {
    mounted.current = true;
    let initial = readUploadSessions(sessionStorage.getItem(metadataKey));
    const requestedId = window.location.pathname === "/dashboard"
      ? new URLSearchParams(window.location.search).get("resumeJob") : null;
    if (requestedId) {
      let owner = findUploadSessionForJob(initial.sessions, requestedId,
        (id) => sessionStorage.getItem(uploadSessionStorageKey(userId, id)), () => undefined);
      if (!owner) {
        const primaryKey = uploadSessionStorageKey(userId, PRIMARY_UPLOAD_SESSION);
        if (!sessionStorage.getItem(primaryKey)) owner = PRIMARY_UPLOAD_SESSION;
        else {
          const definition = createUploadSession();
          initial = { ...initial, sessions: [...initial.sessions, definition] };
          owner = definition.id;
        }
        sessionStorage.setItem(uploadSessionStorageKey(userId, owner), requestedId);
      }
      initial = { ...initial, activeSessionId: owner };
    }
    definitions.current = initial;
    sessionStorage.setItem(metadataKey, JSON.stringify(initial));
    setSaved(initial);
    return () => { mounted.current = false; };
  }, [metadataKey, userId]);

  const commit = useCallback((value: SavedUploadSessions) => {
    if (!mounted.current) return;
    definitions.current = value;
    sessionStorage.setItem(metadataKey, JSON.stringify(value));
    setSaved(value);
  }, [metadataKey]);

  const syncJob = useCallback((job: OutlineJobDetail) => {
    if (!mounted.current) return;
    registry.current.forEach((controller) => controller.syncJob(job));
  }, []);
  const jobActions = useOutlineJobActions(syncJob);

  const publish = useCallback<PublishSession>((id, controller) => {
    if (!controller) {
      registry.current.delete(id);
      return;
    }
    registry.current.set(id, controller);
    setControllers((current) => ({ ...current, [id]: controller }));
    if (definitions.current?.activeSessionId === id) setVisibleSessionId(id);
  }, []);

  const isJobAssignedElsewhere = useCallback((jobId: string, sessionId: string) => {
    const owner = findUploadSessionForJob(definitions.current?.sessions ?? [], jobId,
      (id) => sessionStorage.getItem(uploadSessionStorageKey(userId, id)),
      (id) => registry.current.get(id)?.job?.id);
    return Boolean(owner && owner !== sessionId);
  }, [userId]);

  const selectSession = useCallback((id: string) => {
    const current = definitions.current;
    if (!current?.sessions.some((session) => session.id === id)) return;
    const savedJob = sessionStorage.getItem(uploadSessionStorageKey(userId, id));
    updateResumeJob(registry.current.get(id)?.job?.id ??
      (savedJob && savedJob !== NEW_EXTRACTION_SELECTION ? savedJob : undefined));
    commit({ ...current, activeSessionId: id });
    if (registry.current.has(id)) setVisibleSessionId(id);
  }, [commit, userId]);

  const newSession = useCallback(() => {
    const current = definitions.current;
    if (!current || !mounted.current) return "";
    const active = registry.current.get(current.activeSessionId);
    const empty = current.sessions.find(({ id }) => canReuseEmptyUploadSession(
      sessionStorage.getItem(uploadSessionStorageKey(userId, id)), registry.current.get(id),
    ));
    if (empty) {
      const controller = registry.current.get(empty.id);
      controller?.reset();
      sessionStorage.setItem(uploadSessionStorageKey(userId, empty.id), NEW_EXTRACTION_SELECTION);
      if (active && controller && empty.id !== current.activeSessionId) {
        controller.setModelId(active.modelId);
        controller.setTolerance(active.tolerance);
      }
      selectSession(empty.id);
      return empty.id;
    }
    const definition = createUploadSession(active?.modelId, active?.tolerance);
    sessionStorage.setItem(uploadSessionStorageKey(userId, definition.id), NEW_EXTRACTION_SELECTION);
    updateResumeJob();
    commit({ sessions: [...current.sessions, definition], activeSessionId: definition.id });
    return definition.id;
  }, [commit, selectSession, userId]);

  const restoreJob = useCallback(async (requestedId?: string) => {
    const current = definitions.current;
    if (!current || !mounted.current || !enabled) return;
    if (!requestedId) {
      await registry.current.get(current.activeSessionId)?.restoreJob();
      return;
    }
    let owner = restoringJobs.current.get(requestedId) ?? findUploadSessionForJob(
      current.sessions, requestedId,
      (id) => sessionStorage.getItem(uploadSessionStorageKey(userId, id)),
      (id) => registry.current.get(id)?.job?.id,
    );
    if (!owner) {
      const active = registry.current.get(current.activeSessionId);
      const definition = createUploadSession(active?.modelId, active?.tolerance);
      owner = definition.id;
      // Declare ownership before a host can auto-discover or restore this job.
      sessionStorage.setItem(uploadSessionStorageKey(userId, owner), requestedId);
      commit({ sessions: [...current.sessions, definition], activeSessionId: owner });
    } else selectSession(owner);
    const controller = registry.current.get(owner);
    if (restoringJobs.current.has(requestedId) || controller?.busy || controller?.restoring) return;
    if (controller?.job?.id === requestedId) return;
    if (!controller) {
      // Its host restores the saved ownership itself on mount.
      return;
    }
    restoringJobs.current.set(requestedId, owner);
    try { await controller.restoreJob(requestedId); }
    finally { restoringJobs.current.delete(requestedId); }
  }, [commit, enabled, selectSession, userId]);

  const forgetProject = useCallback((projectId: number) => {
    if (!mounted.current) return;
    registry.current.forEach((controller) => controller.forgetProject(projectId));
  }, []);

  const active = saved ? controllers[visibleSessionId] : undefined;
  const activeJobId = active?.job?.id;
  const activeReady = Boolean(active && !active.restoring);
  useEffect(() => {
    if (activeReady && (activeJobId || sessionStorage.getItem(
      uploadSessionStorageKey(userId, visibleSessionId),
    ) === NEW_EXTRACTION_SELECTION)) updateResumeJob(activeJobId);
  }, [activeJobId, activeReady, visibleSessionId, userId]);

  const sessions = (saved?.sessions ?? []).map((definition): ExtractionUploadSessionSummary => {
    const value = controllers[definition.id];
    return {
      id: definition.id,
      title: value?.title ?? "",
      job: value?.job ?? null,
      busy: value?.busy ?? false,
      queued: value?.queued ?? false,
      readingFolder: value?.readingFolder ?? false,
      restoring: value?.restoring ?? false,
      percent: value?.percent ?? 0,
      status: value?.status ?? "",
      error: value?.error ?? null,
      videoCount: value?.videos.length ?? 0,
      projectId: value?.projectId ?? null,
    };
  });
  const value: ExtractionUploadState | undefined = active && saved ? {
    ...active,
    jobActions,
    sessions,
    activeSessionId: visibleSessionId,
    selectSession,
    newSession,
    reset: () => { newSession(); },
    restoreJob,
    syncJob,
    forgetProject,
    uploadingProjectIds: [...new Set(sessions.filter((session) => session.busy)
      .flatMap((session) => session.projectId === null ? [] : [session.projectId]))],
    hasUploads: sessions.some((session) => session.busy || session.readingFolder),
  } : undefined;

  return <>
    {saved?.sessions.map((definition) => <SessionHost key={definition.id}
      definition={definition} enabled={enabled} userId={userId} limiter={limiter}
      isJobActionPending={jobActions.isPending} isJobAssignedElsewhere={isJobAssignedElsewhere} publish={publish} />)}
    {value ? render(value, children) : null}
  </>;
}
