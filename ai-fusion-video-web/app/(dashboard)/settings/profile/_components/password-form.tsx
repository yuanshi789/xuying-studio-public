"use client";

import { useState, type FormEvent } from "react";
import { Eye, EyeOff, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { changePassword } from "@/lib/api/auth";

function PasswordField({ name, label }: { name: string; label: string }) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="space-y-2">
      <Label htmlFor={name}>{label}</Label>
      <div className="relative">
        <Input id={name} name={name} required minLength={name === "oldPassword" ? 1 : 6} maxLength={32}
          type={visible ? "text" : "password"} className="pr-10"
          autoComplete={name === "oldPassword" ? "current-password" : "new-password"} />
        <Button type="button" variant="ghost" size="icon-sm" className="absolute right-1 top-1/2 -translate-y-1/2"
          aria-label={`${visible ? "隐藏" : "显示"}${label}`} onClick={() => setVisible(!visible)}>
          {visible ? <EyeOff /> : <Eye />}
        </Button>
      </div>
    </div>
  );
}

export function PasswordForm() {
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const fields = new FormData(event.currentTarget);
    const oldPassword = String(fields.get("oldPassword"));
    const newPassword = String(fields.get("newPassword"));
    if (newPassword !== fields.get("confirmation")) return setError("两次输入的新密码不一致。");
    setError("");
    setPending(true);
    try {
      await changePassword({ oldPassword, newPassword });
      toast.success("登录密码已修改");
      setOpen(false);
    } catch (cause) {
      setError(getApiErrorMessage(cause));
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="grid gap-4 py-6 md:grid-cols-[minmax(12rem,1fr)_minmax(0,2fr)]">
      <div>
        <h2 className="font-semibold">登录密码</h2>
        {open && <p className="mt-1 text-xs leading-relaxed text-muted-foreground">新密码长度为 6 至 32 个字符。</p>}
      </div>
      <div>
        {open ? (
          <form onSubmit={submit} className="max-w-lg space-y-4">
            <fieldset disabled={pending} className="space-y-4">
              <PasswordField name="oldPassword" label="当前密码" />
              <PasswordField name="newPassword" label="新密码" />
              <PasswordField name="confirmation" label="确认新密码" />
            </fieldset>
            {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
            <div className="flex gap-2">
              <Button type="submit" disabled={pending}>{pending && <Loader2 className="animate-spin motion-reduce:animate-none" />}保存新密码</Button>
              <Button type="button" variant="outline" disabled={pending} onClick={() => { setOpen(false); setError(""); }}>取消</Button>
            </div>
          </form>
        ) : <Button variant="outline" onClick={() => setOpen(true)}>修改密码</Button>}
      </div>
    </div>
  );
}
