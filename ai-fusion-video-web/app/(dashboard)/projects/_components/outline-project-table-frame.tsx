"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { useReducedMotion } from "framer-motion";
import { RefreshCw, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

const FILTERS = [
  { key: "all", label: "全部" },
  { key: "processing", label: "处理中" },
  { key: "review", label: "待核对" },
  { key: "completed", label: "已完成" },
] as const;

export type ProjectFilter = (typeof FILTERS)[number]["key"];

export function ProjectToolbar({
  filter, counts, search, settingsOpen, refreshing,
  onFilter, onSearch, onToggleSettings, onRefresh,
}: {
  filter: ProjectFilter;
  counts: Record<ProjectFilter, number> | null;
  search: string;
  settingsOpen: boolean;
  refreshing: boolean;
  onFilter: (value: ProjectFilter) => void;
  onSearch: (value: string) => void;
  onToggleSettings: () => void;
  onRefresh: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 pb-2">
      <div role="group" aria-label="按项目状态筛选" className="flex w-full min-w-0 justify-between gap-2 overflow-x-auto [scrollbar-width:none] md:w-auto md:gap-6">
        {FILTERS.map(({ key, label }) => (
          <button
            key={key}
            type="button"
            aria-pressed={key === filter}
            onClick={(event) => {
              event.currentTarget.scrollIntoView({ block: "nearest", inline: "center" });
              onFilter(key);
            }}
            className={cn(
              "inline-flex min-h-10 shrink-0 cursor-pointer items-center gap-1 whitespace-nowrap border-b-2 text-sm transition-colors duration-150 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring motion-reduce:transition-none sm:gap-2",
              key === filter
                ? "border-foreground font-semibold text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {label}
            {counts && (
              <span aria-hidden="true" className="hidden text-xs font-normal tabular-nums text-muted-foreground min-[375px]:inline">{counts[key]}</span>
            )}
          </button>
        ))}
      </div>
      <div className="flex w-full min-w-0 items-center gap-2 md:w-auto">
        <div className="relative min-w-0 flex-1 md:w-48">
          <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-1 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input type="search" aria-label="搜索项目" placeholder="搜索项目" className="rounded-none border-0 border-b border-border/60 bg-transparent pr-1 pl-7"
            value={search} onChange={(event) => onSearch(event.target.value)} />
        </div>
        <Button variant="ghost" onClick={onToggleSettings} aria-expanded={settingsOpen}
          aria-controls={settingsOpen ? "project-replacement-settings" : undefined}>
          替换设置
        </Button>
        <Button variant="ghost" size="icon" aria-label="刷新项目大纲" title="刷新项目大纲" disabled={refreshing} onClick={onRefresh}>
          <RefreshCw aria-hidden="true" className={refreshing ? "animate-spin motion-reduce:animate-none" : undefined} />
        </Button>
      </div>
    </div>
  );
}

export const OUTLINE_PROJECT_COLUMNS = [
  "项目名称",
  "原文大纲",
  "替换方式",
  "替换稿",
] as const;

export function OutlineProjectTableFrame({
  initialProjectId = null,
  children,
}: {
  initialProjectId?: number | null;
  children: ReactNode;
}) {
  const reducedMotion = useReducedMotion();
  const bodyRef = useRef<HTMLDivElement>(null);
  const focusedProjectId = useRef<number | null>(null);
  useEffect(() => {
    if (initialProjectId === null || focusedProjectId.current === initialProjectId) return;
    const frame = requestAnimationFrame(() => {
      const project = bodyRef.current?.querySelector<HTMLElement>(`[data-project-id="${initialProjectId}"]`);
      if (!project) return;
      project.querySelector<HTMLAnchorElement>("[data-project-title]")?.focus({ preventScroll: true });
      project.scrollIntoView({ block: "start", inline: "nearest", behavior: reducedMotion ? "auto" : "smooth" });
      focusedProjectId.current = initialProjectId;
    });
    return () => cancelAnimationFrame(frame);
  }, [initialProjectId, reducedMotion]);
  useEffect(() => {
    const preventFileNavigation = (event: DragEvent) => {
      if (!event.dataTransfer?.types.includes("Files")) return;
      if (event.type === "dragover" && !event.defaultPrevented)
        event.dataTransfer.dropEffect = "none";
      event.preventDefault();
    };
    window.addEventListener("dragover", preventFileNavigation);
    window.addEventListener("drop", preventFileNavigation);
    return () => {
      window.removeEventListener("dragover", preventFileNavigation);
      window.removeEventListener("drop", preventFileNavigation);
    };
  }, []);
  return (
    <div ref={bodyRef} className="@container border-t border-border/40">
      <div data-slot="outline-sticky-header" aria-hidden="true"
        className="sticky top-0 z-20 hidden grid-cols-[23%_24%_29%_24%] border-b border-border/40 bg-background text-muted-foreground @4xl:grid">
        {OUTLINE_PROJECT_COLUMNS.map((label) => (
          <div key={label} className="px-3 py-2.5 text-xs font-medium first:pl-0">{label}</div>
        ))}
      </div>
      {children}
    </div>
  );
}
