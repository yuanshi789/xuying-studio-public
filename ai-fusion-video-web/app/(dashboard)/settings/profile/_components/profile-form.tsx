"use client";

import { useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { updateProfile } from "@/lib/api/auth";
import type { ProfileUpdateReq, UserRespVO } from "@/lib/api/types";
import { useAuthStore } from "@/lib/store/auth-store";

const fields = [
  { key: "nickname", label: "昵称", autoComplete: "nickname", type: "text", maxLength: 32 },
  { key: "email", label: "邮箱地址", autoComplete: "email", type: "email", maxLength: 128 },
  { key: "phone", label: "手机号码", autoComplete: "tel", type: "tel", maxLength: 20 },
] as const;

export function ProfileForm({ user }: { user: UserRespVO }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [draft, setDraft] = useState<ProfileUpdateReq>({});
  const changes: ProfileUpdateReq = {};
  for (const { key } of fields) {
    const value = draft[key];
    if (value !== undefined && value !== (user[key] ?? "")) changes[key] = value;
  }
  const changed = Object.keys(changes).length > 0;

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!changed || pending) return;
    setError("");
    setPending(true);
    try {
      await updateProfile(changes);
      const current = useAuthStore.getState().user;
      if (current?.id !== user.id) return;
      useAuthStore.setState({ user: { ...current, ...changes } });
      setDraft({});
      toast.success("个人资料已更新");
    } catch (cause) {
      setError(getApiErrorMessage(cause));
    } finally {
      setPending(false);
    }
  }

  return (
    <form onSubmit={save} className="grid gap-4 py-6 md:grid-cols-[minmax(12rem,1fr)_minmax(0,2fr)]">
      <div>
        <h2 className="font-semibold">个人资料</h2>
        <p className="mt-1 text-xs leading-relaxed text-muted-foreground">修改昵称不会改变登录用户名。</p>
      </div>
      <div className="max-w-lg space-y-4">
        {fields.map(({ key, label, ...props }) => (
          <div key={key} className="space-y-2">
            <Label htmlFor={`profile-${key}`}>{label}</Label>
            <Input id={`profile-${key}`} {...props} value={draft[key] ?? user[key] ?? ""} disabled={pending}
              onChange={(event) => setDraft({ ...draft, [key]: event.target.value })} />
          </div>
        ))}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <Button type="submit" disabled={pending || !changed}>
          {pending && <Loader2 className="animate-spin motion-reduce:animate-none" />}保存资料
        </Button>
      </div>
    </form>
  );
}
