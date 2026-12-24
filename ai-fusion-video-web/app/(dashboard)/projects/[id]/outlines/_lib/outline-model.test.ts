import assert from "node:assert/strict";
import test from "node:test";
import type { OutlineWorkbook } from "@/lib/api/outline";
import {
  allowedEpisodes,
  consolidateOutline,
  countOutlineWords,
  exportSheets,
  mergeEpisodeResults,
  parseMappingResult,
  parseOutlineResult,
  sourceFromWorkbook,
  validateMappings,
  validateReplacement,
  wordCountIssues,
  type OutlineResult,
} from "./outline-model";

function original(episode = 1): OutlineResult {
  return {
    kind: "original",
    title: "测试原文",
    episodes: [
      {
        episode,
        summary: "原文简介",
        synopsis: "原文梗概",
        content: "原文本集内容",
      },
    ],
    events: [
      {
        id: 1,
        event: "事件",
        episodes: `第${episode}集`,
        characters: "甲",
        description: "发生的事情",
        result: "事件结果",
      },
    ],
    characters: [
      {
        id: 1,
        name: "甲",
        identity: "主角",
        traits: "勇敢",
        arc: "解决困难",
        outcome: "达成目的",
      },
    ],
    notes: [],
  };
}

function workbook(): OutlineWorkbook {
  return {
    fileName: "原稿.xlsx",
    sourceUrl: "/media/original.xlsx",
    sheets: [
      {
        name: "原文大纲",
        rows: [
          { rowNumber: 1, cells: ["《测试》原文大纲"] },
          { rowNumber: 2, cells: ["", "剧情简介", "剧情梗概", "本集内容"] },
          { rowNumber: 3, cells: ["第1集", "简介", "梗概", "内容"] },
          {
            rowNumber: 4,
            cells: [
              "资料来源：原视频",
              "资料来源：原视频",
              "资料来源：原视频",
              "资料来源：原视频",
            ],
          },
        ],
        mergedRegions: [],
      },
      {
        name: "核心事件",
        rows: [
          {
            rowNumber: 2,
            cells: [
              "序号",
              "核心事件",
              "涉及集数",
              "关键人物",
              "事件概述",
              "结果",
            ],
          },
          { rowNumber: 3, cells: ["1", "事件", "第1集", "甲", "过程", "结果"] },
          { rowNumber: 4, cells: ["资料来源：原视频"] },
        ],
        mergedRegions: [],
      },
      {
        name: "核心人物",
        rows: [
          {
            rowNumber: 2,
            cells: ["序号", "人物", "身份", "人物特征", "人物弧光", "最终状态"],
          },
          {
            rowNumber: 3,
            cells: ["1", "甲", "主角", "勇敢", "解决困难", "达成目的"],
          },
        ],
        mergedRegions: [],
      },
    ],
  };
}

test("standalone source import reads all three sheets and preserves explicit source notes", () => {
  const value = workbook();
  const untouched = structuredClone(value);
  const source = sourceFromWorkbook(value);
  assert.equal(source.episodes[0].episode, 1);
  assert.equal(source.events[0].event, "事件");
  assert.equal(source.characters[0].name, "甲");
  assert.deepEqual(source.notes, [
    "原文大纲：资料来源：原视频",
    "核心事件：资料来源：原视频",
  ]);
  assert.deepEqual(value, untouched);
});

test("source import rejects missing sheets, missing columns and unknown rows instead of losing data", () => {
  const missingSheet = workbook();
  missingSheet.sheets.pop();
  assert.throws(() => sourceFromWorkbook(missingSheet), /核心人物/);
  const missingColumn = workbook();
  missingColumn.sheets[0].rows[2].cells.pop();
  assert.throws(() => sourceFromWorkbook(missingColumn), /缺列/);
  const unknownRow = workbook();
  unknownRow.sheets[0].rows[3].cells = ["待确认剧情", "", "", ""];
  assert.throws(() => sourceFromWorkbook(unknownRow), /格式无效/);
});

test("model output must match the strict JSON contract and cannot silently drop duplicate episodes", () => {
  const source = original();
  assert.deepEqual(
    parseOutlineResult(JSON.stringify(source), "original"),
    source,
  );
  assert.throws(
    () =>
      parseOutlineResult(
        `\`\`\`json\n${JSON.stringify(source)}\n\`\`\``,
        "original",
      ),
    /合法 JSON/,
  );
  assert.throws(
    () =>
      parseOutlineResult(
        JSON.stringify({
          ...source,
          episodes: [...source.episodes, ...source.episodes],
        }),
        "original",
      ),
    /重复编号/,
  );
  assert.throws(
    () =>
      parseOutlineResult(
        JSON.stringify({ ...source, characters: undefined }),
        "original",
      ),
    /核心人物/,
  );
});

test("replacement contains exactly confirmed episodes and never mutates the original", () => {
  const source = mergeEpisodeResults([original(1), original(2), original(3)]);
  const snapshot = structuredClone(source);
  const mappings = [
    {
      sheetName: "替换",
      rowNumber: 12,
      episodes: [2],
      reason: "事件对应第2集",
    },
  ];
  const result: OutlineResult = { ...original(2), kind: "replacement" };
  validateReplacement(source, result, mappings);
  assert.throws(
    () =>
      validateReplacement(
        source,
        { ...result, episodes: source.episodes },
        mappings,
      ),
    /集数与已确认映射/,
  );
  assert.throws(
    () =>
      validateReplacement(
        source,
        { ...result, episodes: original(1).episodes },
        mappings,
      ),
    /集数与已确认映射/,
  );
  assert.deepEqual(source, snapshot);
  assert.deepEqual(
    allowedEpisodes([
      ...mappings,
      { ...mappings[0], rowNumber: 13, episodes: [2, 3] },
    ]),
    [2, 3],
  );
});

test("mapping refers to existing spreadsheet coordinates and must be resolved before generation", () => {
  const source = original();
  const value = workbook();
  const mapping = {
    sheetName: "核心事件",
    rowNumber: 3,
    episodes: [1],
    reason: "首集",
  };
  validateMappings([mapping], source, value);
  assert.throws(
    () => validateMappings([{ ...mapping, rowNumber: 50 }], source, value),
    /不存在/,
  );
  assert.throws(
    () => validateMappings([{ ...mapping, episodes: [2] }], source, value),
    /不存在的集数/,
  );
  assert.throws(
    () => validateMappings([mapping, mapping], source, value),
    /重复映射/,
  );
  const pending = parseMappingResult(
    JSON.stringify({
      kind: "mapping",
      mappings: [{ ...mapping, episodes: [] }],
      notes: ["待核对"],
    }),
    source,
    value,
  );
  assert.throws(
    () => validateMappings(pending.mappings, source, value),
    /尚未指定/,
  );
});

test("word counts exclude punctuation and use exact inclusive tolerance boundaries", () => {
  assert.equal(countOutlineWords("中文 A1， \n𝟘!"), 5);
  const result = original();
  result.episodes[0] = {
    episode: 1,
    summary: "甲".repeat(50),
    synopsis: "甲".repeat(226),
    content: "甲".repeat(500),
  };
  assert.deepEqual(
    wordCountIssues(result, {
      summary: 50,
      synopsis: 200,
      content: 500,
      tolerance: 13,
    }),
    [],
  );
  result.episodes[0].content = "甲".repeat(410);
  result.episodes[0].synopsis = "甲".repeat(200);
  assert.deepEqual(
    wordCountIssues(result, {
      summary: 50,
      synopsis: 200,
      content: 500,
      tolerance: 18,
    }),
    [],
  );
  result.episodes[0].content = "甲".repeat(409);
  assert.equal(
    wordCountIssues(result, {
      summary: 50,
      synopsis: 200,
      content: 500,
      tolerance: 18,
    }).length,
    1,
  );
});

test("consolidation keeps every extracted episode verbatim and exports the actual three-sheet layout", () => {
  const combined = mergeEpisodeResults([original(2), original(1)]);
  combined.notes = ["源视频没有音轨，仅按采样画面整理"];
  assert.deepEqual(
    combined.episodes.map((row) => row.episode),
    [1, 2],
  );
  assert.throws(
    () => mergeEpisodeResults([original(1), original(1)]),
    /重复编号/,
  );
  const result = consolidateOutline(
    JSON.stringify({
      kind: "consolidation",
      title: "完成",
      events: [],
      characters: [],
      notes: [],
    }),
    combined,
  );
  assert.deepEqual(result.episodes, combined.episodes);
  assert.deepEqual(result.notes, combined.notes);
  const sheets = exportSheets(result, [2]);
  assert.deepEqual(
    sheets.map((sheet) => [sheet.sheetName, sheet.startRow]),
    [
      ["原文大纲", 3],
      ["核心事件", 3],
      ["核心人物", 3],
    ],
  );
  assert.equal(sheets[0].rows.length, 1);
  assert.equal(sheets[0].rows[0][0], "第2集");
  assert.equal(sheets[0].rows[0].length, 4);
  assert.equal(sheets[0].title, "《完成》原文大纲");
  assert.equal(
    exportSheets({ ...result, title: "《原有标题》原文大纲" })[1].title,
    "《原有标题》核心事件",
  );
  assert.deepEqual(sheets[1].rows, []);
});
