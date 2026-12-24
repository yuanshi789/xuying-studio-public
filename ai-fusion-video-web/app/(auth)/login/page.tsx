"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams, useRouter } from "next/navigation";
import { AuthFrame as AuthLayout } from "@/components/auth/auth-frame";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuthStore } from "@/lib/store/auth-store";
import { getPostLoginRedirect } from "@/lib/auth-navigation";

import { getInitStatus } from "@/lib/api/system-init";
import { getApiErrorMessage } from "@/lib/api/api-error";

function LoginContent() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const redirectUrl = getPostLoginRedirect(searchParams.get("redirect"));
  const login = useAuthStore((s) => s.login);

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [showSuccess, setShowSuccess] = useState(false);
  const [initReady, setInitReady] = useState(false);
  const [allowRegister, setAllowRegister] = useState(false);

  // 检查系统初始化状态，未完成前不渲染登录表单
  useEffect(() => {
    getInitStatus()
      .then((status) => {
        if (!status.initialized) {
          router.replace("/setup");
        } else {
          setAllowRegister(status.allowRegister);
          setInitReady(true);
        }
      })
      .catch((error) => {
        // 后端不可用时仍显示登录页
        setError(getApiErrorMessage(error));
        setInitReady(true);
      });
  }, [router]);

  // 初始化检查完成前保持页面背景，避免登录表单闪现
  if (!initReady) {
    return <div className="min-h-screen bg-background" />;
  }

  // 登录提交
  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!username || !password) return;

    setError("");
    setLoading(true);

    try {
      await login(username, password);

      // 设置 cookie 供 proxy 使用
      const store = JSON.parse(localStorage.getItem("auth-storage") || "{}");
      const token = store?.state?.token;
      if (token) {
        document.cookie = `auth-token=${token}; path=/; max-age=${7 * 24 * 60 * 60}; SameSite=Lax`;
      }

      // AuthFrame 保留成功动效并独立完成导航，不依赖动画完成事件。
      setShowSuccess(true);
    } catch (err) {
      if (err instanceof Error) {
        setError(err.message);
      } else {
        setError("登录失败，请稍后重试");
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <AuthLayout
      showSuccess={showSuccess}
      successTitle="登录成功"
      successSubtitle="正在进入工作台"
      onTransitionComplete={() => window.location.replace(redirectUrl)}
    >
      {/* 标题 */}
      <div className="space-y-2">
        <h1 className="text-3xl font-semibold leading-tight tracking-tight text-foreground">
          登录工作室
        </h1>
      </div>

      {/* 登录表单 */}
      <form onSubmit={handleSubmit} className="space-y-4">
        <div className="relative">
          <label className="block space-y-2">
            <span className="text-sm font-medium text-foreground">用户名</span>
            <Input
              type="text"
              placeholder="输入用户名"
              value={username}
              onChange={(e) => {
                setUsername(e.target.value);
                setError("");
              }}
              className="h-11 rounded-lg border-border/50 bg-card"
              required
              autoComplete="username"
              disabled={loading}
            />
          </label>
        </div>

        <div className="relative">
          <label className="block space-y-2">
            <span className="text-sm font-medium text-foreground">密码</span>
            <Input
              type="password"
              placeholder="输入密码"
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
                setError("");
              }}
              className="h-11 rounded-lg border-border/50 bg-card"
              required
              autoComplete="current-password"
              minLength={6}
              disabled={loading}
            />
          </label>
        </div>

        {/* 错误提示 */}
        {error && (
          <div role="alert">
            <p className="text-destructive text-sm py-1">{error}</p>
          </div>
        )}

        {/* 登录按钮 */}
        <Button
          type="submit"
          disabled={loading || !username || !password}
          size="lg"
          className="w-full"
        >
          {loading ? (
            <span className="flex items-center justify-center gap-2">
              <svg className="animate-spin h-4 w-4" viewBox="0 0 24 24">
                <circle
                  className="opacity-25"
                  cx="12"
                  cy="12"
                  r="10"
                  stroke="currentColor"
                  strokeWidth="4"
                  fill="none"
                />
                <path
                  className="opacity-75"
                  fill="currentColor"
                  d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
                />
              </svg>
              登录中...
            </span>
          ) : (
            "登录"
          )}
        </Button>
      </form>

      <div className="flex items-center justify-between text-sm text-muted-foreground pt-2">
        {allowRegister ? (
          <p>
            还没有账号？{" "}
            <Link href="/register" className="text-primary underline decoration-primary/40 underline-offset-4 hover:decoration-primary transition-colors">
              立即注册
            </Link>
          </p>
        ) : <div />}
        <Link href="/forgot-password" className="text-muted-foreground hover:text-primary transition-colors">
          忘记密码？
        </Link>
      </div>
    </AuthLayout>
  );
}

export default function LoginPage() {
  return (
    <Suspense fallback={<div className="min-h-screen bg-background" />}>
      <LoginContent />
    </Suspense>
  );
}
