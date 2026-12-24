import type { OutlineExportSheet, OutlineWorkbook } from "@/lib/api/outline";
import type { OutlineVideoEvidenceContext } from "./outline-video-evidence";

export type OutlineMode = "extract" | "replace";
export type OutlinePhase =
  | "evidence"
  | "original"
  | "mapping"
  | "replacement"
  | "consolidation";
export interface OutlineEpisode {
  episode: number;
  summary: string;
  synopsis: string;
  content: string;
}
export interface OutlineEvent {
  id: number;
  event: string;
  episodes: string;
  characters: string;
  description: string;
  result: string;
}
export interface OutlineCharacter {
  id: number;
  name: string;
  identity: string;
  traits: string;
  arc: string;
  outcome: string;
}
export interface OutlineResult {
  kind: "original" | "replacement";
  title: string;
  episodes: OutlineEpisode[];
  events: OutlineEvent[];
  characters: OutlineCharacter[];
  notes: string[];
}
export interface OutlineMapping {
  sheetName: string;
  rowNumber: number;
  episodes: number[];
  reason: string;
}
export interface MappingResult {
  kind: "mapping";
  mappings: OutlineMapping[];
  notes: string[];
}
export interface OutlineRules {
  summary: number;
  synopsis: number;
  content: number;
  tolerance: number;
}
export interface OutlineHistoryMetadata {
  version: 1;
  workflow: "video-outline";
  mode: OutlineMode;
  phase: OutlinePhase;
  episode?: number;
  videoEvidence?: OutlineVideoEvidenceContext;
  projectId: number;
  rules: OutlineRules;
  source?: OutlineResult;
  sourceUrl?: string;
  templateUrl: string;
  mappings?: OutlineMapping[];
  materials: Array<{ name: string; url: string }>;
}

export const DEFAULT_OUTLINE_RULES: OutlineRules = {
  summary: 50,
  synopsis: 200,
  content: 500,
  tolerance: 10,
};
export const OUTLINE_SHEETS = ["原文大纲", "核心事件", "核心人物"] as const;
const EPISODE_KEYS = ["summary", "synopsis", "content"] as const;
const EVENT_KEYS = [
  "event",
  "episodes",
  "characters",
  "description",
  "result",
] as const;
const CHARACTER_KEYS = [
  "name",
  "identity",
  "traits",
  "arc",
  "outcome",
] as const;

function record(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new Error(`${label}必须是对象`);
  return value as Record<string, unknown>;
}
function string(value: unknown, label: string): string {
  if (typeof value !== "string") throw new Error(`${label}必须是文本`);
  return value;
}
function positiveInteger(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 1)
    throw new Error(`${label}必须是正整数`);
  return value;
}
function array(value: unknown, label: string): unknown[] {
  if (!Array.isArray(value)) throw new Error(`${label}必须是数组`);
  return value;
}
function unique(values: number[], label: string) {
  if (new Set(values).size !== values.length)
    throw new Error(`${label}包含重复编号`);
}

export function parseOutlineResult(
  text: string,
  expectedKind: "original" | "replacement",
): OutlineResult {
  let decoded: unknown;
  try {
    decoded = JSON.parse(text);
  } catch {
    throw new Error(
      "模型未返回合法 JSON，请补充要求后重新生成；原始回复已保留。",
    );
  }
  const data = record(decoded, "大纲结果");
  if (data.kind !== expectedKind)
    throw new Error("模型返回的大纲类型与本次操作不符");
  const episodes = array(data.episodes, "剧集").map((value) => {
    const row = record(value, "剧集行");
    return {
      episode: positiveInteger(row.episode, "集数"),
      summary: string(row.summary, "剧情简介"),
      synopsis: string(row.synopsis, "剧情梗概"),
      content: string(row.content, "本集内容"),
    };
  });
  if (!episodes.length)
    throw new Error("大纲未包含剧集，请检查视频和集数说明后重试");
  unique(
    episodes.map((row) => row.episode),
    "大纲",
  );
  const events = array(data.events, "核心事件").map((value) => {
    const row = record(value, "核心事件行");
    return {
      id: positiveInteger(row.id, "事件序号"),
      event: string(row.event, "核心事件"),
      episodes: string(row.episodes, "涉及集数"),
      characters: string(row.characters, "关键人物"),
      description: string(row.description, "事件概述"),
      result: string(row.result, "推动作用 / 结果"),
    };
  });
  const characters = array(data.characters, "核心人物").map((value) => {
    const row = record(value, "核心人物行");
    return {
      id: positiveInteger(row.id, "人物序号"),
      name: string(row.name, "人物"),
      identity: string(row.identity, "身份 / 关系"),
      traits: string(row.traits, "人物特征"),
      arc: string(row.arc, "人物弧光"),
      outcome: string(row.outcome, "最终状态"),
    };
  });
  unique(
    events.map((row) => row.id),
    "核心事件",
  );
  unique(
    characters.map((row) => row.id),
    "核心人物",
  );
  return {
    kind: expectedKind,
    title: string(data.title, "标题"),
    episodes,
    events,
    characters,
    notes: array(data.notes, "备注").map((note) => string(note, "备注")),
  };
}

export function parseMappingResult(
  text: string,
  source: OutlineResult,
  workbook: OutlineWorkbook,
): MappingResult {
  let decoded: unknown;
  try {
    decoded = JSON.parse(text);
  } catch {
    throw new Error("映射建议不是合法 JSON，请重新生成或手动添加映射");
  }
  const data = record(decoded, "映射建议");
  if (data.kind !== "mapping") throw new Error("模型未返回映射建议");
  const mappings = array(data.mappings, "映射").map((value) => {
    const row = record(value, "映射行");
    return {
      sheetName: string(row.sheetName, "工作表"),
      rowNumber: positiveInteger(row.rowNumber, "行号"),
      episodes: array(row.episodes, "对应集数").map((episode) =>
        positiveInteger(episode, "对应集数"),
      ),
      reason: string(row.reason, "依据"),
    };
  });
  validateMappings(mappings, source, workbook, false);
  return {
    kind: "mapping",
    mappings,
    notes: array(data.notes, "备注").map((note) => string(note, "备注")),
  };
}

export function validateMappings(
  mappings: OutlineMapping[],
  source: OutlineResult,
  workbook: OutlineWorkbook,
  requireEpisodes = true,
) {
  if (!mappings.length) throw new Error("请先添加或生成替换映射");
  const ids = new Set(source.episodes.map((row) => row.episode));
  const seen = new Set<string>();
  for (const mapping of mappings) {
    const key = `${mapping.sheetName}:${mapping.rowNumber}`;
    if (seen.has(key)) throw new Error(`替换表 ${key} 重复映射`);
    seen.add(key);
    const row = workbook.sheets
      .find((sheet) => sheet.name === mapping.sheetName)
      ?.rows.find((item) => item.rowNumber === mapping.rowNumber);
    if (!row || !row.cells.some((cell) => cell.trim()))
      throw new Error(`替换表 ${key} 不存在或为空行`);
    unique(mapping.episodes, "对应集数");
    if (mapping.episodes.some((episode) => !ids.has(episode)))
      throw new Error(`${key} 包含原文中不存在的集数`);
    if (requireEpisodes && !mapping.episodes.length)
      throw new Error(`${key} 尚未指定集数；如不采用该规则，请移除这项映射`);
  }
}

export function allowedEpisodes(mappings: OutlineMapping[]): number[] {
  return [...new Set(mappings.flatMap((mapping) => mapping.episodes))].sort(
    (a, b) => a - b,
  );
}

export function validateReplacement(
  source: OutlineResult,
  result: OutlineResult,
  mappings: OutlineMapping[],
) {
  const allowed = new Set(allowedEpisodes(mappings));
  const sourceIds = new Set(source.episodes.map((row) => row.episode));
  if (
    !allowed.size ||
    result.episodes.length !== allowed.size ||
    result.episodes.some(
      (row) => !allowed.has(row.episode) || !sourceIds.has(row.episode),
    )
  ) {
    throw new Error(
      "替换结果的集数与已确认映射不一致，请重新生成；只能包含本次替换涉及的全部剧集",
    );
  }
}

export function consolidateOutline(
  text: string,
  source: OutlineResult,
): OutlineResult {
  let decoded: unknown;
  try {
    decoded = JSON.parse(text);
  } catch {
    throw new Error(
      "整合结果不是合法 JSON；已提取的逐集大纲仍已保留，可重新整合",
    );
  }
  const data = record(decoded, "整合结果");
  if (data.kind !== "consolidation")
    throw new Error("模型未返回核心事件和人物整合结果");
  const result = parseOutlineResult(
    JSON.stringify({ ...data, kind: "original", episodes: source.episodes }),
    "original",
  );
  result.notes = [...new Set([...source.notes, ...result.notes])];
  return result;
}

export function mergeEpisodeResults(results: OutlineResult[]): OutlineResult {
  if (!results.length) throw new Error("尚无逐集提取结果");
  const episodes = results
    .flatMap((result) => result.episodes)
    .sort((a, b) => a.episode - b.episode);
  unique(
    episodes.map((row) => row.episode),
    "提取结果",
  );
  return {
    kind: "original",
    title: results[0].title,
    episodes,
    events: results
      .flatMap((result) => result.events)
      .map((row, index) => ({ ...row, id: index + 1 })),
    characters: results
      .flatMap((result) => result.characters)
      .map((row, index) => ({ ...row, id: index + 1 })),
    notes: [...new Set(results.flatMap((result) => result.notes))],
  };
}

export function countOutlineWords(value: string): number {
  return (value.match(/[\p{L}\p{N}]/gu) ?? []).length;
}

export function wordCountIssues(
  result: OutlineResult,
  rules: OutlineRules,
  selectedEpisodes?: number[],
): string[] {
  if (
    [rules.summary, rules.synopsis, rules.content].some(
      (value) => !Number.isSafeInteger(value) || value < 1 || value > 10000,
    )
  )
    return ["字数目标必须为 1–10000 的整数"];
  if (
    !Number.isSafeInteger(rules.tolerance) ||
    rules.tolerance < 0 ||
    rules.tolerance > 99
  )
    return ["字数浮动比例必须为 0–99 的整数"];
  const labels = { summary: "简介", synopsis: "梗概", content: "本集内容" };
  const selected = selectedEpisodes ? new Set(selectedEpisodes) : null;
  return result.episodes
    .filter((row) => !selected || selected.has(row.episode))
    .flatMap((row) =>
      EPISODE_KEYS.flatMap((key) => {
        const count = countOutlineWords(row[key]),
          min = Math.ceil((rules[key] * (100 - rules.tolerance)) / 100),
          max = Math.floor((rules[key] * (100 + rules.tolerance)) / 100);
        return count < min || count > max
          ? [
              `第 ${row.episode} 集${labels[key]} ${count} 字，目标 ${min}–${max} 字`,
            ]
          : [];
      }),
    );
}

function requireSheet(
  workbook: OutlineWorkbook,
  name: string,
  columns: number,
) {
  const sheet = workbook.sheets.find((item) => item.name === name);
  if (!sheet)
    throw new Error(
      `Excel 缺少“${name}”工作表，请使用原文大纲 / 核心事件 / 核心人物模板`,
    );
  const headers = sheet.rows.find((row) => row.rowNumber === 2)?.cells;
  if (
    !headers ||
    headers.length < columns ||
    headers
      .slice(name === "原文大纲" ? 1 : 0, columns)
      .some((cell) => !cell.trim())
  ) {
    throw new Error(`“${name}”第 2 行必须含有完整的 ${columns} 列模板表头`);
  }
  return sheet;
}

export function validateTemplate(workbook: OutlineWorkbook) {
  requireSheet(workbook, "原文大纲", 4);
  requireSheet(workbook, "核心事件", 6);
  requireSheet(workbook, "核心人物", 6);
}

export function sourceFromWorkbook(workbook: OutlineWorkbook): OutlineResult {
  validateTemplate(workbook);
  const notes: string[] = [];
  const dataRows = (name: string, columns: number) =>
    requireSheet(workbook, name, columns)
      .rows.filter((row) => {
        if (row.rowNumber < 3 || !row.cells.some((cell) => cell.trim()))
          return false;
        const nonempty = [
          ...new Set(row.cells.map((cell) => cell.trim()).filter(Boolean)),
        ];
        if (nonempty.length === 1 && /^资料来源[：:]/u.test(nonempty[0])) {
          notes.push(`${name}：${nonempty[0]}`);
          return false;
        }
        return true;
      })
      .map((row) => {
        if (row.cells.length < columns)
          throw new Error(
            `“${name}”第 ${row.rowNumber} 行缺列，请补齐后重新上传`,
          );
        return row.cells;
      });
  const readNumber = (value: string, label: string) => {
    const match = value.trim().match(/^(?:第\s*)?([1-9]\d*)(?:\s*集)?$/u);
    if (!match)
      throw new Error(
        `${label}“${value}”格式无效，请使用正整数（集数也可写“第1集”）`,
      );
    return Number(match[1]);
  };
  const title =
    requireSheet(workbook, "原文大纲", 4).rows.find(
      (row) => row.rowNumber === 1,
    )?.cells[0] ?? "";
  const episodes = dataRows("原文大纲", 4).map((cells) => ({
    episode: readNumber(cells[0], "集数"),
    summary: cells[1],
    synopsis: cells[2],
    content: cells[3],
  }));
  const events = dataRows("核心事件", 6).map((cells) => ({
    id: readNumber(cells[0], "事件序号"),
    ...Object.fromEntries(
      EVENT_KEYS.map((key, index) => [key, cells[index + 1]]),
    ),
  }));
  const characters = dataRows("核心人物", 6).map((cells) => ({
    id: readNumber(cells[0], "人物序号"),
    ...Object.fromEntries(
      CHARACTER_KEYS.map((key, index) => [key, cells[index + 1]]),
    ),
  }));
  return parseOutlineResult(
    JSON.stringify({
      kind: "original",
      title,
      episodes,
      events,
      characters,
      notes,
    }),
    "original",
  );
}

export function exportSheets(
  result: OutlineResult,
  selectedEpisodes?: number[],
): OutlineExportSheet[] {
  const selected = selectedEpisodes ? new Set(selectedEpisodes) : null;
  const episodes = result.episodes.filter(
    (row) => !selected || selected.has(row.episode),
  );
  if (!episodes.length) throw new Error("没有可导出的剧集");
  const title = result.title
    .trim()
    .replace(/(?:原文大纲|核心事件|核心人物)$/u, "")
    .trim()
    .replace(/^《(.*)》$/u, "$1")
    .trim();
  if (title.length > 194)
    throw new Error("大纲标题过长，请将剧名限制在 194 字符以内");
  const sheetTitle = (name: string) =>
    title ? `《${title}》${name}` : undefined;
  return [
    {
      sheetName: "原文大纲",
      title: sheetTitle("原文大纲"),
      startRow: 3,
      rows: episodes.map((row) => [
        `第${row.episode}集`,
        row.summary,
        row.synopsis,
        row.content,
      ]),
    },
    {
      sheetName: "核心事件",
      title: sheetTitle("核心事件"),
      startRow: 3,
      rows: result.events.map((row) => [
        String(row.id),
        ...EVENT_KEYS.map((key) => row[key]),
      ]),
    },
    {
      sheetName: "核心人物",
      title: sheetTitle("核心人物"),
      startRow: 3,
      rows: result.characters.map((row) => [
        String(row.id),
        ...CHARACTER_KEYS.map((key) => row[key]),
      ]),
    },
  ];
}

export function parseEpisodeInput(text: string): number[] {
  if (!text.trim()) return [];
  const result = text.split(/[,，\s]+/u).map((token) => {
    if (!/^[1-9]\d*$/u.test(token))
      throw new Error("集数请用逗号分隔的正整数，例如 1, 3, 5");
    return Number(token);
  });
  unique(result, "集数");
  return result;
}
