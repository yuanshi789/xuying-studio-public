"use client";

import { useState } from "react";
import { AuthFrame as AuthLayout } from "@/components/auth/auth-frame";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuthStore } from "@/lib/store/auth-store";
import { setupAdmin } from "@/lib/api/system-init";

export default function SetupPage() {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [nickname, setNickname] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [showSuccess, setShowSuccess] = useState(false);

  // 表单校验
  const validate = (): string | null => {
    if (!username.trim()) return "请输入用户名";
    if (username.length < 3) return "用户名至少 3 个字符";
    if (!password) return "请输入密码";
    if (password.length < 6) return "密码至少 6 位";
    if (password !== confirmPassword) return "两次输入的密码不一致";
    return null;
  };

  const isFormValid =
    username.trim().length >= 3 &&
    password.length >= 6 &&
    password === confirmPassword;

  // 提交初始化
  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();

    const validationError = validate();
    if (validationError) {
      setError(validationError);
      return;
    }

    setError("");
    setLoading(true);

    try {
      const resp = await setupAdmin({
        username: username.trim(),
        password,
        nickname: nickname.trim() || undefined,
      });

      // 保存 token 和用户信息到 store
      useAuthStore.setState({
        token: resp.accessToken,
        refreshToken: resp.refreshToken,
        user: {
          id: resp.userId,
          username: resp.username,
          nickname: resp.nickname,
          avatar: null,
          email: null,
          phone: null,
          status: 1,
          createTime: "",
          roles: ["admin"],
        },
      });

      // 设置 cookie 供 proxy 使用
      document.cookie = `auth-token=${resp.accessToken}; path=/; max-age=${7 * 24 * 60 * 60}; SameSite=Lax`;

      // AuthFrame 保留成功动效并独立完成导航，不依赖动画完成事件。
      setShowSuccess(true);
    } catch (err) {
      if (err instanceof Error) {
        setError(err.message);
      } else {
        setError("初始化失败，请稍后重试");
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <AuthLayout
      showSuccess={showSuccess}
      successTitle="初始化完成"
      successSubtitle="正在进入工作台"
      onTransitionComplete={() => window.location.replace("/dashboard")}
    >
      {/* 标题 */}
      <div className="space-y-2">
        <h1 className="text-3xl font-semibold leading-tight tracking-tight text-foreground">
          创建管理员账号
        </h1>
        <p className="text-sm text-muted-foreground">
          创建后，可在管理端添加成员、设置提取和改编模型。
        </p>
      </div>

      {/* 表单 */}
      <form onSubmit={handleSubmit} className="space-y-4">
        <label className="block space-y-2">
          <span className="text-sm font-medium text-foreground">管理员用户名</span>
          <Input
            type="text"
            placeholder="至少 3 个字符"
            value={username}
            onChange={(e) => {
              setUsername(e.target.value);
              setError("");
            }}
            className="h-11 rounded-lg border-border/50 bg-card"
            required
            autoComplete="username"
            disabled={loading}
            minLength={3}
          />
        </label>

        <label className="block space-y-2">
          <span className="text-sm font-medium text-foreground">昵称（选填）</span>
          <Input
            type="text"
            placeholder="输入昵称"
            value={nickname}
            onChange={(e) => setNickname(e.target.value)}
            className="h-11 rounded-lg border-border/50 bg-card"
            autoComplete="nickname"
            disabled={loading}
          />
        </label>

        <label className="block space-y-2">
          <span className="text-sm font-medium text-foreground">密码</span>
          <Input
            type="password"
            placeholder="至少 6 位"
            value={password}
            onChange={(e) => {
              setPassword(e.target.value);
              setError("");
            }}
            className="h-11 rounded-lg border-border/50 bg-card"
            required
            autoComplete="new-password"
            minLength={6}
            disabled={loading}
          />
        </label>

        <label className="block space-y-2">
          <span className="text-sm font-medium text-foreground">确认密码</span>
          <Input
            type="password"
            placeholder="再次输入密码"
            value={confirmPassword}
            onChange={(e) => {
              setConfirmPassword(e.target.value);
              setError("");
            }}
            className="h-11 rounded-lg border-border/50 bg-card"
            required
            autoComplete="new-password"
            minLength={6}
            disabled={loading}
          />
        </label>

        {/* 错误提示 */}
        {error && (
          <div role="alert">
            <p className="text-destructive text-sm py-1">{error}</p>
          </div>
        )}

        {/* 提交按钮 */}
        <Button
          type="submit"
          disabled={loading || !isFormValid}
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
              创建中...
            </span>
          ) : (
            "创建并进入工作台"
          )}
        </Button>
      </form>
    </AuthLayout>
  );
}
