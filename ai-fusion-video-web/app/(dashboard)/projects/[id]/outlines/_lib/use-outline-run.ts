"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  cancelPipeline,
  pipelineStream,
  reconnectPipelineStream,
  type AiChatReq,
  type AiChatStreamEvent,
} from "@/lib/api/ai-pipeline";
import type { OutlineHistoryMetadata } from "./outline-model";
import { createOutlineHistoryPayload } from "./outline-history-payload";

export interface OutlineRunRequest {
  request: AiChatReq;
  metadata: OutlineHistoryMetadata;
}
interface OutlineRunState {
  active: boolean;
  text: string;
  error: string | null;
  runId: string | null;
  conversationId: string | null;
  metadata: OutlineHistoryMetadata | null;
  disconnected: boolean;
  status: string;
}
const INITIAL: OutlineRunState = {
  active: false,
  text: "",
  error: null,
  runId: null,
  conversationId: null,
  metadata: null,
  disconnected: false,
  status: "",
};

export function useOutlineRun() {
  const [state, setState] = useState<OutlineRunState>(INITIAL);
  const stateRef = useRef(state);
  const abortRef = useRef<AbortController | null>(null);
  const sequenceRef = useRef(0);
  const liveRef = useRef(true);
  const update = useCallback((change: Partial<OutlineRunState>) => {
    stateRef.current = { ...stateRef.current, ...change };
    if (liveRef.current) setState(stateRef.current);
  }, []);

  useEffect(() => {
    liveRef.current = true;
    return () => {
      liveRef.current = false;
      abortRef.current?.abort();
    };
  }, []);

  const connect = useCallback(
    (
      input?: OutlineRunRequest,
    ): Promise<{ text: string; metadata: OutlineHistoryMetadata }> => {
      if (stateRef.current.active)
        return Promise.reject(new Error("上一项任务尚未结束"));
      const resumeId = stateRef.current.runId;
      const metadata = input?.metadata ?? stateRef.current.metadata;
      if (!metadata || (!input && !resumeId))
        return Promise.reject(new Error("没有可恢复的任务"));
      const historyPayload = input
        ? createOutlineHistoryPayload(input.request.message ?? "", metadata)
        : undefined;
      if (input) {
        sequenceRef.current = 0;
        stateRef.current = { ...INITIAL, metadata };
      }
      update({
        active: true,
        error: null,
        disconnected: false,
        status: input ? "正在分析" : "正在恢复连接",
      });
      return new Promise((resolve, reject) => {
        let settled = false;
        const fail = (error: Error, disconnected = false) => {
          if (settled) return;
          settled = true;
          update({
            active: false,
            error: error.message,
            disconnected,
            status: disconnected ? "连接中断，任务可能仍在运行" : "任务未完成",
          });
          reject(error);
        };
        const callbacks = {
          onEvent(event: AiChatStreamEvent) {
            if (event.sequence <= sequenceRef.current) return;
            sequenceRef.current = event.sequence;
            update({
              runId: event.runId,
              conversationId:
                event.conversationId ?? stateRef.current.conversationId,
            });
            if (event.parentToolCallId) return;
            if (event.outputType === "REASONING")
              update({ status: "正在分析材料" });
            if (event.outputType === "CONTENT" && event.content)
              update({
                text: stateRef.current.text + event.content,
                status: "正在整理结果",
              });
            if (event.outputType === "DONE" && !settled) {
              settled = true;
              update({ active: false, status: "生成完成" });
              resolve({ text: stateRef.current.text, metadata });
            }
            if (event.outputType === "ERROR")
              fail(new Error(event.error || event.content || "模型处理失败"));
            if (event.outputType === "CANCELLED")
              fail(new Error("任务已停止，之前的结果仍已保留"));
          },
          onError: (error: Error) => fail(error, !!stateRef.current.runId),
        };
        abortRef.current = input
          ? pipelineStream(
              {
                ...input.request,
                ...historyPayload,
              },
              callbacks,
            )
          : reconnectPipelineStream(resumeId!, sequenceRef.current, callbacks);
      });
    },
    [update],
  );

  const cancel = useCallback(async () => {
    const runId = stateRef.current.runId;
    if (!runId) throw new Error("任务尚未返回运行编号，请稍候停止");
    await cancelPipeline({ runId });
    update({ status: "正在停止" });
  }, [update]);

  return { state, execute: connect, cancel };
}
