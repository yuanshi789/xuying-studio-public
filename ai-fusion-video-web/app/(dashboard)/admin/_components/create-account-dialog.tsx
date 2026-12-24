"use client";

import { useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { createAccount } from "./account-api";

export function CreateAccountDialog({ onClose, onCreated }: {
  onClose: () => void;
  onCreated: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const data = new FormData(event.currentTarget);
    const username = String(data.get("username")).trim();
    const nickname = String(data.get("nickname")).trim();
    const password = String(data.get("password"));
    const confirmPassword = String(data.get("confirmPassword"));
    if (username.length < 3) return setError("用户名至少需要 3 个字符。");
    if (password !== confirmPassword) return setError("两次输入的密码不一致。");
    setSaving(true);
    setError("");
    try {
      await createAccount({ username, nickname: nickname || undefined, password, confirmPassword });
      toast.success(`已创建账号 ${username}`);
      onCreated();
    } catch (cause) {
      setError(getApiErrorMessage(cause));
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !saving) onClose(); }}>
      <DialogContent initialFocus={false} className="flex max-h-[calc(100vh-2rem)] flex-col overflow-hidden sm:max-w-md">
        <DialogHeader className="shrink-0">
          <DialogTitle>新增账号</DialogTitle>
          <DialogDescription>新账号为普通成员。创建后可以在账号列表中授予管理权限。</DialogDescription>
        </DialogHeader>
        <form id="create-member" onSubmit={submit} className="min-h-0 space-y-4 overflow-y-auto px-1">
          <div className="space-y-2">
            <Label htmlFor="member-username">用户名</Label>
            <Input id="member-username" name="username" autoFocus required minLength={3} maxLength={32} autoComplete="off" placeholder="3 至 32 个字符" />
          </div>
          <div className="space-y-2">
            <Label htmlFor="member-nickname">昵称（选填）</Label>
            <Input id="member-nickname" name="nickname" maxLength={32} autoComplete="off" placeholder="留空时使用用户名" />
          </div>
          <div className="space-y-2">
            <Label htmlFor="member-password">初始密码</Label>
            <Input id="member-password" name="password" type="password" required minLength={6} maxLength={32} autoComplete="new-password" placeholder="6 至 32 个字符" />
          </div>
          <div className="space-y-2">
            <Label htmlFor="member-confirm">确认初始密码</Label>
            <Input id="member-confirm" name="confirmPassword" type="password" required minLength={6} maxLength={32} autoComplete="new-password" />
          </div>
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        </form>
        <DialogFooter className="shrink-0 gap-2">
          <DialogClose render={<Button variant="outline" disabled={saving} />}>取消</DialogClose>
          <Button type="submit" form="create-member" disabled={saving}>
            {saving && <Loader2 className="animate-spin motion-reduce:animate-none" />}创建账号
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
