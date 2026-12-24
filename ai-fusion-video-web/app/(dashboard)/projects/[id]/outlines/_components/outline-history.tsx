"use client";

import { useCallback, useEffect, useState } from "react";
import { History, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  listConversations,
  listMessages,
  type AgentConversation,
} from "@/lib/api/ai-assistant";
import { getPipelineStatus } from "@/lib/api/ai-pipeline";
import { toastApiError } from "@/lib/api/toast-api-error";
import type {
  OutlineHistoryMetadata,
  OutlineMode,
} from "../_lib/outline-model";
import { readOutlineHistoryMetadata } from "../_lib/outline-history-payload";

interface OutlineHistoryProps {
  mode: OutlineMode;
  projectId: number;
  revision: number;
  disabled: boolean;
  onLoad: (text: string, metadata: OutlineHistoryMetadata) => void;
}

export function OutlineHistory({
  mode,
  projectId,
  revision,
  disabled,
  onLoad,
}: OutlineHistoryProps) {
  const [items, setItems] = useState<AgentConversation[]>([]);
  const [loading, setLoading] = useState(false);
  const [page, setPage] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const refresh = useCallback(
    async (pageNo = 1) => {
      setLoading(true);
      try {
        const result = await listConversations({
          pageNo,
          pageSize: 30,
          category: `outline-${mode}`,
        });
        const current = result.list.filter(
          (item) => item.projectId === projectId,
        );
        setItems((previous) =>
          pageNo === 1 ? current : [...previous, ...current],
        );
        setPage(pageNo);
        setHasMore(pageNo * 30 < result.total);
      } catch (error) {
        toastApiError(error, "加载大纲历史失败");
      } finally {
        setLoading(false);
      }
    },
    [mode, projectId],
  );
  useEffect(() => {
    void refresh();
  }, [refresh, revision]);

  const load = async (conversation: AgentConversation) => {
    setLoading(true);
    try {
      const status = await getPipelineStatus({
        conversationId: conversation.conversationId,
      });
      if (status.status !== "COMPLETED")
        throw new Error(
          "这项任务尚未成功完成，请等待完成；失败或停止的回复不能作为正式大纲载入",
        );
      const messages = await listMessages(conversation.conversationId);
      const input = messages.find(
        (message) => message.role === "user" && message.referencesJson,
      );
      if (!input?.referencesJson) throw new Error("历史记录缺少大纲材料信息");
      const metadata = readOutlineHistoryMetadata(
        input.content,
        input.referencesJson,
        { projectId, mode },
      );
      const text = messages
        .filter((message) => message.role === "assistant" && message.content)
        .map((message) => message.content)
        .join("");
      onLoad(text, metadata);
    } catch (error) {
      toastApiError(error, "载入历史失败");
    } finally {
      setLoading(false);
    }
  };

  return (
    <details className="border-t border-border/30 py-5" open>
      <summary className="cursor-pointer text-sm font-medium">
        <History className="mr-2 inline size-4" />
        {mode === "extract" ? "原文提取" : "替换大纲"}历史
        <span className="ml-2 font-normal text-muted-foreground">{items.length} 条记录</span>
      </summary>
      <div className="mt-4 space-y-2">
        {items.length === 0 && (
          <p className="text-xs text-muted-foreground">
            暂无历史稿件。
          </p>
        )}
        {items.map((item) => (
          <div
            key={item.conversationId}
            className="flex items-center justify-between gap-3 border-t border-border/20 py-3 first:border-0"
          >
            <div className="min-w-0">
              <p className="truncate text-sm font-medium">{item.title}</p>
              <p className="text-xs text-muted-foreground">
                {item.lastMessageTime
                  ? new Date(item.lastMessageTime).toLocaleString("zh-CN")
                  : ""}
              </p>
            </div>
            <Button
              variant="ghost"
              disabled={disabled || loading}
              onClick={() => void load(item)}
            >
              载入
            </Button>
          </div>
        ))}
        <div className="flex gap-2">
          <Button
            variant="outline"
            disabled={disabled || loading}
            onClick={() => void refresh()}
          >
            {loading && <Loader2 className="animate-spin motion-reduce:animate-none" />}刷新
          </Button>
          {hasMore && (
            <Button
              variant="ghost"
              disabled={loading || disabled}
              onClick={() => void refresh(page + 1)}
            >
              加载更多
            </Button>
          )}
        </div>
      </div>
    </details>
  );
}
