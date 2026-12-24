"use client";

import { useEffect, useState } from "react";
import { useRouter, usePathname } from "next/navigation";
import {
  LayoutDashboard,
  FolderKanban,
  BookOpen,
  FileText,
  Film,
  Images,
  LogOut,
  Settings,
  ArrowLeft,
  ImagePlus,
  Video,
  PanelLeftClose,
  PanelLeftOpen,
  ChevronRight,
} from "lucide-react";
import { motion, AnimatePresence, useReducedMotion } from "framer-motion";
import { cn } from "@/lib/utils";
import { OverlayScrollArea } from "@/components/dashboard/overlay-scroll-area";
import { projectApi, type Project } from "@/lib/api/project";
import { toastApiError } from "@/lib/api/toast-api-error";
import { Button } from "@/components/ui/button";
import { useStudioLogout } from "./use-studio-logout";

// ========== 各模块的二级菜单配置 ==========

interface SidebarItem {
  key: string;
  label: string;
  icon: typeof LayoutDashboard;
  href: string;
  iconColor: string;
}

const projectDetailItems: SidebarItem[] = [
  { key: "", label: "概览", icon: LayoutDashboard, href: "", iconColor: "text-primary" },
  { key: "outlines", label: "大纲工具", icon: FileText, href: "/outlines", iconColor: "text-primary" },
  { key: "scripts", label: "剧本", icon: BookOpen, href: "/scripts", iconColor: "text-primary" },
  { key: "storyboards", label: "分镜", icon: Film, href: "/storyboards", iconColor: "text-primary" },
  { key: "assets", label: "资产", icon: Images, href: "/assets", iconColor: "text-primary" },
  // { key: "members", label: "成员", icon: Users, href: "/members", iconColor: "text-primary" },
  { key: "settings", label: "设置", icon: Settings, href: "/settings", iconColor: "text-primary" },
];

const assetItems: SidebarItem[] = [
  { key: "list", label: "全部资产", icon: Images, href: "/assets", iconColor: "text-primary" },
];

const generationItems: SidebarItem[] = [
  { key: "image", label: "生图", icon: ImagePlus, href: "/generate/image", iconColor: "text-primary" },
  { key: "video", label: "生视频", icon: Video, href: "/generate/video", iconColor: "text-primary" },
];

interface SidebarNavProps {
  /** 导航后回调，移动端抽屉用于关闭面板 */
  onNavigate?: () => void;
  /** 当前项目，未传入时组件会按路由自行加载 */
  project?: Project | null;
  /** 桌面端是否以图标栏形态收起 */
  collapsed?: boolean;
  /** 切换桌面端侧栏收起状态 */
  onCollapsedChange?: (collapsed: boolean) => void;
}

// ========== 侧边栏组件 ==========

export function SidebarNav({
  onNavigate,
  project: projectProp,
  collapsed = false,
  onCollapsedChange,
}: SidebarNavProps) {
  const router = useRouter();
  const reducedMotion = useReducedMotion();
  const pathname = usePathname();
  const projectMatch = pathname.match(/^\/projects\/(\d+)/);
  const projectId = projectMatch ? Number(projectMatch[1]) : null;
  const [projectLocalState, setProjectLocalState] = useState<{
    id: number;
    project: Project;
  } | null>(null);

  const signOut = useStudioLogout();

  // 若外部已传入 project，则不在组件内自行请求
  const project =
    projectProp !== undefined
      ? projectProp
      : projectLocalState?.id === projectId
        ? projectLocalState.project
        : null;

  useEffect(() => {
    if (projectProp !== undefined) return; // 由外部管理，跳过
    if (!projectId) return;

    let cancelled = false;
    projectApi.get(projectId)
      .then((projectData) => {
        if (!cancelled) {
          setProjectLocalState({ id: projectId, project: projectData });
        }
      })
      .catch((error) => {
        if (!cancelled) toastApiError(error, "加载项目信息失败");
      });

    return () => {
      cancelled = true;
    };
  }, [projectId, projectProp]);

  let items: SidebarItem[] = [];
  let sectionTitle = "";
  let backAction: (() => void) | null = null;

  if (projectId) {
    sectionTitle = project?.name || "加载中...";
    items = projectDetailItems.map((item) => ({
      ...item,
      href: `/projects/${projectId}${item.href}`,
    }));
    backAction = () => {
      router.push("/projects");
      onNavigate?.();
    };
  } else if (pathname.startsWith("/assets")) {
    sectionTitle = "资产";
    items = assetItems;
  } else if (pathname.startsWith("/generate")) {
    sectionTitle = "工具";
    items = generationItems;

  }

  const getIsActive = (href: string) => {
    if (projectId) {
      const basePath = `/projects/${projectId}`;
      if (href === basePath) return pathname === basePath;
      return pathname.startsWith(href);
    }
    return pathname === href;
  };

  const handleNav = (href: string) => {
    router.push(href);
    onNavigate?.();
  };

  const primaryItems = [
    { label: "工作台", href: "/dashboard", icon: LayoutDashboard },
    { label: "项目片单", href: "/projects", icon: FolderKanban },
  ];
  const contextualItems = items;

  return (
    <div className="qm-navigation flex h-full w-full flex-col border-r border-sidebar-border/40 text-sidebar-foreground [--muted:var(--sidebar-accent)] [--ring:var(--sidebar-ring)]">
      <OverlayScrollArea className="min-h-0 flex-1 [--foreground:var(--sidebar-foreground)]">
        <div className={cn("py-6", collapsed ? "px-3" : "px-4")}>
          {!collapsed && <p className="mb-3 px-3 text-xs font-semibold tracking-widest text-sidebar-foreground/80">创作空间</p>}
          <nav aria-label="主导航" className="space-y-1">
            {primaryItems.map((item) => {
              const Icon = item.icon;
              const active = pathname.startsWith(item.href);
              return (
                <button
                  key={item.href}
                  type="button"
                  onClick={() => handleNav(item.href)}
                  title={item.label}
                  aria-label={item.label}
                  aria-current={active ? "page" : undefined}
                  className={cn(
                    "relative flex h-10 w-full items-center rounded-xl border text-sm transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-sidebar-ring motion-reduce:transition-none",
                    collapsed ? "justify-center" : "gap-3 px-3",
                    active ? "border-transparent bg-sidebar-accent font-semibold text-sidebar-accent-foreground" : "border-transparent text-sidebar-foreground/90 hover:bg-sidebar-accent/60 hover:text-sidebar-foreground"
                  )}
                >
                  <Icon className="size-[18px] shrink-0" />
                  {!collapsed && <><span>{item.label}</span>{active && <ChevronRight className="ml-auto size-3 opacity-60" />}</>}
                </button>
              );
            })}
          </nav>
          {contextualItems.length > 0 && <div className="mt-6 border-t border-sidebar-border/40 pt-6">
            <AnimatePresence mode="wait">
              <motion.div
                key={sectionTitle}
                initial={{ opacity: 0, y: reducedMotion ? 0 : 6 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0 }}
                transition={{ duration: reducedMotion ? 0 : 0.2, ease: "easeOut" }}
              >
                {!collapsed && <div className="mb-3 px-3">
                  {backAction && <button type="button" onClick={backAction} className="mb-3 flex min-h-8 items-center gap-2 rounded-lg text-xs text-sidebar-foreground/70 transition-colors hover:text-sidebar-foreground focus-visible:outline-2 focus-visible:outline-sidebar-ring motion-reduce:transition-none"><ArrowLeft className="size-3" />全部项目</button>}
                  <p className="truncate text-xs font-medium text-sidebar-foreground/80">{projectId ? sectionTitle : pathname.startsWith("/dashboard") ? "洞察" : sectionTitle}</p>
                </div>}
                <nav aria-label="页面导航" className="space-y-1">
                  {contextualItems.map((item) => {
                    const Icon = item.icon;
                    const active = getIsActive(item.href);
                    return <button
                      key={item.key}
                      type="button"
                      onClick={() => handleNav(item.href)}
                      title={item.label}
                      aria-label={item.label}
                      aria-current={active ? "page" : undefined}
                      className={cn(
                        "flex min-h-10 w-full items-center rounded-xl border text-sm transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-sidebar-ring motion-reduce:transition-none",
                        collapsed ? "justify-center" : "gap-3 px-3 py-2",
                        active ? "border-transparent bg-sidebar-accent font-semibold text-sidebar-accent-foreground" : "border-transparent text-sidebar-foreground/90 hover:bg-sidebar-accent/60 hover:text-sidebar-foreground"
                      )}
                    ><Icon className="size-4 shrink-0" />{!collapsed && <><span>{item.label}</span>{active && <ChevronRight className="ml-auto size-3 shrink-0 opacity-60" />}</>}</button>;
                  })}
                </nav>
              </motion.div>
            </AnimatePresence>
          </div>}
        </div>
      </OverlayScrollArea>
      <div className={cn("flex shrink-0 items-center border-t border-sidebar-border/40 py-4", collapsed ? "flex-col gap-3 px-3" : "justify-between px-4")}>
        <Button aria-label="退出登录" title="退出登录" variant="ghost" size={collapsed ? "icon-sm" : "sm"} onClick={() => void signOut()}>
          <LogOut />{!collapsed && "退出登录"}
        </Button>
        {onCollapsedChange && <button type="button" onClick={() => onCollapsedChange(!collapsed)} title={collapsed ? "展开菜单栏" : "收起菜单栏"} aria-label={collapsed ? "展开菜单栏" : "收起菜单栏"} className="flex size-8 shrink-0 items-center justify-center rounded-xl text-sidebar-foreground/70 transition-colors hover:bg-sidebar-accent hover:text-sidebar-foreground focus-visible:outline-2 focus-visible:outline-sidebar-ring motion-reduce:transition-none">{collapsed ? <PanelLeftOpen className="size-4" /> : <PanelLeftClose className="size-4" />}</button>}
      </div>
    </div>
  );
}
