/** File discovery only: selecting a folder never uploads or renames its files. */
export interface OutlineSourceFile {
  file: File;
  relativePath: string;
}

export type OutlineFileSelection = File | OutlineSourceFile;

export interface OutlineVideoFile {
  id: string;
  file: File;
  relativePath: string;
  suggestedEpisode: number | null;
}

const SUPPORTED_EXTENSIONS = new Set(["mp4", "mov", "webm", "mpeg"]);
const VIDEO_EXTENSIONS = new Set([
  ...SUPPORTED_EXTENSIONS,
  "mkv",
  "avi",
  "flv",
  "wmv",
  "m4v",
  "mpg",
  "ts",
]);
const NON_VIDEO_EXTENSIONS = new Set([
  "jpg",
  "jpeg",
  "png",
  "gif",
  "webp",
  "bmp",
  "svg",
  "tif",
  "tiff",
  "heic",
  "heif",
  "avif",
  "ico",
  "pdf",
  "doc",
  "docx",
  "xls",
  "xlsx",
  "csv",
  "ppt",
  "pptx",
  "txt",
  "md",
  "rtf",
  "odt",
  "ods",
  "odp",
  "srt",
  "ass",
  "ssa",
  "vtt",
  "lrc",
  "nfo",
  "json",
  "xml",
  "yaml",
  "yml",
  "log",
]);
const sorter = new Intl.Collator("zh-CN", {
  numeric: true,
  sensitivity: "base",
});

/** Known unrelated files can be skipped without asking the browser to read them. */
export function isIgnoredOutlinePath(
  relativePath: string,
  isDirectory = false,
): boolean {
  if (relativePath.split("/").some((part) => part.startsWith("."))) return true;
  const name = relativePath.split("/").pop() ?? "";
  const extension = name.toLowerCase().split(".").pop() ?? "";
  return !isDirectory && NON_VIDEO_EXTENSIONS.has(extension);
}

function positiveInteger(value: string): number | null {
  const number = Number(value);
  return Number.isSafeInteger(number) && number > 0 ? number : null;
}

function chineseNumber(value: string): number | null {
  const digits: Record<string, number> = {
    零: 0,
    〇: 0,
    一: 1,
    二: 2,
    两: 2,
    三: 3,
    四: 4,
    五: 5,
    六: 6,
    七: 7,
    八: 8,
    九: 9,
  };
  const units: Record<string, number> = { 十: 10, 百: 100, 千: 1000 };
  if ([...value].every((character) => character in digits)) {
    return positiveInteger(
      [...value].map((character) => digits[character]).join(""),
    );
  }
  let total = 0;
  let current = 0;
  let previousUnit = Infinity;
  for (const character of value) {
    if (character in digits) {
      current = digits[character];
    } else if (character in units && units[character] < previousUnit) {
      previousUnit = units[character];
      total += (current || 1) * previousUnit;
      current = 0;
    } else {
      return null;
    }
  }
  return positiveInteger(String(total + current));
}

/** Ambiguous numbers (years/resolutions/event numbers) do not become episode IDs. */
export function suggestEpisodeNumber(fileName: string): number | null {
  const stem = fileName.replace(/\.[^.]+$/, "").trim();
  const explicit = [
    ...stem.matchAll(/第\s*([0-9零〇一二两三四五六七八九十百千]+)\s*集/gu),
  ];
  if (explicit.length > 0) {
    if (explicit.length !== 1) return null;
    const value = explicit[0][1];
    return /^\d+$/.test(value) ? positiveInteger(value) : chineseNumber(value);
  }
  const seasonEpisode = stem.match(/(?:^|[\s._-])S\d+E(\d+)(?=$|[\s._-])/i);
  if (seasonEpisode) return positiveInteger(seasonEpisode[1]);
  const namedEpisode = stem.match(
    /(?:^|[\s._-])(?:EP?|Episode)\s*(\d+)(?=$|[\s._-])/i,
  );
  if (namedEpisode) return positiveInteger(namedEpisode[1]);
  if (/^\d{1,3}$/.test(stem)) return positiveInteger(stem);
  const leading = stem.match(/^(\d{1,3})[\s._-]+[^\d]/);
  if (leading) return positiveInteger(leading[1]);
  const trailing = stem.match(/[^\d][\s._-]+(\d{1,3})$/);
  return trailing ? positiveInteger(trailing[1]) : null;
}

export function buildVideoInventory(files: readonly OutlineFileSelection[]): {
  videos: OutlineVideoFile[];
  ignoredFiles: string[];
  unsupportedVideoFiles: string[];
} {
  const videos: OutlineVideoFile[] = [];
  const ignoredFiles: string[] = [];
  const unsupportedVideoFiles: string[] = [];
  files.forEach((selection, index) => {
    const file = "file" in selection ? selection.file : selection;
    const relativePath =
      "file" in selection
        ? selection.relativePath
        : file.webkitRelativePath || file.name;
    const extension = file.name.toLowerCase().split(".").pop() ?? "";
    if (isIgnoredOutlinePath(relativePath)) {
      ignoredFiles.push(relativePath);
    } else if (SUPPORTED_EXTENSIONS.has(extension)) {
      videos.push({
        id: `${index}:${relativePath}`,
        file,
        relativePath,
        suggestedEpisode: suggestEpisodeNumber(file.name),
      });
    } else if (
      VIDEO_EXTENSIONS.has(extension) ||
      file.type.startsWith("video/")
    ) {
      unsupportedVideoFiles.push(relativePath);
    } else {
      ignoredFiles.push(relativePath);
    }
  });
  videos.sort((left, right) =>
    sorter.compare(left.relativePath, right.relativePath),
  );
  return { videos, ignoredFiles, unsupportedVideoFiles };
}

export function inspectEpisodeAssignments(
  entries: readonly { id: string; episode: number | null }[],
): {
  invalidIds: string[];
  duplicateEpisodes: number[];
  missingRanges: Array<{ start: number; end: number }>;
} {
  const invalidIds: string[] = [];
  const counts = new Map<number, number>();
  for (const entry of entries) {
    if (
      entry.episode === null ||
      !Number.isSafeInteger(entry.episode) ||
      entry.episode <= 0
    ) {
      invalidIds.push(entry.id);
    } else {
      counts.set(entry.episode, (counts.get(entry.episode) ?? 0) + 1);
    }
  }
  const sorted = [...counts.keys()].sort((a, b) => a - b);
  const missingRanges: Array<{ start: number; end: number }> = [];
  for (let index = 1; index < sorted.length; index++) {
    if (sorted[index] > sorted[index - 1] + 1)
      missingRanges.push({
        start: sorted[index - 1] + 1,
        end: sorted[index] - 1,
      });
  }
  return {
    invalidIds,
    duplicateEpisodes: sorted.filter((episode) => counts.get(episode)! > 1),
    missingRanges,
  };
}
