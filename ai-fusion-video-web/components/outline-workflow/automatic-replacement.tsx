"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import { ArrowRight, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import { isOutlineJobActive, outlineWorkflowApi, type OutlineJobDetail, type OutlineWorkflowRow } from "@/lib/api/outline-workflow";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { useAuthStore } from "@/lib/store/auth-store";
import { useOutlineModels } from "./use-outline-models";
import { validTolerance, WorkflowSettings } from "./workflow-settings";

export type ReplacementSource = { projectId: number; name: string; originalJobId: string };

export function ModelSetupHint({ mode, frameInput }: { mode: "替换" | "提取"; frameInput?: boolean }) {
  const admin = useAuthStore((state) => state.user?.roles?.includes("admin"));
  return (
    <p className="text-sm leading-6 text-muted-foreground">
      暂无可用的{mode}模型。{admin ? (
        <Link className="font-medium text-primary underline underline-offset-4" href="/admin/ai-models"
          title={frameInput ? "提取视频需启用支持图片或视频输入的模型" : undefined}>配置模型</Link>
      ) : "请联系管理员。"}
    </p>
  );
}

export function AutomaticReplacement({ source, row, busy, onClose, onCreated, initialModel, initialTolerance }: {
  source: ReplacementSource;
  row: OutlineWorkflowRow | undefined;
  busy: boolean;
  onClose: () => void;
  onCreated: (job: OutlineJobDetail) => void;
  initialModel?: number | null;
  initialTolerance?: string;
}) {
  const models = useOutlineModels("replace");
  const [chosen, setChosen] = useState<number | null>(initialModel ?? null);
  const modelId = chosen ?? models.modelId;
  const [tolerance, setTolerance] = useState(initialTolerance ?? "10");
  const [direction, setDirection] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const lock = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const stale = row?.original?.status !== "completed" || row.original.id !== source.originalJobId;
  const unavailable = stale ? "原文大纲已变更，请关闭窗口后重新选择。"
    : busy || isOutlineJobActive(row?.replacement) ? "当前项目正在处理，请稍后再试。"
    : !validTolerance(tolerance) ? "字数浮动请输入 0–99 的整数。" : null;
  const ready = !unavailable && !models.loading && models.models.some((model) => model.id === modelId);

  const submit = async () => {
    if (lock.current || !ready || !modelId) return;
    lock.current = true;
    setSubmitting(true);
    setError(null);
    try {
      const job = await outlineWorkflowApi.autoReplace(source.projectId, {
        originalJobId: source.originalJobId, modelId, direction: direction.trim(), tolerancePercent: Number(tolerance),
      });
      toast.success("自动替换已提交，可在项目片单查看进度");
      onCreated(job);
    } catch (cause) {
      setError(getApiErrorMessage(cause));
      setSubmitting(false);
      lock.current = false;
    }
  };

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !lock.current) onClose(); }}>
      <DialogContent showCloseButton={!submitting} className="flex max-h-[calc(100dvh-2rem)] flex-col overflow-hidden rounded-2xl border border-border/40 bg-popover shadow-xl sm:max-w-xl">
        <DialogHeader className="shrink-0 gap-3 pr-6">
          <DialogTitle className="studio-title break-words text-2xl font-semibold leading-snug">改写《{source.name}》</DialogTitle>
          <DialogDescription className="leading-6">
            根据整部剧的大纲拟定替换方案，再逐集改写。原稿单独保留。
          </DialogDescription>
        </DialogHeader>
        <div className="min-h-0 space-y-5 overflow-y-auto px-1 py-1">
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-3">
              <Label htmlFor="auto-direction">替换方向（选填）</Label>
              <span className="font-mono text-xs tabular-nums text-muted-foreground">{direction.length} / 500</span>
            </div>
            <Textarea id="auto-direction" rows={4} className="min-h-28 resize-y leading-6" maxLength={500}
              value={direction} disabled={submitting} onChange={(event) => setDirection(event.target.value)}
              placeholder="例如：把家族企业改成海边民宿，人物更名，保留姐妹之间的矛盾和结局。" />
            <p className="text-xs leading-5 text-muted-foreground">留空即可由模型自行拟定方案。</p>
          </div>
          <WorkflowSettings id="auto-replacement" label="替换模型" models={models.models} modelId={modelId}
            onModelChange={setChosen} tolerance={tolerance} onToleranceChange={setTolerance}
            disabled={models.loading || submitting} />
          {!models.loading && !models.models.length && !models.error && <ModelSetupHint mode="替换" />}
          {row?.replacement && <p className="text-xs leading-5 text-muted-foreground">提交后，项目片单会显示这次的新稿。请先下载需要保留的上一稿。</p>}
          {(error || unavailable || models.error) && <p role="alert" className="text-sm text-destructive">{error || unavailable || models.error}</p>}
        </div>
        <DialogFooter className="shrink-0 border-t border-border/30 pt-4">
          <Button variant="outline" disabled={submitting} onClick={onClose}>取消</Button>
          <Button disabled={!ready || submitting} onClick={() => void submit()}>
            {submitting ? <Loader2 className="animate-spin motion-reduce:animate-none" /> : <ArrowRight />}
            {submitting ? "正在提交…" : "开始自动替换"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
