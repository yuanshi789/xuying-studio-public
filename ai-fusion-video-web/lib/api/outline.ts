import { API_BASE_URL, http } from "./client";
import { authenticatedFetch } from "./ai-assistant";
import { readApiResponseError } from "./api-error";

export interface OutlineWorkbook {
  fileName: string;
  sourceUrl: string;
  sheets: Array<{
    name: string;
    rows: Array<{ rowNumber: number; cells: string[] }>;
    mergedRegions: Array<{
      firstRow: number;
      lastRow: number;
      firstColumn: number;
      lastColumn: number;
    }>;
  }>;
}

export interface OutlineExportSheet {
  sheetName: string;
  startRow: number;
  rows: string[][];
  title?: string;
}

export interface OutlineTranscriptSegment {
  start: number;
  end: number;
  text: string;
}

export interface OutlineVideoFrame {
  timestampSeconds: number;
  resourceUrl: string;
  mimeType: string;
  data: string;
  size: number;
}

export interface PreparedOutlineVideo {
  fileName: string;
  sourceUrl: string;
  audioUrl: string | null;
  transcriptUrl: string | null;
  durationSeconds: number;
  sampleIntervalSeconds: number;
  hasAudio: boolean;
  language: string | null;
  transcript: string;
  segments: OutlineTranscriptSegment[];
  chunks: Array<{
    index: number;
    startSeconds: number;
    endSeconds: number;
    frames: OutlineVideoFrame[];
    segments: OutlineTranscriptSegment[];
  }>;
  warnings: string[];
}

export const outlineApi = {
  prepareVideo(
    file: File,
    projectId: number,
    signal?: AbortSignal,
  ): Promise<PreparedOutlineVideo> {
    const form = new FormData();
    form.append("file", file);
    form.append("projectId", String(projectId));
    return http.post("/api/outline/prepare-video", form, {
      timeout: 1200000,
      signal,
    });
  },
  importWorkbook(
    file: File,
    projectId: number,
    purpose: "template" | "source" | "replacements",
  ): Promise<OutlineWorkbook> {
    const form = new FormData();
    form.append("file", file);
    form.append("projectId", String(projectId));
    form.append("purpose", purpose);
    return http.post("/api/outline/import", form, { timeout: 120000 });
  },

  async exportWorkbook(
    template: File,
    projectId: number,
    sheets: OutlineExportSheet[],
  ): Promise<Blob> {
    const form = new FormData();
    form.append("template", template);
    form.append("projectId", String(projectId));
    form.append(
      "request",
      new Blob([JSON.stringify({ sheets })], { type: "application/json" }),
    );
    const response = await authenticatedFetch(
      `${API_BASE_URL}/api/outline/export`,
      {
        method: "POST",
        body: form,
      },
    );
    if (!response.ok) throw new Error(await readApiResponseError(response));
    if (
      !response.headers
        .get("content-type")
        ?.includes(
          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    ) {
      throw new Error(await readApiResponseError(response));
    }
    return response.blob();
  },
};
