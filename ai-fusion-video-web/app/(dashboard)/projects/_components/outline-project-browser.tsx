"use client";

import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { ArrowLeft, ChevronRight, FolderOpen, Loader2, Plus, RefreshCw, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import type { Project } from "@/lib/api/project";
import {
  isOutlineJobActive,
  OUTLINE_JOB_LABELS,
  type OutlineWorkflowRow,
} from "@/lib/api/outline-workflow";
import { OutlineProjectDetail, type OutlineProjectDetailProps } from "./outline-project-detail";

interface OutlineProjectBrowserProps extends Omit<OutlineProjectDetailProps, "project" | "number" | "row" | "busy"> {
  initialProjectId?: number | null;
  projects: Project[];
  rows: OutlineWorkflowRow[];
  busyIds: number[];
  loading: boolean;
  total: number;
  search: string;
  onSearchChange: (value: string) => void;
  onCreate: () => void;
  onRefresh: () => Promise<void>;
}

function projectStatus(row: OutlineWorkflowRow | undefined, busy: boolean) {
  if (busy) return "正在处理文件";
  const activeJob = [row?.original, row?.replacement].find((job) => isOutlineJobActive(job));
  if (activeJob) return OUTLINE_JOB_LABELS[activeJob.status];
  if (row?.replacement) return `新稿 · ${OUTLINE_JOB_LABELS[row.replacement.status]}`;
  if (row?.original) return `原稿 · ${OUTLINE_JOB_LABELS[row.original.status]}`;
  return "等待导入原稿";
}

export function OutlineProjectBrowser({
  initialProjectId = null,
  projects,
  rows,
  busyIds,
  loading,
  total,
  search,
  onSearchChange,
  onCreate,
  onRefresh,
  ...detailProps
}: OutlineProjectBrowserProps) {
  const reducedMotion = useReducedMotion();
  const browserRef = useRef<HTMLDivElement>(null);
  const detailRef = useRef<HTMLDivElement>(null);
  const [selectedId, setSelectedId] = useState<number | null>(initialProjectId);
  const [mobileDetailOpen, setMobileDetailOpen] = useState(initialProjectId !== null);
  const selectedProject = projects.find((project) => project.id === selectedId) ?? projects[0];
  const byProject = new Map(rows.map((row) => [row.projectId, row]));

  const focusMobileView = (detail: boolean) => {
    requestAnimationFrame(() => {
      const browser = browserRef.current;
      if (!browser || browser.clientWidth >= 768) return;
      const target = detail
        ? detailRef.current
        : browser.querySelector<HTMLButtonElement>('[data-project-selector][aria-pressed="true"]');
      target?.focus({ preventScroll: true });
      browser.scrollIntoView({ block: "start", behavior: reducedMotion ? "auto" : "smooth" });
    });
  };

  // Keep files dropped outside the upload target from navigating away from the app.
  useEffect(() => {
    const preventFileNavigation = (event: DragEvent) => {
      if (!event.dataTransfer?.types.includes("Files")) return;
      if (event.type === "dragover" && !event.defaultPrevented) event.dataTransfer.dropEffect = "none";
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
    <div ref={browserRef} className="@container scroll-mt-4" data-project-browser>
      <div className="grid min-w-0 items-start gap-6 @3xl:grid-cols-[15rem_minmax(0,1fr)] @5xl:grid-cols-[16rem_minmax(0,1fr)]">
        <aside
          aria-label="项目列表"
          className={cn(
            "min-w-0 space-y-4 @3xl:border-r @3xl:border-border/20 @3xl:pr-6",
            mobileDetailOpen && selectedProject ? "hidden @3xl:block" : "block",
          )}
        >
          <div className="flex items-center justify-between gap-3">
            <p className="text-sm font-semibold">全部项目 <span className="ml-1 font-mono text-xs font-normal text-muted-foreground">{total}</span></p>
            <Button variant="ghost" size="icon-sm" aria-label="刷新项目大纲" onClick={() => void onRefresh()}>
              <RefreshCw />
            </Button>
          </div>
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              aria-label="搜索项目"
              placeholder="搜索项目…"
              className="rounded-lg bg-card pl-9"
              value={search}
              onChange={(event) => onSearchChange(event.target.value)}
            />
          </div>
          <Button variant="outline" className="w-full" onClick={onCreate}>
            <Plus />新建项目
          </Button>
          {loading ? (
            <p role="status" className="flex items-center gap-2 py-6 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin motion-reduce:animate-none" />正在加载项目
            </p>
          ) : projects.length ? (
            <ul className="space-y-2" aria-label="选择项目">
              {projects.map((project, index) => {
                const selected = selectedProject?.id === project.id;
                const row = byProject.get(project.id);
                const busy = busyIds.includes(project.id);
                const running = busy || isOutlineJobActive(row?.original) || isOutlineJobActive(row?.replacement);
                return (
                  <li key={project.id}>
                    <button
                      type="button"
                      data-project-selector={project.id}
                      aria-pressed={selected}
                      onClick={() => {
                        setSelectedId(project.id);
                        setMobileDetailOpen(true);
                        focusMobileView(true);
                      }}
                      className={cn(
                        "flex w-full items-start gap-3 rounded-xl border p-3 text-left text-sm transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring motion-reduce:transition-none",
                        selected
                          ? "border-primary/25 bg-primary/5 text-primary"
                          : "border-transparent text-muted-foreground hover:border-border/30 hover:bg-card",
                      )}
                    >
                      <span className="pt-0.5 font-mono text-xs tabular-nums text-muted-foreground">{String(index + 1).padStart(2, "0")}</span>
                      <span className="min-w-0 flex-1 space-y-1">
                        <span className={cn("block break-words text-balance leading-6", selected && "font-semibold")}>{project.name}</span>
                        <span className="flex items-center gap-1.5 text-xs leading-5 text-muted-foreground">
                          {running && <Loader2 className="size-3 shrink-0 animate-spin motion-reduce:animate-none" />}
                          {projectStatus(row, busy)}
                        </span>
                      </span>
                      <ChevronRight className={cn("mt-1 size-3.5 shrink-0", selected ? "text-primary" : "text-muted-foreground/40")} />
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="py-6 text-sm leading-6 text-muted-foreground">{search ? "没有找到匹配的项目" : "新建项目，或上传视频开始提取。"}</p>
          )}
        </aside>

        <div
          ref={detailRef}
          role="region"
          aria-label={selectedProject ? `${selectedProject.name}的项目详情` : "项目详情"}
          tabIndex={-1}
          className={cn("min-w-0 outline-none", mobileDetailOpen ? "block" : "hidden @3xl:block")}
        >
          {selectedProject && (
            <div className="mb-4 @3xl:hidden">
              <Button variant="ghost" onClick={() => {
                setMobileDetailOpen(false);
                focusMobileView(false);
              }}>
                <ArrowLeft />返回项目列表
              </Button>
            </div>
          )}
          <AnimatePresence mode="wait" initial={false}>
            {selectedProject ? (
              <motion.div
                key={selectedProject.id}
                initial={{ opacity: 0, y: reducedMotion ? 0 : 8 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: reducedMotion ? 0 : -4 }}
                transition={{ duration: reducedMotion ? 0 : 0.18, ease: [0.25, 0.46, 0.45, 0.94] }}
                className="min-w-0"
              >
                <OutlineProjectDetail
                  project={selectedProject}
                  number={projects.indexOf(selectedProject) + 1}
                  row={byProject.get(selectedProject.id)}
                  busy={busyIds.includes(selectedProject.id)}
                  {...detailProps}
                />
              </motion.div>
            ) : (
              <div className="flex min-h-80 flex-col items-center justify-center gap-4 rounded-xl border border-dashed border-border/30 p-6 text-center">
                <FolderOpen className="size-8 text-muted-foreground/40" />
                <div className="space-y-2">
                  <h2 className="text-base font-medium">{loading ? "准备项目工作区" : search ? "没有匹配的项目" : "你的故事，从这里开始"}</h2>
                  <p className="max-w-xs text-sm leading-6 text-muted-foreground">{search ? "尝试其他名称，或清空搜索查看全部项目。" : "选择一个项目，在这里管理原稿、替换要求与生成结果。"}</p>
                </div>
              </div>
            )}
          </AnimatePresence>
        </div>
      </div>
    </div>
  );
}
