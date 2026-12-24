"use client";

import { useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { projectApi, type Project } from "@/lib/api/project";
import { outlineWorkflowApi } from "@/lib/api/outline-workflow";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { workbookIssue } from "./workbook-validation";

export function NewOutlineProject({ onClose, onCreated, onRefresh }: {
  onClose: () => void;
  onCreated: (id: number) => void;
  onRefresh: () => void;
}) {
  const [name, setName] = useState("");
  const [file, setFile] = useState<File>();
  const fileError = file && workbookIssue(file);
  const [created, setCreated] = useState<Project>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const input = useRef<HTMLInputElement>(null);
  const submit = async () => {
    if (lock.current || !name.trim() || fileError || (created && !file)) return;
    lock.current = true;
    setBusy(true);
    setError("");
    let project = created;
    try {
      if (!project) {
        project = await projectApi.create({ name: name.trim() });
        setCreated(project);
      }
      if (file) await outlineWorkflowApi.importOriginal(project.id, file);
      onCreated(project.id);
    } catch (cause) {
      if (project) onRefresh();
      setError(`${project ? "项目已创建，原稿导入失败。可重新选择文件。" : ""}${getApiErrorMessage(cause)}`);
      lock.current = false;
      setBusy(false);
    }
  };
  return (
    <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
      <DialogContent showCloseButton={!busy} className="flex max-h-[calc(100dvh-2rem)] flex-col overflow-hidden rounded-2xl border border-border/40 bg-popover shadow-xl">
        <DialogHeader className="shrink-0">
          <DialogTitle>新建项目</DialogTitle>
          <DialogDescription className="sr-only">填写剧名，或从原文大纲导入。</DialogDescription>
        </DialogHeader>
        <form id="new-outline-project" className="min-h-0 space-y-5 overflow-y-auto p-1" onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}>
          <div className="space-y-2">
            <Label htmlFor="new-project-name">项目名称</Label>
            <Input id="new-project-name" className="rounded-lg" autoFocus required maxLength={100} placeholder="输入剧名" disabled={!!created || busy}
              value={name} onChange={(event) => setName(event.target.value)} />
          </div>
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <Label htmlFor="new-project-file">原文大纲<span className="text-xs font-normal text-muted-foreground">选填</span></Label>
              <a className="text-xs text-primary underline underline-offset-4" href="/templates/outline-template.xlsx" download>下载模板</a>
            </div>
            <input type="file" className="sr-only" tabIndex={-1} accept=".xlsx" ref={input} id="new-project-file" disabled={busy}
              aria-describedby="new-project-file-hint"
              onChange={(event) => {
                const next = event.target.files?.[0];
                event.target.value = "";
                if (!next) return;
                if (!created && (!name.trim() || name === file?.name.replace(/\.xlsx$/i, "").slice(0, 100))) {
                  setName(workbookIssue(next) ? "" : next.name.replace(/\.xlsx$/i, "").slice(0, 100));
                }
                setFile(next);
                setError("");
              }} />
            <div className="flex flex-wrap items-center gap-2">
              <Button type="button" variant="outline" disabled={busy} onClick={() => input.current?.click()}>
                {file ? "更换文件" : "选择原文大纲"}
              </Button>
              {file && <span className="min-w-0 flex-1 text-sm wrap-anywhere">{file.name}</span>}
              {file && !created && (
                <Button type="button" variant="ghost" disabled={busy} onClick={() => { setFile(undefined); setError(""); }}>移除</Button>
              )}
            </div>
            <p id="new-project-file-hint" className="text-xs leading-5 text-muted-foreground">
              需含原文大纲、核心事件、核心人物三张表。仅限 .xlsx，最大 10 MB。
            </p>
          </div>
          {(fileError || error) && <p role="alert" className="text-sm leading-6 text-destructive">{fileError || error}</p>}
        </form>
        <DialogFooter className="shrink-0">
          <Button variant="outline" disabled={busy} onClick={onClose}>{created ? "稍后导入" : "取消"}</Button>
          <Button type="submit" form="new-outline-project" disabled={busy || !name.trim() || !!fileError || (!!created && !file)}>
            {busy && <Loader2 className="animate-spin motion-reduce:animate-none" />}
            {created ? "重新导入" : file ? "创建并导入" : "创建项目"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
