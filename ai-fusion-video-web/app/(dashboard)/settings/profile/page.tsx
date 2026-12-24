"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { getUserInfo } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/store/auth-store";
import { ProfileForm } from "./_components/profile-form";
import { PasswordForm } from "./_components/password-form";

export default function ProfileSettingsPage() {
  const user = useAuthStore((state) => state.user);
  const [attempt, setAttempt] = useState(0);
  const [loadedId, setLoadedId] = useState<number>();
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    void getUserInfo().then((profile) => {
      const current = useAuthStore.getState();
      if (!active || !current.token) return;
      if (current.user && current.user.id !== profile.id) {
        setError("登录账号已切换，请刷新页面后再编辑资料。");
        return;
      }
      useAuthStore.setState({ user: profile });
      setLoadedId(profile.id);
    }).catch((cause) => { if (active) setError(getApiErrorMessage(cause)); });
    return () => { active = false; };
  }, [attempt]);

  if (error) return (
    <div className="space-y-3 py-6">
      <p role="alert" className="text-sm text-destructive">{error}</p>
      <Button variant="outline" onClick={() => { setError(""); setAttempt((value) => value + 1); }}>重新读取</Button>
    </div>
  );
  if (!user || loadedId !== user.id) return <p role="status" className="text-sm text-muted-foreground">正在读取个人资料…</p>;
  return (
    <div className="min-w-0">
      <header className="flex flex-wrap items-baseline gap-x-4 gap-y-2 border-b border-border/50 pb-4">
        <h1 className="studio-page-title">个人设置</h1>
        <p className="break-all text-sm text-muted-foreground">
          @{user.username} · {user.roles.includes("admin") ? "管理员" : "普通成员"}
        </p>
      </header>
      <div className="divide-y divide-border/40">
        <ProfileForm user={user} key={user.id} />
        <PasswordForm />
      </div>
    </div>
  );
}
