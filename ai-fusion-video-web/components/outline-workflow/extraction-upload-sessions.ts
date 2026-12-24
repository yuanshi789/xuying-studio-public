export const PRIMARY_UPLOAD_SESSION = "primary";
export const NEW_EXTRACTION_SELECTION = "new-extraction";

export interface UploadSessionDefinition {
  id: string;
  initialModelId: number | null;
  initialTolerance: string;
}

export interface SavedUploadSessions {
  sessions: UploadSessionDefinition[];
  activeSessionId: string;
}

export function uploadSessionStorageKey(userId: number | undefined, id: string) {
  const primary = `fusion-outline-upload:${userId ?? "anonymous"}`;
  return id === PRIMARY_UPLOAD_SESSION ? primary : `${primary}:session:${id}`;
}

export function uploadSessionsStorageKey(userId: number | undefined) {
  return `fusion-outline-upload-sessions:${userId ?? "anonymous"}`;
}

export function createUploadSession(
  initialModelId: number | null = null,
  initialTolerance = "10",
): UploadSessionDefinition {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  const token = Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  return { id: `session-${token}`, initialModelId, initialTolerance };
}

export function readUploadSessions(raw: string | null): SavedUploadSessions {
  const primary: UploadSessionDefinition = {
    id: PRIMARY_UPLOAD_SESSION, initialModelId: null, initialTolerance: "10",
  };
  const result: SavedUploadSessions = { sessions: [primary], activeSessionId: primary.id };
  if (!raw) return result;
  try {
    const saved = JSON.parse(raw) as Record<string, unknown>;
    if (!saved || !Array.isArray(saved.sessions)) return result;
    const seen = new Set<string>();
    const sessions: UploadSessionDefinition[] = [];
    for (const entry of saved.sessions) {
      if (!entry || typeof entry !== "object") continue;
      const { id, initialModelId, initialTolerance } = entry;
      if (typeof id !== "string" || !/^(primary|session-[a-f0-9-]{8,64})$/.test(id) || seen.has(id))
        continue;
      seen.add(id);
      sessions.push({
        id,
        initialModelId: Number.isInteger(initialModelId) && initialModelId > 0 ? initialModelId : null,
        initialTolerance: typeof initialTolerance === "string" && /^(?:\d|[1-9]\d)$/.test(initialTolerance)
          ? initialTolerance : "10",
      });
    }
    if (!seen.has(primary.id)) sessions.unshift(primary);
    return {
      sessions,
      activeSessionId: typeof saved.activeSessionId === "string" && sessions.some(({ id }) => id === saved.activeSessionId)
        ? saved.activeSessionId : primary.id,
    };
  } catch {
    return result;
  }
}

/** Saved ownership is available before a host has finished fetching its job. */
export function findUploadSessionForJob(
  definitions: readonly UploadSessionDefinition[],
  jobId: string,
  readSavedJob: (sessionId: string) => string | null,
  readCurrentJob: (sessionId: string) => string | undefined,
) {
  return definitions.find(({ id }) => readCurrentJob(id) === jobId || readSavedJob(id) === jobId)?.id;
}

/** A failed restore still owns a saved job, even before its controller has a job. */
export function canReuseEmptyUploadSession(
  savedSelection: string | null,
  session?: {
    job: object | null;
    busy: boolean;
    readingFolder: boolean;
    restoring: boolean;
    videos: readonly unknown[];
    title: string;
    projectId: number | null;
  },
) {
  if (savedSelection && savedSelection !== NEW_EXTRACTION_SELECTION) return false;
  if (!session) return savedSelection === NEW_EXTRACTION_SELECTION;
  return !session.job && !session.busy && !session.readingFolder && !session.restoring &&
    session.videos.length === 0 && !session.title.trim() && session.projectId === null;
}
