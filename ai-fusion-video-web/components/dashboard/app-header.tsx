"use client";

import { useEffect } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTheme } from "next-themes";
import { ArrowLeft, ChevronDown, LogOut, Menu, Moon, Sun, UserRound, X } from "lucide-react";
import { Menu as AccountMenu } from "@base-ui/react/menu";
import { useStudioLogout } from "./use-studio-logout";
import { BRAND_NAME } from "@/lib/brand";
import { cn } from "@/lib/utils";
import { usePipelineStore } from "@/lib/store/pipeline-store";
import { useAuthStore } from "@/lib/store/auth-store";
import { Button } from "@/components/ui/button";
import { StudioMark } from "./studio-mark";

interface AppHeaderProps {
  sidebarOpen: boolean;
  onToggleSidebar: () => void;
  projectName?: string;
}

export function AppHeader({ sidebarOpen, onToggleSidebar, projectName }: AppHeaderProps) {
  const pathname = usePathname();
  const { resolvedTheme, setTheme } = useTheme();
  const user = useAuthStore((state) => state.user);
  const isAdmin = user?.roles?.includes("admin");
  const inAdmin = pathname.startsWith("/admin");
  const restoreRunningPipelines = usePipelineStore((s) => s.restoreRunningPipelines);
  const resumePipelineConnections = usePipelineStore((s) => s.resumePipelineConnections);

  useEffect(() => {
    restoreRunningPipelines();
  }, [restoreRunningPipelines]);

  useEffect(() => {
    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible") resumePipelineConnections();
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => document.removeEventListener("visibilitychange", handleVisibilityChange);
  }, [resumePipelineConnections]);

  const signOut = useStudioLogout();
  const account = user?.nickname || user?.username;
  const nav = inAdmin
    ? [{ href: "/admin", label: "成员" }, { href: "/admin/ai-models", label: "模型" }]
    : [{ href: "/dashboard", label: "工作台" }, { href: "/projects", label: "项目片单" }];
  const menuItem = "flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2.5 text-sm outline-none data-highlighted:bg-muted";
  return (
    <header className="qm-header fixed inset-x-0 top-0 z-50 h-20 border-b border-border/40">
      <div className={cn("mx-auto flex h-full items-center gap-3 px-5 sm:gap-6 lg:px-8",
        inAdmin || pathname.startsWith("/settings") ? "max-w-[1264px]" : "max-w-[1344px]")}>
        {!inAdmin && <Button id="workspace-navigation-toggle" variant="ghost" size="icon-sm" onClick={onToggleSidebar}
          aria-label={sidebarOpen ? "关闭页面导航" : "打开页面导航"} aria-expanded={sidebarOpen} className="lg:hidden">
          {sidebarOpen ? <X /> : <Menu />}
        </Button>}
        <Link href="/dashboard" aria-label={`${BRAND_NAME}首页`} className="inline-flex shrink-0 rounded-sm focus-visible:outline-2 focus-visible:outline-ring">
          <StudioMark className={inAdmin ? "max-[360px]:[&>span]:hidden" : undefined} />
        </Link>
        {(!inAdmin || isAdmin) && (
          <nav aria-label={inAdmin ? "管理端" : "创作导航"}
            className={cn("h-full items-center gap-5 text-sm sm:ml-6 sm:gap-8", inAdmin ? "flex" : "hidden lg:flex")}>
            {nav.map(({ href, label }) => {
              const active = pathname === href || (!inAdmin && pathname.startsWith(`${href}/`));
              return (
                <Link key={href} href={href} aria-current={active ? "page" : undefined}
                  className={cn("relative inline-flex h-full items-center whitespace-nowrap hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring",
                    active ? "font-semibold after:absolute after:inset-x-0 after:bottom-0 after:h-0.5 after:bg-[var(--cinnabar)]" : "text-muted-foreground")}>
                  {label}
                </Link>
              );
            })}
          </nav>
        )}
        {projectName && <span className="hidden min-w-0 truncate border-l border-border/50 pl-6 text-sm text-muted-foreground xl:inline">{projectName}</span>}
        <div className="ml-auto flex shrink-0 items-center gap-3 sm:gap-5">
          {isAdmin && <Link href={inAdmin ? "/dashboard" : "/admin"} className="flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring">
            {inAdmin && <ArrowLeft className="size-3.5" />}{inAdmin ? "创作端" : "管理端"}
          </Link>}
          <AccountMenu.Root>
            <AccountMenu.Trigger render={<Button variant="ghost" size="sm" aria-label="账号菜单" />}>
              <span className="max-w-32 truncate text-sm max-sm:hidden">{account}</span>
              <UserRound className="sm:hidden" /><ChevronDown className="hidden size-3.5 text-muted-foreground sm:block" />
            </AccountMenu.Trigger>
            <AccountMenu.Portal>
              <AccountMenu.Positioner align="end" sideOffset={8} className="z-[70]">
                <AccountMenu.Popup className="min-w-48 rounded-xl border border-border/40 bg-popover p-1.5 text-popover-foreground shadow-xl outline-none">
                  <p className="max-w-56 truncate px-3 py-2 text-xs text-muted-foreground">{account}</p>
                  <AccountMenu.Item render={<Link href="/settings/profile" />} className={menuItem}><UserRound className="size-4" />个人设置</AccountMenu.Item>
                  <AccountMenu.Item className={menuItem} onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")}>
                    {resolvedTheme === "dark" ? <Sun className="size-4" /> : <Moon className="size-4" />}
                    {resolvedTheme === "dark" ? "切换浅色" : "切换深色"}
                  </AccountMenu.Item>
                  <AccountMenu.Separator className="my-1 border-t border-border/30" />
                  <AccountMenu.Item className={menuItem} onClick={() => void signOut()}><LogOut className="size-4" />退出登录</AccountMenu.Item>
                </AccountMenu.Popup>
              </AccountMenu.Positioner>
            </AccountMenu.Portal>
          </AccountMenu.Root>
        </div>
      </div>
    </header>
  );
}
