"use client";

import { useRef } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

export function DeleteProjectDialog({
  projectName,
  onCancel,
  onConfirm,
}: {
  projectName: string | null;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const cancelRef = useRef<HTMLButtonElement>(null);

  return (
    <Dialog open={projectName !== null} onOpenChange={(open) => { if (!open) onCancel(); }}>
      <DialogContent
        initialFocus={cancelRef}
        className="rounded-2xl border border-border/50 bg-popover text-popover-foreground shadow-xl sm:max-w-lg"
      >
        <DialogHeader>
          <DialogTitle>删除项目</DialogTitle>
          <DialogDescription className="leading-6 wrap-anywhere">
            确定删除《<strong className="font-semibold text-foreground">{projectName}</strong>》和所有相关数据吗？此操作无法恢复。
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button ref={cancelRef} variant="outline" onClick={onCancel}>取消</Button>
          <Button variant="destructive" onClick={onConfirm}>删除项目</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
