"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { cn } from "@/lib/utils";
import { AuthFrame as AuthLayout } from "@/components/auth/auth-frame";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { http } from "@/lib/api/client";

function ForgotPasswordContent() {
  const searchParams = useSearchParams();

  const tokenParam = searchParams.get("token") || "";
  const typeParam = searchParams.get("type") || "";

  // 页面状态：
  // 'request': 初始输入用户名和选择找回方式
  // 'verify_loading': 邮件链接加载校验中
  // 'reset_form': 输入新密码（邮件链接验证通过后，或日志方式点击发送后直接转为此状态）
  // 'success_message': 邮件发送成功提示
  const [step, setStep] = useState<"request" | "verify_loading" | "reset_form" | "success_message">("request");

  // 表单状态
  const [usernameOrEmail, setUsernameOrEmail] = useState("");
  const [resetType, setResetType] = useState<"email" | "log">("email");
  const [token, setToken] = useState("");
  const [verifiedUsername, setVerifiedUsername] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [successInfo, setSuccessInfo] = useState("");
  const [showSuccessAnim, setShowSuccessAnim] = useState(false);

  // 如果 URL 里有 token 并且是邮箱类型，直接去校验
  useEffect(() => {
    if (tokenParam && typeParam === "email") {
      setStep("verify_loading");
      setToken(tokenParam);
      setResetType("email");
      setError("");

      http
        .post<never, string>(
          `/api/auth/reset-password/verify?token=${encodeURIComponent(tokenParam)}&type=email`
        )
        .then((username) => {
          setVerifiedUsername(username);
          setStep("reset_form");
        })
        .catch((err: unknown) => {
          const errorMsg = (err as { message?: string })?.message;
          setError(errorMsg || "重置链接无效或已过期，请重新申请");
          setStep("request");
        });
    }
  }, [tokenParam, typeParam]);

  // 发起密码重置申请
  const handleRequestSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!usernameOrEmail) return;

    setError("");
    setLoading(true);

    try {
      const msg = await http.post<never, string>("/api/auth/reset-password/request", {
        usernameOrEmail,
        type: resetType,
      });

      if (resetType === "email") {
        setSuccessInfo(msg || "重置链接已成功发送至您的邮箱！");
        setStep("success_message");
      } else {
        // 日志找回不需要等待邮件，在当前页面直接进入“输入验证码重置密码”阶段
        setSuccessInfo("验证码已发送至系统后台日志，请获取并输入：");
        setStep("reset_form");
      }
    } catch (err: unknown) {
      const errorMsg = (err as { message?: string })?.message;
      setError(errorMsg || "申请密码找回失败，请检查用户名是否正确");
    } finally {
      setLoading(false);
    }
  };

  // 提交重置密码
  const handleResetSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const activeToken = resetType === "log" ? token : tokenParam;
    if (!activeToken || !newPassword || !confirmPassword) return;

    if (newPassword !== confirmPassword) {
      setError("两次输入的密码不一致");
      return;
    }

    setError("");
    setLoading(true);

    try {
      await http.post("/api/auth/reset-password/submit", {
        token: activeToken,
        type: resetType,
        newPassword,
        confirmPassword,
      });

      // 触发 AuthLayout 成功跳转动画
      setShowSuccessAnim(true);
    } catch (err: unknown) {
      const errorMsg = (err as { message?: string })?.message;
      setError(errorMsg || "重置密码失败，请确认验证码正确或重新申请");
    } finally {
      setLoading(false);
    }
  };

  return (
    <AuthLayout
      showSuccess={showSuccessAnim}
      successTitle="密码重置成功"
      successSubtitle="正在跳转至登录页面"
      onTransitionComplete={() => window.location.replace("/login")}
    >
      {/* 标题控制 */}
      <div className="space-y-2">
        <h1 className="text-3xl font-semibold leading-tight tracking-tight text-foreground">
          {step === "request" && "找回密码"}
          {step === "verify_loading" && "验证凭证中"}
          {step === "reset_form" && "重置您的密码"}
          {step === "success_message" && "邮件已发送"}
        </h1>
        <p className="text-sm text-muted-foreground">
          {step === "request" && "选择安全的方式来恢复您的密码"}
          {step === "verify_loading" && "正在校验您的安全重置链接，请稍候"}
          {step === "reset_form" && (verifiedUsername ? `正在为账号 "${verifiedUsername}" 重置密码` : "请输入新密码以完成密码重置")}
          {step === "success_message" && "重置密码指引已发送"}
        </p>
      </div>

      {/* 错误提示 */}
      {error && (
        <div role="alert" className="rounded-lg border border-destructive/20 bg-destructive/5 px-4 py-3 text-sm text-destructive">
          {error}
        </div>
      )}

      {/* 第一阶段：发起密码重置申请 */}
      {step === "request" && (
        <form onSubmit={handleRequestSubmit} className="space-y-4">
          <div className="relative">
            <label className="block space-y-2">
              <span className="text-sm font-medium text-foreground">用户名或邮箱</span>
              <Input
                type="text"
                placeholder="输入用户名或邮箱地址"
                value={usernameOrEmail}
                onChange={(e) => {
                  setUsernameOrEmail(e.target.value);
                  setError("");
                }}
                className="h-11 rounded-lg border-border/50 bg-card"
                required
                disabled={loading}
              />
            </label>
          </div>

          {/* 找回方式选择 */}
          <div className="grid grid-cols-2 gap-3 pt-1">
            <button
              type="button"
              onClick={() => setResetType("email")}
              aria-pressed={resetType === "email"}
              className={cn(
                "min-h-10 rounded-xl border px-3 py-2 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-ring",
                resetType === "email"
                  ? "bg-accent text-primary border-primary/40"
                  : "bg-background/70 text-muted-foreground border-border/30 hover:border-border/50"
              )}
            >
              邮箱链接找回
            </button>
            <button
              type="button"
              onClick={() => setResetType("log")}
              aria-pressed={resetType === "log"}
              className={cn(
                "min-h-10 rounded-xl border px-3 py-2 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-ring",
                resetType === "log"
                  ? "bg-accent text-primary border-primary/40"
                  : "bg-background/70 text-muted-foreground border-border/30 hover:border-border/50"
              )}
            >
              日志验证码找回
            </button>
          </div>

          <Button
            type="submit"
            disabled={loading || !usernameOrEmail}
            size="lg"
            className="w-full"
          >
            {loading ? "正在申请..." : "发起找回"}
          </Button>
        </form>
      )}

      {/* 校验加载中状态 */}
      {step === "verify_loading" && (
        <div className="flex justify-center items-center py-8">
          <svg className="animate-spin h-8 w-8 text-primary" viewBox="0 0 24 24">
            <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" fill="none" />
            <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
          </svg>
        </div>
      )}

      {/* 第二阶段：输入验证码/凭证及密码重置表单 */}
      {step === "reset_form" && (
        <form onSubmit={handleResetSubmit} className="space-y-4">
          {successInfo && (
            <p className="text-xs text-primary leading-relaxed bg-accent border border-primary/20 p-3 rounded-lg">
              {successInfo}
            </p>
          )}

          {/* 如果是日志验证方式，需要手动输入验证码（Token） */}
          {resetType === "log" && (
            <div className="relative">
              <label className="block space-y-2">
                <span className="text-sm font-medium text-foreground">验证码</span>
                <Input
                  type="text"
                  placeholder="输入日志中的验证码"
                  value={token}
                  onChange={(e) => {
                    setToken(e.target.value);
                    setError("");
                  }}
                  className="h-11 rounded-lg border-border/50 bg-card"
                  required
                  disabled={loading}
                />
              </label>
            </div>
          )}

          <div className="relative">
            <label className="block space-y-2">
              <span className="text-sm font-medium text-foreground">新密码</span>
              <Input
                type="password"
                placeholder="至少 6 位"
                value={newPassword}
                onChange={(e) => {
                  setNewPassword(e.target.value);
                  setError("");
                }}
                className="h-11 rounded-lg border-border/50 bg-card"
                required
                minLength={6}
                disabled={loading}
              />
            </label>
          </div>

          <div className="relative">
            <label className="block space-y-2">
              <span className="text-sm font-medium text-foreground">确认新密码</span>
              <Input
                type="password"
                placeholder="再次输入新密码"
                value={confirmPassword}
                onChange={(e) => {
                  setConfirmPassword(e.target.value);
                  setError("");
                }}
                className="h-11 rounded-lg border-border/50 bg-card"
                required
                minLength={6}
                disabled={loading}
              />
            </label>
          </div>

          <Button
            type="submit"
            disabled={loading || (resetType === "log" ? !token : false) || !newPassword || !confirmPassword}
            size="lg"
            className="w-full"
          >
            {loading ? "正在重置..." : "重置密码"}
          </Button>
        </form>
      )}

      {/* 邮件发送成功提示页 */}
      {step === "success_message" && (
        <div className="space-y-4">
          <div className="bg-accent border border-primary/20 text-primary text-sm py-4 px-5 rounded-lg leading-relaxed">
            {successInfo}
          </div>
          <p className="text-xs text-muted-foreground">
            如果您在几分钟内没有收到邮件，请检查您的垃圾邮件文件夹，或确认该账户是否绑定了正确的邮箱地址。
          </p>
          <Button
            variant="outline"
            onClick={() => setStep("request")}
            className="w-full"
          >
            重新申请
          </Button>
        </div>
      )}

      {/* 页面底部返回登录入口 */}
      <div className="pt-2 text-sm text-muted-foreground">
        记起密码了？{" "}
        <Link href="/login" className="text-primary underline decoration-primary/40 underline-offset-4 hover:decoration-primary transition-colors">
          立即登录
        </Link>
      </div>
    </AuthLayout>
  );
}

export default function ForgotPasswordPage() {
  return (
    <Suspense fallback={<div className="min-h-screen bg-background" />}>
      <ForgotPasswordContent />
    </Suspense>
  );
}
