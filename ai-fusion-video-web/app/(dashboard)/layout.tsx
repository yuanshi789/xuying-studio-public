"use client";

import { useEffect, useState, useMemo, useSyncExternalStore } from "react";
import { useRouter, usePathname } from "next/navigation";
import { MotionConfig } from "framer-motion";
import { useAuthStore } from "@/lib/store/auth-store";
import { getUserInfo } from "@/lib/api/auth";
import { AppHeader } from "@/components/dashboard/app-header";
import { VersionUpdateNotifier } from "@/components/dashboard/version-update-notifier";
import { SidebarNav } from "@/components/dashboard/sidebar-nav";
import { OverlayScrollArea } from "@/components/dashboard/overlay-scroll-area";
import { BRAND_NAME } from "@/lib/brand";
import { cn } from "@/lib/utils";
import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetTitle, SheetClose } from "@/components/ui/sheet";
import { projectApi, type Project } from "@/lib/api/project";
import { toastApiError } from "@/lib/api/toast-api-error";
import { ClientErrorBoundary } from "@/components/client-error-boundary";
import { ErrorRecoveryPanel } from "@/components/error-recovery-panel";
import { ErrorRegionFallback } from "@/components/error-region-fallback";
import { getClientErrorMessage } from "@/lib/client-error";
import { ExtractionUploadProvider } from "@/components/outline-workflow/extraction-upload-provider";
import { ExtractionActivity } from "@/components/outline-workflow/extraction-activity";

const GLOBAL_SIDEBAR_COLLAPSED_STORAGE_KEY = "fusion-dashboard-sidebar-collapsed";

export default function DashboardLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const router = useRouter();
  const pathname = usePathname();
  const token = useAuthStore((s) => s.token);
  const isAuthenticated = !!token;
  const userId = useAuthStore((s) => s.user?.id);
  const authHydrated = useSyncExternalStore(
    (onStoreChange) => {
      const unsubStart = useAuthStore.persist.onHydrate(onStoreChange);
      const unsubFinish = useAuthStore.persist.onFinishHydration(onStoreChange);
      return () => {
        unsubStart();
        unsubFinish();
      };
    },
    () => useAuthStore.persist.hasHydrated(),
    () => false
  );
  const [sidebarRoute, setSidebarRoute] = useState<string | null>(null);
  const [isGlobalSidebarCollapsed, setIsGlobalSidebarCollapsed] = useState(() => {
    if (typeof window === "undefined") return false;
    return localStorage.getItem(GLOBAL_SIDEBAR_COLLAPSED_STORAGE_KEY) === "true";
  });
  const [projectState, setProjectState] = useState<{ id: number; project: Project } | null>(null);
  const sidebarOpen = sidebarRoute === pathname;
  const currentProjectId = useMemo(() => {
    const match = pathname.match(/^\/projects\/(\d+)/);
    return match ? Number(match[1]) : null;
  }, [pathname]);
  const contextualRail = !!currentProjectId || pathname.startsWith("/assets") || pathname.startsWith("/generate");
  const currentProject = projectState?.id === currentProjectId ? projectState.project : null;

  const handleSetGlobalSidebarCollapsed = (collapsed: boolean) => {
    setIsGlobalSidebarCollapsed(collapsed);
    localStorage.setItem(
      GLOBAL_SIDEBAR_COLLAPSED_STORAGE_KEY,
      collapsed ? "true" : "false"
    );
  };

  // 在 layout 层统一请求 project 数据，供桌面/移动端 SidebarNav 共享
  useEffect(() => {
    if (currentProjectId === null) {
      return;
    }
    let cancelled = false;
    projectApi.get(currentProjectId)
      .then((project) => {
        if (!cancelled) {
          setProjectState({ id: currentProjectId, project });
        }
      })
      .catch((error) => {
        if (!cancelled) toastApiError(error, "加载项目信息失败");
      });

    return () => {
      cancelled = true;
    };
  }, [currentProjectId]);

  // 运行时登出检测：用户主动登出后跳转到登录页
  // 初始进入时的认证保护由 middleware 处理
  useEffect(() => {
    if (authHydrated && !isAuthenticated) {
      router.replace("/login");
    }
  }, [authHydrated, isAuthenticated, router]);

  // 管理页和个人资料页会自行验证身份。工作台重新加载或切回时同步其他管理员修改的角色。
  useEffect(() => {
    if (!authHydrated || !token || pathname.startsWith("/admin") || pathname === "/settings/profile") return;
    let active = true;
    let pending = false;
    const syncIdentity = async () => {
      if (pending) return;
      pending = true;
      try {
        const user = await getUserInfo();
        const current = useAuthStore.getState();
        if (!active || token !== current.token || (current.user && current.user.id !== user.id)) return;
        useAuthStore.setState({ user });
      } catch (error) {
        if (active && token === useAuthStore.getState().token) toastApiError(error, "同步账号权限失败");
      } finally {
        pending = false;
      }
    };
    void syncIdentity();
    window.addEventListener("focus", syncIdentity);
    return () => {
      active = false;
      window.removeEventListener("focus", syncIdentity);
    };
  }, [authHydrated, pathname, token]);

  useEffect(() => {
    const desktop = window.matchMedia("(min-width: 1024px)");
    const closeMobileNavigation = () => {
      if (desktop.matches) setSidebarRoute(null);
    };
    desktop.addEventListener("change", closeMobileNavigation);
    return () => desktop.removeEventListener("change", closeMobileNavigation);
  }, []);

  const ready = authHydrated && isAuthenticated;

  return (
    <ExtractionUploadProvider
      key={userId ?? "anonymous"}
      enabled={ready}
      userId={userId}
    >
      <MotionConfig reducedMotion="user">
      <div className="qm-workspace h-screen overflow-hidden flex flex-col">
        <ClientErrorBoundary context="版本更新检查异常">
          <VersionUpdateNotifier />
        </ClientErrorBoundary>

        {/* 顶部上下文工具栏 */}
        {ready && (
          <ClientErrorBoundary
            context="顶部导航运行异常"
            fallback={(_error, reset) => (
              <ErrorRegionFallback label="顶部导航加载失败" onRetry={reset} />
            )}
          >
            <AppHeader sidebarOpen={sidebarOpen} onToggleSidebar={() => setSidebarRoute(sidebarOpen ? null : pathname)} projectName={currentProject?.name} />
          </ClientErrorBoundary>
        )}

        {/* 侧边栏 + 主内容 */}
        <div className="flex pt-20 flex-1 min-h-0">
          {ready && contextualRail && (
            <div
              className={cn(
                "hidden h-full shrink-0 self-start transition-[width] duration-200 ease-out motion-reduce:transition-none lg:block",
                isGlobalSidebarCollapsed
                  ? "w-20"
                  : "w-52"
              )}
            >
              <ClientErrorBoundary context="侧边栏运行异常">
                <SidebarNav
                  project={currentProject}
                  collapsed={isGlobalSidebarCollapsed}
                  onCollapsedChange={handleSetGlobalSidebarCollapsed}
                />
              </ClientErrorBoundary>
            </div>
          )}

          <Sheet open={ready && sidebarOpen} onOpenChange={(open) => setSidebarRoute(open ? pathname : null)}>
            <SheetContent side="left" showCloseButton={false} className="gap-0 border-sidebar-border/40 bg-sidebar text-sidebar-foreground [--foreground:var(--sidebar-foreground)] [--muted:var(--sidebar-accent)] [--ring:var(--sidebar-accent-foreground)] data-[side=left]:w-64 data-[side=left]:sm:max-w-64 motion-reduce:transition-none" finalFocus={() => {
              const toggle = document.getElementById("workspace-navigation-toggle");
              return toggle?.getClientRects().length ? toggle : document.querySelector<HTMLElement>('nav[aria-label="主导航"] button[aria-current="page"]');
            }}>
              <div className="flex h-20 shrink-0 items-center justify-between border-b border-sidebar-border/40 bg-sidebar px-6">
                <SheetTitle>{BRAND_NAME}工作空间</SheetTitle>
                <SheetClose render={<Button variant="ghost" size="icon-sm" aria-label="关闭页面导航" />}><X /></SheetClose>
              </div>
              <div className="min-h-0 flex-1">
                <ClientErrorBoundary context="移动侧边栏运行异常">
                  <SidebarNav project={currentProject} onNavigate={() => setSidebarRoute(null)} />
                </ClientErrorBoundary>
              </div>
            </SheetContent>
          </Sheet>

          {/* 主内容区 */}
          <main className="dashboard-scroll flex flex-1 min-w-0 min-h-0 flex-col overflow-hidden">
            {ready && !pathname.startsWith("/admin") && !pathname.startsWith("/settings") && <ExtractionActivity />}
            <OverlayScrollArea key={pathname} className="min-h-0 flex-1">
              <div className="dashboard-content flex min-h-full w-full shrink-0 flex-col pt-6">
                <ClientErrorBoundary
                  key={pathname}
                  context="当前页面运行异常"
                  fallback={(error, reset) => (
                    <ErrorRecoveryPanel
                      className="min-h-[60vh]"
                      title="当前页面发生异常"
                      description="顶部导航仍可使用；重试只会重新渲染当前页面。"
                      details={getClientErrorMessage(error)}
                      onRetry={reset}
                      onGoHome={() => router.push("/dashboard")}
                    />
                  )}
                >
                  {ready ? children : null}
                </ClientErrorBoundary>
              </div>
            </OverlayScrollArea>
          </main>
        </div>
      </div>
    </MotionConfig>
    </ExtractionUploadProvider>
  );
}
