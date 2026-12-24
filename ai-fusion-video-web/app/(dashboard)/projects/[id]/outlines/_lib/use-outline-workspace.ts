"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { aiModelApi, type AiModel } from "@/lib/api/ai-model";
import { http } from "@/lib/api/client";
import { outlineApi } from "@/lib/api/outline";
import { outlineDownloadName } from "@/lib/outline-download";
import { toastApiError } from "@/lib/api/toast-api-error";
import {
  buildVideoInventory,
  inspectEpisodeAssignments,
} from "@/lib/outline-video-files";
import { resolveEventEpisodes } from "@/lib/outline-episode-references";
import type { AiMultimodalInput } from "@/lib/api/ai-assistant";
import type { OutlineMaterial } from "../_components/outline-inputs";
import type { VideoSelection } from "../_components/outline-video-list";
import type { MappingDraft } from "../_components/outline-mappings";
import {
  allowedEpisodes,
  consolidateOutline,
  DEFAULT_OUTLINE_RULES,
  exportSheets,
  mergeEpisodeResults,
  parseEpisodeInput,
  parseMappingResult,
  parseOutlineResult,
  sourceFromWorkbook,
  validateMappings,
  validateReplacement,
  validateTemplate,
  wordCountIssues,
  type OutlineHistoryMetadata,
  type OutlineMapping,
  type OutlineMode,
  type OutlinePhase,
  type OutlineResult,
} from "./outline-model";
import {
  consolidationPrompt,
  extractionPrompt,
  mappingPrompt,
  replacementPrompt,
} from "./outline-prompts";
import { useOutlineRun } from "./use-outline-run";
import { extractVideoEpisode } from "./extract-video-episode";
import {
  selectedVideoResults,
  videoCompletionKey,
  videoMatchesCompletion,
} from "./outline-video-completion";
import {
  parseVideoEvidence,
  type OutlineVideoEvidenceCache,
  type OutlineVideoEvidenceContext,
} from "./outline-video-evidence";
import {
  availableOutlineModels,
  OUTLINE_MODEL_CONFIG_KEYS,
  resolveOutlineDefaultModel,
} from "./outline-model-selection";

export function useOutlineWorkspace(
  projectId: number,
  projectName: string,
  mode: OutlineMode,
) {
  const [models, setModels] = useState<AiModel[]>([]);
  const [modelId, setModelId] = useState<number | null>(null);
  const [template, setTemplate] = useState<OutlineMaterial | null>(null);
  const [sourceMaterial, setSourceMaterial] = useState<OutlineMaterial | null>(
    null,
  );
  const [sourceUrl, setSourceUrl] = useState<string | undefined>();
  const [replacements, setReplacements] = useState<OutlineMaterial | null>(
    null,
  );
  const [source, setSource] = useState<OutlineResult | null>(null);
  const [result, setResult] = useState<OutlineResult | null>(null);
  const [rules, setRules] = useState(DEFAULT_OUTLINE_RULES);
  const [instructions, setInstructions] = useState("");
  const [videos, setVideos] = useState<VideoSelection[]>([]);
  const [folderNotice, setFolderNotice] = useState("");
  const [mappings, setMappings] = useState<MappingDraft[]>([]);
  const [acceptedMappings, setAcceptedMappings] = useState<OutlineMapping[]>(
    [],
  );
  const [loading, setLoading] = useState<string | null>("template");
  const [queueRunning, setQueueRunning] = useState(false);
  const [partial, setPartial] = useState<OutlineResult[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const [preparationStatus, setPreparationStatus] = useState("");
  const [preparedEvidence, setPreparedEvidence] =
    useState<OutlineVideoEvidenceContext | null>(null);
  const evidenceCacheRef = useRef(new Map<string, OutlineVideoEvidenceCache>());
  const completedVideoRef = useRef(new Map<string, OutlineResult>());
  const preparationAbortRef = useRef<AbortController | null>(null);
  const suggestMappingsRef = useRef<() => Promise<void>>(async () => {});
  // A replacement workbook starts the fully automatic mapping -> generation
  // pipeline.  Keep this as an explicit one-shot flag so restoring an old
  // result does not unexpectedly start a new job.
  const replacementAutoPendingRef = useRef(false);
  const stopRef = useRef(false);
  const run = useOutlineRun();
  const busy =
    loading !== null ||
    queueRunning ||
    run.state.active ||
    run.state.disconnected;
  const report = useCallback((cause: unknown) => {
    const message = cause instanceof Error ? cause.message : "操作失败";
    setError(message);
    toastApiError(cause, message);
  }, []);

  useEffect(() => {
    let disposed = false;
    Promise.allSettled([
      aiModelApi.listByType(1),
      http.get<never, string | null>(
        `/api/system/config/${OUTLINE_MODEL_CONFIG_KEYS[mode]}`,
      ),
    ])
      .then(([modelsResponse, defaultResponse]) => {
        if (disposed) return;
        setModelId(null);
        if (modelsResponse.status === "rejected") {
          setModels([]);
          throw modelsResponse.reason;
        }
        const available = availableOutlineModels(modelsResponse.value, mode);
        setModels(available);
        if (defaultResponse.status === "rejected") {
          throw new Error("默认模型配置读取失败，请手动选择模型");
        }
        setModelId(
          resolveOutlineDefaultModel(mode, defaultResponse.value, available),
        );
      })
      .catch((cause) => {
        if (!disposed) report(cause);
      });
    const loadTemplate = async () => {
      try {
        const response = await fetch("/templates/outline-template.xlsx");
        if (!response.ok)
          throw new Error("默认模板读取失败，请重新选择 Excel 模板");
        const file = new File(
          [await response.blob()],
          "大纲_核心事件_核心人物模板.xlsx",
          {
            type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          },
        );
        const workbook = await outlineApi.importWorkbook(
          file,
          projectId,
          "template",
        );
        validateTemplate(workbook);
        if (!disposed) setTemplate({ file, workbook });
      } catch (cause) {
        if (!disposed) report(cause);
      } finally {
        if (!disposed) setLoading(null);
      }
    };
    void loadTemplate();
    return () => {
      disposed = true;
      stopRef.current = true;
      preparationAbortRef.current?.abort();
    };
  }, [mode, projectId, report]);

  const importMaterial = async (
    file: File,
    purpose: "template" | "source" | "replacements",
  ) => {
    setLoading(purpose);
    setError(null);
    try {
      const workbook = await outlineApi.importWorkbook(
        file,
        projectId,
        purpose,
      );
      if (purpose === "template") {
        validateTemplate(workbook);
        setTemplate({ file, workbook });
      }
      if (purpose === "source") {
        const parsed = sourceFromWorkbook(workbook);
        setSourceMaterial({ file, workbook });
        setSourceUrl(workbook.sourceUrl);
        setSource(parsed);
        setResult(null);
        setAcceptedMappings([]);
        setMappings([]);
      }
      if (purpose === "replacements") {
        setReplacements({ file, workbook });
        setMappings([]);
        setResult(null);
        replacementAutoPendingRef.current = true;
      }
    } catch (cause) {
      report(cause);
    } finally {
      setLoading(null);
    }
  };

  const chooseVideos = (files: File[]) => {
    const inventory = buildVideoInventory(files);
    setVideos(
      inventory.videos.map((video) => ({
        video,
        episode: video.suggestedEpisode,
        selected: true,
        status: "pending",
      })),
    );
    setPartial([]);
    evidenceCacheRef.current.clear();
    completedVideoRef.current.clear();
    setPreparedEvidence(null);
    setResult(null);
    setError(null);
    setFolderNotice(
      `已读取 ${inventory.videos.length} 个支持的视频。忽略 ${inventory.ignoredFiles.length} 个非视频文件。${inventory.unsupportedVideoFiles.length ? `以下 ${inventory.unsupportedVideoFiles.length} 个视频格式暂不支持，未加入队列：${inventory.unsupportedVideoFiles.join("、")}` : ""}`,
    );
  };

  const checkReady = () => {
    if (!template) throw new Error("请先载入模板");
    if (!modelId) throw new Error("请先选择分析模型");
    for (const field of ["summary", "synopsis", "content"] as const) {
      if (
        !Number.isSafeInteger(rules[field]) ||
        rules[field] < 1 ||
        rules[field] > 10000
      )
        throw new Error("三层字数目标必须为 1–10000 的整数");
    }
    if (
      !Number.isSafeInteger(rules.tolerance) ||
      rules.tolerance < 0 ||
      rules.tolerance > 99
    )
      throw new Error("字数浮动比例必须为 0–99 的整数");
    if (run.state.disconnected)
      throw new Error("上一项任务连接中断，请先恢复连接后再发起新任务");
  };

  const metadata = (
    phase: OutlinePhase,
    sourceValue?: OutlineResult,
    mappingValue?: OutlineMapping[],
  ): OutlineHistoryMetadata => ({
    version: 1,
    workflow: "video-outline",
    mode,
    phase,
    projectId,
    rules,
    source: sourceValue,
    sourceUrl,
    templateUrl: template!.workbook.sourceUrl,
    mappings: mappingValue,
    materials: [template, sourceMaterial, replacements]
      .filter((item): item is OutlineMaterial => !!item)
      .map((item) => ({
        name: item.workbook.fileName,
        url: item.workbook.sourceUrl,
      })),
  });

  const execute = async (
    phase: OutlinePhase,
    message: string,
    sourceValue?: OutlineResult,
    mappingValue?: OutlineMapping[],
    multimodalInputs?: AiMultimodalInput[],
    title?: string,
    expectedEpisode?: number,
    videoEvidence?: OutlineVideoEvidenceContext,
  ) => {
    const response = await run.execute({
      request: {
        agentType: "video_outline",
        enabledSkills: [
          "video-outline-workflow",
          mode === "extract" ? "video-outline-extract" : "video-outline-replace",
        ],
        toolExecutionMode: "DEFAULT",
        category: `outline-${mode}`,
        projectId,
        modelId: modelId!,
        message,
        multimodalInputs,
        title: `${projectName} · ${title ?? { evidence: "画面证据", original: "原文提取", mapping: "替换映射", replacement: "替换大纲", consolidation: "原文全集整合" }[phase]}`,
      },
      metadata: {
        ...metadata(phase, sourceValue, mappingValue),
        episode: expectedEpisode,
        videoEvidence,
        materials: [
          ...metadata(phase, sourceValue, mappingValue).materials,
          ...(multimodalInputs ?? [])
            .filter((input) => input.resourceUrl)
            .map((input) => ({ name: input.name, url: input.resourceUrl! })),
        ],
      },
    });
    setRevision((value) => value + 1);
    return response.text;
  };

  const checkEvents = (value: OutlineResult) => {
    value.events.forEach((event) =>
      resolveEventEpisodes(
        event.episodes,
        value.episodes.map((row) => row.episode),
      ),
    );
    return value;
  };

  const integrate = async (items: OutlineResult[]) => {
    setPreparationStatus("正在整合已完成剧集的核心事件与人物");
    const combined = mergeEpisodeResults(items);
    const text = await execute(
      "consolidation",
      consolidationPrompt(),
      combined,
    );
    setResult(consolidateOutline(text, combined));
  };

  const extract = async () => {
    setError(null);
    try {
      checkReady();
      const selected = videos.filter((row) => row.selected);
      const finished = selectedVideoResults(
        videos,
        modelId!,
        completedVideoRef.current,
      );
      setPartial(finished);
      if (!selected.length) throw new Error("请选择要提取的视频");
      const assignment = inspectEpisodeAssignments(
        selected.map((row) => ({ id: row.video.id, episode: row.episode })),
      );
      if (assignment.invalidIds.length || assignment.duplicateEpisodes.length)
        throw new Error("请先填好集号并解决重复集号，再开始提取");
      if (selected.some((row) => row.video.file.size > 100 * 1024 * 1024))
        throw new Error(
          "选中的视频包含超过 100 MB 的文件，请先分段或压缩该视频后重新选择",
        );
      setQueueRunning(true);
      stopRef.current = false;
      const preparationAbort = new AbortController();
      preparationAbortRef.current = preparationAbort;
      setResult(null);
      for (const item of [...selected].sort(
        (a, b) => a.episode! - b.episode!,
      )) {
        if (stopRef.current) break;
        if (
          completedVideoRef.current.has(
            videoCompletionKey(modelId!, item.episode!, item.video.id),
          )
        )
          continue;
        setVideos((current) =>
          current.map((row) =>
            row.video.id === item.video.id
              ? { ...row, status: "running" }
              : row,
          ),
        );
        try {
          const cacheKey = videoCompletionKey(
            modelId!,
            item.episode!,
            item.video.id,
          );
          const videoEvidence = await extractVideoEpisode({
            cache: evidenceCacheRef.current,
            cacheKey,
            file: item.video.file,
            projectId,
            episode: item.episode!,
            signal: preparationAbort.signal,
            stopped: () => stopRef.current,
            onProgress: setPreparationStatus,
            onPrepared: setPreparedEvidence,
            prepareVideo: outlineApi.prepareVideo,
            executeEvidence: (prompt, context, inputs) =>
              execute(
                "evidence",
                prompt,
                undefined,
                undefined,
                inputs,
                `第${item.episode}集 画面证据${context.chunkIndex}/${context.chunkCount}`,
                item.episode!,
                context,
              ),
          });
          if (stopRef.current) {
            setVideos((current) =>
              current.map((row) =>
                row.video.id === item.video.id
                  ? { ...row, status: "pending" }
                  : row,
              ),
            );
            break;
          }
          const text = await execute(
            "original",
            extractionPrompt(
              item.episode!,
              item.video.relativePath,
              template!.workbook,
              rules,
              instructions,
            ),
            undefined,
            undefined,
            undefined,
            `原文提取 第${item.episode}集`,
            item.episode!,
            videoEvidence,
          );
          const parsed = checkEvents(parseOutlineResult(text, "original"));
          setPreparedEvidence(videoEvidence);
          parsed.notes = [
            ...new Set([...parsed.notes, ...videoEvidence.warnings]),
          ];
          if (
            parsed.episodes.length !== 1 ||
            parsed.episodes[0].episode !== item.episode
          )
            throw new Error(`第 ${item.episode} 集提取结果集号不一致`);
          const previous = finished.findIndex(
            (value) => value.episodes[0]?.episode === item.episode,
          );
          if (previous >= 0) finished[previous] = parsed;
          else finished.push(parsed);
          completedVideoRef.current.set(cacheKey, parsed);
          evidenceCacheRef.current.delete(cacheKey);
          setPartial([...finished]);
          setVideos((current) =>
            current.map((row) =>
              row.video.id === item.video.id ? { ...row, status: "done" } : row,
            ),
          );
        } catch (cause) {
          setVideos((current) =>
            current.map((row) =>
              row.video.id === item.video.id
                ? { ...row, status: "error" }
                : row,
            ),
          );
          throw cause;
        }
      }
      if (!stopRef.current && finished.length)
        await integrate(
          finished.filter((value) =>
            selected.some((row) => row.episode === value.episodes[0]?.episode),
          ),
        );
    } catch (cause) {
      report(cause);
    } finally {
      setQueueRunning(false);
      setPreparationStatus("");
      preparationAbortRef.current = null;
    }
  };

  const consolidate = async () => {
    setError(null);
    try {
      checkReady();
      setQueueRunning(true);
      const selectedResults = selectedVideoResults(
        videos,
        modelId!,
        completedVideoRef.current,
      );
      setPartial(selectedResults);
      await integrate(selectedResults);
    } catch (cause) {
      report(cause);
    } finally {
      setQueueRunning(false);
      setPreparationStatus("");
    }
  };

  const suggestMappings = async () => {
    setError(null);
    try {
      checkReady();
      if (!source || !replacements) throw new Error("请先上传原文大纲和替换表");
      setResult(null);
      setAcceptedMappings([]);
      const text = await execute(
        "mapping",
        mappingPrompt(replacements.workbook, instructions),
        source,
      );
      const mapped = parseMappingResult(text, source, replacements.workbook);
      setMappings(
        mapped.mappings.map((row) => ({
          ...row,
          episodeText: row.episodes.join(", "),
        })),
      );
      if (mapped.notes.length) toast.info(mapped.notes.join("；"));
      // The mapping response is already parsed and validated by the client;
      // submit it directly so the user never has to acknowledge an internal
      // intermediate mapping screen.
      await runReplacement(mapped.mappings);
    } catch (cause) {
      report(cause);
    }
  };
  suggestMappingsRef.current = suggestMappings;

  const runReplacement = async (resolved: OutlineMapping[]) => {
    checkReady();
    if (!source || !replacements) throw new Error("请先上传原文大纲和替换表");
    validateMappings(resolved, source, replacements.workbook);
    const text = await execute(
      "replacement",
      replacementPrompt(replacements.workbook, resolved, rules, instructions),
      source,
      resolved,
    );
    const parsed = parseOutlineResult(text, "replacement");
    validateReplacement(source, parsed, resolved);
    setAcceptedMappings(resolved);
    setResult(parsed);
  };

  const replace = async () => {
    setError(null);
    try {
      const resolved = mappings.map(({ episodeText, ...row }) => ({
        ...row,
        episodes: parseEpisodeInput(episodeText),
      }));
      await runReplacement(resolved);
    } catch (cause) {
      report(cause);
    }
  };

  useEffect(() => {
    if (
      mode !== "replace" ||
      !replacementAutoPendingRef.current ||
      !source ||
      !replacements ||
      !template ||
      !modelId ||
      loading !== null ||
      queueRunning ||
      run.state.active ||
      run.state.disconnected
    )
      return;
    replacementAutoPendingRef.current = false;
    void suggestMappingsRef.current();
  }, [
    loading,
    mode,
    modelId,
    queueRunning,
    replacements,
    run.state.active,
    run.state.disconnected,
    source,
    template,
  ]);

  const loadHistory = (text: string, data: OutlineHistoryMetadata) => {
    setError(null);
    setRules(data.rules);
    if (data.mode !== mode || data.projectId !== projectId)
      throw new Error("记录不属于当前项目");
    if (data.source) {
      setSourceMaterial(null);
      setSourceUrl(data.sourceUrl);
    }
    if (data.phase === "evidence") {
      if (!data.videoEvidence || !data.episode)
        throw new Error("画面证据缺少来源信息");
      const evidence = parseVideoEvidence(
        text,
        data.episode,
        data.videoEvidence,
      );
      setPreparedEvidence({ ...data.videoEvidence, evidence: [evidence] });
      toast.info("已载入中间画面证据；完整大纲请载入对应的原文提取结果");
    } else if (data.phase === "mapping") {
      if (!replacements || !data.source)
        throw new Error("请先上传该历史对应的替换表，再载入映射建议");
      const mapped = parseMappingResult(
        text,
        data.source,
        replacements.workbook,
      );
      setSource(data.source);
      setMappings(
        mapped.mappings.map((row) => ({
          ...row,
          episodeText: row.episodes.join(", "),
        })),
      );
    } else if (data.phase === "consolidation") {
      if (!data.source) throw new Error("整合记录缺少逐集原稿");
      setResult(consolidateOutline(text, data.source));
    } else {
      const parsed = parseOutlineResult(text, data.phase);
      if (data.phase === "replacement") {
        if (!data.source || !data.mappings)
          throw new Error("替换记录缺少原稿和确认范围");
        validateReplacement(data.source, parsed, data.mappings);
        setSource(data.source);
        setAcceptedMappings(data.mappings);
      }
      setResult(parsed);
    }
  };

  const exportResult = async () => {
    try {
      if (!result || !template) throw new Error("请先载入大纲和模板");
      const issues = wordCountIssues(result, rules);
      if (issues.length)
        throw new Error("请先修订正文或调整字数要求，解决字数检查问题");
      checkEvents(result);
      if (result.kind === "replacement") {
        if (!source) throw new Error("替换结果缺少原稿依据");
        validateReplacement(source, result, acceptedMappings);
      }
      const blob = await outlineApi.exportWorkbook(
        template.file,
        projectId,
        exportSheets(
          result,
          result.kind === "replacement"
            ? allowedEpisodes(acceptedMappings)
            : undefined,
        ),
      );
      const url = URL.createObjectURL(blob),
        anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = outlineDownloadName(projectName);
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast.success("Excel 已导出");
    } catch (cause) {
      report(cause);
    }
  };

  const cancel = async () => {
    stopRef.current = true;
    preparationAbortRef.current?.abort();
    try {
      if (run.state.active) await run.cancel();
    } catch (cause) {
      report(cause);
    }
  };
  const reconnect = async () => {
    try {
      const response = await run.execute();
      if (response.metadata.phase === "evidence") {
        const context = response.metadata.videoEvidence;
        const episode = response.metadata.episode;
        if (!context || !episode) throw new Error("恢复的画面证据缺少来源信息");
        const evidence = parseVideoEvidence(response.text, episode, context);
        const cached = evidenceCacheRef.current.get(context.cacheKey);
        if (!cached)
          throw new Error("视频材料已离开当前页面，请重新选择该视频再提取");
        cached.completed.set(evidence.chunkIndex, evidence);
        setPreparedEvidence({ ...context, evidence: [evidence] });
        setError(null);
        toast.success(
          `第 ${episode} 集画面证据已恢复，点击继续提取即可接着处理`,
        );
      } else if (response.metadata.phase === "original") {
        const parsed = checkEvents(
          parseOutlineResult(response.text, "original"),
        );
        if (parsed.episodes.length !== 1)
          throw new Error("恢复的逐集结果包含多个剧集，请核对历史");
        const episode = parsed.episodes[0].episode;
        if (episode !== response.metadata.episode)
          throw new Error("恢复的结果集号与请求不符，请重新提取该集");
        const context = response.metadata.videoEvidence;
        if (
          !context ||
          !modelId ||
          !videos.some((row) =>
            videoMatchesCompletion(row, modelId, context.cacheKey),
          )
        )
          throw new Error(
            "恢复结果的源视频与当前选择不匹配，请重新选择对应源视频",
          );
        parsed.notes = [...new Set([...parsed.notes, ...context.warnings])];
        completedVideoRef.current.set(context.cacheKey, parsed);
        setPartial(
          selectedVideoResults(videos, modelId, completedVideoRef.current),
        );
        setVideos((current) =>
          current.map((row) =>
            videoMatchesCompletion(row, modelId, context.cacheKey)
              ? { ...row, status: "done" }
              : row,
          ),
        );
        setError(null);
        toast.success(`第 ${episode} 集已恢复，可以继续未完成的剧集或整合结果`);
      } else {
        loadHistory(response.text, response.metadata);
      }
      setRevision((value) => value + 1);
    } catch (cause) {
      report(cause);
    }
  };

  return {
    models,
    modelId,
    setModelId,
    template,
    sourceMaterial,
    replacements,
    source,
    result,
    setResult,
    rules,
    setRules,
    instructions,
    setInstructions,
    videos,
    setVideos: (value: VideoSelection[]) => {
      setVideos(value);
      if (modelId)
        setPartial(
          selectedVideoResults(value, modelId, completedVideoRef.current),
        );
    },
    chooseVideos,
    folderNotice,
    mappings,
    setMappings: (value: MappingDraft[]) => {
      setMappings(value);
      setResult(null);
      setAcceptedMappings([]);
    },
    importMaterial,
    loading,
    busy,
    partial,
    error,
    revision,
    preparedEvidence,
    run: {
      ...run.state,
      active: run.state.active || queueRunning,
      status: preparationStatus || run.state.status,
    },
    extract,
    consolidate,
    suggestMappings,
    replace,
    loadHistory,
    exportResult,
    cancel,
    reconnect,
  };
}
