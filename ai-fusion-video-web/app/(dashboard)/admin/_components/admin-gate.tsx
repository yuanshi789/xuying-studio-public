"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Button } from "@/components/ui/button";
import { getUserInfo } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/store/auth-store";

export function AdminGate({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const token = useAuthStore((state) => state.token);
  const currentUser = useAuthStore((state) => state.user);
  const [attempt, setAttempt] = useState(0);
  const [check, setCheck] = useState<{ path: string; attempt: number; userId: number | null }>();

  // Dashboard 已完成登录态恢复。进入各管理页时再次核对服务端身份，不信任本地缓存的角色。
  useEffect(() => {
    let active = true;
    void getUserInfo().then((user) => {
      if (!active || token !== useAuthStore.getState().token) return;
      useAuthStore.setState({ user });
      if (user.status !== 1 || !user.roles.includes("admin")) {
        router.replace("/dashboard");
        return;
      }
      setCheck({ path: pathname, attempt, userId: user.id });
    }).catch(() => {
      if (active) setCheck({ path: pathname, attempt, userId: null });
    });
    return () => { active = false; };
  }, [attempt, pathname, router, token]);

  const verified = check?.path === pathname && check.attempt === attempt;
  if (verified && check.userId === null) {
    return (
      <div className="space-y-4 py-8">
        <p role="alert" className="text-sm">暂时无法验证管理权限，请检查连接后再试。</p>
        <div className="flex gap-2">
          <Button onClick={() => setAttempt((value) => value + 1)}>重新验证</Button>
          <Button nativeButton={false} variant="outline" render={<Link href="/dashboard" />}>返回工作台</Button>
        </div>
      </div>
    );
  }
  if (!verified || check.userId !== currentUser?.id || !currentUser?.roles.includes("admin")) {
    return (
      <p role="status" className="py-8 text-sm text-muted-foreground">
        正在验证管理权限…
      </p>
    );
  }
  return children;
}
