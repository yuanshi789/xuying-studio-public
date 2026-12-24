"use client";

import { useEffect, useEffectEvent, type ReactNode } from "react";
import { motion, useReducedMotion } from "framer-motion";
import { Check } from "lucide-react";
import { AuthBrandPanel } from "@/components/auth/auth-brand-panel";
import { scheduleAuthCompletion } from "@/lib/auth-navigation";
import { cn } from "@/lib/utils";

interface AuthFrameProps {
  children: ReactNode;
  className?: string;
  showSuccess?: boolean;
  successTitle?: string;
  successSubtitle?: string;
  onTransitionComplete?: () => void;
}

/** Navigation follows the success state, independently of decorative animation callbacks. */
export function AuthFrame({
  children,
  className,
  showSuccess = false,
  successTitle = "操作成功",
  successSubtitle = "正在跳转...",
  onTransitionComplete,
}: AuthFrameProps) {
  const reducedMotion = useReducedMotion();
  const complete = useEffectEvent(() => onTransitionComplete?.());

  useEffect(() => {
    if (!showSuccess) return;
    return scheduleAuthCompletion(complete, !!reducedMotion);
  }, [showSuccess, reducedMotion]);

  return (
    <main className={cn("studio-auth flex min-h-svh flex-col bg-background px-6 py-10 text-foreground sm:py-14", className)}>
      <div className="mx-auto my-auto flex w-full max-w-sm flex-col gap-10">
        <AuthBrandPanel />
        <section aria-label="账号访问" className="studio-auth-form min-w-0 space-y-8">
          {showSuccess ? (
            <div role="status" className="flex flex-col gap-6">
              <motion.div
                className="flex size-12 items-center justify-center rounded-full bg-accent text-primary"
                initial={reducedMotion ? false : { scale: 0.9, opacity: 0 }}
                animate={{ scale: 1, opacity: 1 }}
                transition={{ duration: reducedMotion ? 0 : 0.25, ease: [0.25, 0.46, 0.45, 0.94] }}
              >
                <Check aria-hidden="true" className="size-6" />
              </motion.div>
              <div className="space-y-2">
                <h1 className="text-3xl font-semibold tracking-tight">{successTitle}</h1>
                <p className="text-sm text-muted-foreground">{successSubtitle}</p>
              </div>
            </div>
          ) : children}
        </section>
      </div>
    </main>
  );
}
