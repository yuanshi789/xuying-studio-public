"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm-dialog";
import { MainContentFrame } from "@/components/dashboard/main-content-frame";
import { NewOutlineProject } from "./_components/new-outline-project";
import { AutomaticReplacement, ModelSetupHint, type ReplacementSource } from "@/components/outline-workflow/automatic-replacement";
import { useOutlineModels } from "@/components/outline-workflow/use-outline-models";
import { useExtractionUploadState } from "@/components/outline-workflow/extraction-upload-provider";
import {
  WorkflowSettings,
  validTolerance,
} from "@/components/outline-workflow/workflow-settings";
import { OutlineJobDialog } from "@/components/outline-workflow/outline-job-dialog";
import { projectApi, type Project } from "@/lib/api/project";
import {
  isOutlineJobActive,
  outlineWorkflowApi,
  type OutlineJobSummary,
  type OutlineWorkflowRow,
} from "@/lib/api/outline-workflow";
import { OutlineProjectTable } from "./_components/outline-project-table";
import { ProjectToolbar, type ProjectFilter } from "./_components/outline-project-table-frame";
import { DeleteProjectDialog } from "./_components/delete-project-dialog";
import { useWorkflowProjects } from "./_components/use-workflow-projects";

function projectStatus(row: OutlineWorkflowRow | undefined, uploading: boolean): Exclude<ProjectFilter, "all"> | null {
  if (uploading) return "processing";
  if (!row) return null;
  const { original, replacement } = row;
  // 重新导入后保留旧稿下载，但片单进度以当前原稿为准。
  const stale = original && replacement?.sourceJobId && replacement.sourceJobId !== original.id;
  const job = stale ? original : replacement ?? original;
  if (job?.mappingReviewRequired || job?.status === "needs_review") return "review";
  if (isOutlineJobActive(job)) return "processing";
  return job?.status === "completed" ? "completed" : null;
}

function ProjectsContent({ initialProjectId, create }: { initialProjectId: number | null; create: boolean }) {
  const router = useRouter();
  const data = useWorkflowProjects();
  const [automatic, setAutomatic] = useState<ReplacementSource | null>(null);
  const upload = useExtractionUploadState();
  const busyIds = [
    ...data.busyIds,
    ...Object.values(upload.jobActions.pending).map((value) => value.projectId),
    ...upload.uploadingProjectIds,
  ];
  const localJobs = new Map(upload.sessions.flatMap((session) => session.job ? [[session.job.id, session.job] as const] : []));
  const rows = data.rows.map((row) => {
    const local = row.original && localJobs.get(row.original.id);
    return local && Date.parse(local.updatedAt) > Date.parse(row.original!.updatedAt)
      ? { ...row, original: local }
      : row;
  });
  const models = useOutlineModels("replace");
  const { confirm } = useConfirm();
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<ProjectFilter>("all");
  const [refreshing, setRefreshing] = useState(false);
  const [showCreate, setShowCreate] = useState(create);
  const [deleteProject, setDeleteProject] = useState<Project | null>(null);
  const [showSettings, setShowSettings] = useState(false);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const previewProjectId = rows.find((row) => row.original?.id === previewId || row.replacement?.id === previewId)?.projectId;
  const previewProjectName = data.projects.find((project) => project.id === previewProjectId)?.name ?? "";
  const [tolerance, setTolerance] = useState("10");
  const byProject = new Map(rows.map((row) => [row.projectId, row]));
  const uploading = new Map(upload.sessions.flatMap((session) =>
    session.busy && session.projectId !== null
      ? [[session.projectId, session.queued ? "等待上传" : `上传中 ${Math.round(session.percent)}%`] as const]
      : [],
  ));
  const query = search.trim().toLowerCase();
  const empty = !data.loading && !data.error && !data.projects.length && !query && filter === "all";
  const counts = { all: 0, processing: 0, review: 0, completed: 0 };
  const projects = data.projects.filter((project) => {
    if (query && !project.name.toLowerCase().includes(query) && !project.description?.toLowerCase().includes(query)) return false;
    const status = projectStatus(byProject.get(project.id), uploading.has(project.id));
    counts.all++;
    if (status) counts[status]++;
    return filter === "all" || status === filter;
  });
  const refresh = async () => {
    setRefreshing(true);
    try { await data.refresh(); }
    finally { setRefreshing(false); }
  };
  const remove = async (project: Project) => {
    setDeleteProject(null);
    await data.perform(
      project.id,
      async () => {
        await projectApi.delete(project.id);
        upload.forgetProject(project.id);
      },
      "项目已删除",
    );
  };
  const discard = async (job: OutlineJobSummary) => {
    if (
      await confirm({
        title: "放弃此次上传",
        description:
          "结束未完成的上传任务。已上传的视频保留至少 24 小时，之后按每日计划清理。",
        confirmText: "放弃上传",
      })
    ) {
      await data.perform(
        job.projectId,
        async () => {
          const next = await outlineWorkflowApi.discard(job.id);
          upload.syncJob(next);
        },
        "已放弃上传，视频将按每日计划清理",
      );
    }
  };
  return (
    <MainContentFrame>
      <div className="min-w-0">
        <header className="flex flex-wrap items-center justify-between gap-2 pb-4 sm:pb-5">
          <h1 className="studio-page-title">项目片单</h1>
          <div className="flex items-center gap-2">
            {!empty && <Button variant="ghost" nativeButton={false} render={<Link href="/dashboard" />}>提取大纲</Button>}
            <Button onClick={() => setShowCreate(true)}>新建项目</Button>
          </div>
        </header>
        {(!empty || showSettings || !validTolerance(tolerance)) && (
          <ProjectToolbar
            filter={filter}
            counts={data.loading ? null : counts}
            search={search}
            refreshing={data.loading || refreshing}
            settingsOpen={showSettings}
            onSearch={setSearch}
            onFilter={setFilter}
            onToggleSettings={() => setShowSettings(!showSettings)}
            onRefresh={() => void refresh()}
          />
        )}
        {!data.loading && <p className="sr-only" role="status">当前显示 {projects.length} 个项目</p>}
        {showSettings && (
          <div id="project-replacement-settings" className="border-t border-border/40 py-4">
            <WorkflowSettings
              id="replacement"
              label="替换模型"
              models={models.models}
              modelId={models.modelId}
              onModelChange={models.setModelId}
              tolerance={tolerance}
              onToleranceChange={setTolerance}
              disabled={models.loading}
            />
          </div>
        )}
        {!models.loading && !models.models.length && !models.error && (showSettings || projects.length > 0) && (
          <div className="py-3"><ModelSetupHint mode="替换" /></div>
        )}
        {models.error && (
          <p role="alert" className="py-2 text-sm text-destructive">
            {models.error}
          </p>
        )}
        {!validTolerance(tolerance) && (
          <p role="alert" className="py-2 text-sm text-destructive">
            字数浮动请输入 0–99 的整数。
          </p>
        )}
        {data.error && (
          <p role="alert" className="py-2 text-sm text-destructive">
            {data.error}
          </p>
        )}
        {data.loading ? (
          <div role="status" className="flex justify-center gap-2 py-20 text-sm text-muted-foreground">
            <Loader2 className="size-5 animate-spin motion-reduce:animate-none" />
            正在加载项目
          </div>
        ) : projects.length ? (
          <OutlineProjectTable
            initialProjectId={initialProjectId}
            projects={projects}
            byProject={byProject}
            uploading={uploading}
            busyIds={busyIds}
            actionErrors={data.actionErrors}
            onDismissError={data.dismissError}
            replacementReady={!!models.modelId && validTolerance(tolerance)}
            onUpload={(project, kind, file) =>
              data.upload(
                project,
                kind,
                file,
                models.modelId,
                Number(tolerance),
              )
            }
            onAuto={setAutomatic}
            onPreview={setPreviewId}
            onJobChanged={data.refresh}
            onDiscard={(job) => void discard(job)}
            onDelete={setDeleteProject}
          />
        ) : data.error && !data.projects.length ? null : (
          <div className="space-y-4 border-t border-border/40 py-16 text-center">
            <p role="status" className="text-sm leading-6 text-muted-foreground">
              {query ? "没有找到匹配的项目" : filter !== "all" ? "当前状态下没有项目" : "片单里还没有项目。新建项目时可以导入原文大纲。"}
            </p>
            {query || filter !== "all" ? (
              <Button variant="outline" onClick={() => { setSearch(""); setFilter("all"); }}>清除筛选</Button>
            ) : (
              <Button variant="outline" nativeButton={false} render={<Link href="/dashboard" />}>从视频提取大纲</Button>
            )}
          </div>
        )}
        <DeleteProjectDialog
          projectName={deleteProject?.name ?? null}
          onCancel={() => setDeleteProject(null)}
          onConfirm={() => { if (deleteProject) void remove(deleteProject); }}
        />
        {showCreate && <NewOutlineProject
          onClose={() => { setShowCreate(false); if (create) router.replace("/projects"); }}
          onRefresh={data.refresh}
          onCreated={(id) => {
            setSearch("");
            setFilter("all");
            setShowCreate(false);
            void data.refresh();
            router.replace(`/projects?project=${id}`);
          }}
        />}
        {automatic && <AutomaticReplacement
          source={automatic}
          row={byProject.get(automatic.projectId)}
          busy={busyIds.includes(automatic.projectId)}
          initialModel={models.modelId}
          initialTolerance={tolerance}
          onClose={() => setAutomatic(null)}
          onCreated={(job) => {
            setAutomatic(null);
            setPreviewId(job.id);
            void data.refresh();
          }}
        />}
        <OutlineJobDialog
          jobId={previewId}
          projectName={previewProjectName}
          onClose={() => setPreviewId(null)}
          onChanged={data.refresh}
        />
      </div>
    </MainContentFrame>
  );
}

function ProjectsRoute() {
  const searchParams = useSearchParams();
  const projectId = Number(searchParams.get("project"));
  const initialProjectId = Number.isSafeInteger(projectId) && projectId > 0 ? projectId : null;
  const create = searchParams.get("create") === "1";
  return <ProjectsContent key={create ? "new" : initialProjectId ?? "all-projects"} initialProjectId={initialProjectId} create={create} />;
}

export default function ProjectsPage() {
  return (
    <Suspense fallback={
      <MainContentFrame>
        <p role="status" className="py-6 text-sm text-muted-foreground">正在加载项目大纲…</p>
      </MainContentFrame>
    }>
      <ProjectsRoute />
    </Suspense>
  );
}
