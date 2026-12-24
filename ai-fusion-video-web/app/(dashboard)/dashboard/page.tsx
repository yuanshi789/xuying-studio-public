"use client";

import { useEffect, useState } from "react";
import { FileText } from "lucide-react";
import { Button } from "@/components/ui/button";
import { AutomaticReplacement, type ReplacementSource } from "@/components/outline-workflow/automatic-replacement";
import { OutlineJobDialog } from "@/components/outline-workflow/outline-job-dialog";
import { projectApi, type Project } from "@/lib/api/project";
import { outlineWorkflowApi, type OutlineWorkflowRow } from "@/lib/api/outline-workflow";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { useExtractionUploadState } from "@/components/outline-workflow/extraction-upload-provider";
import { ExtractionComposer } from "./_components/extraction-composer";
import { RecentProjectPanel } from "./_components/recent-project-panel";
import { ExtractionTaskList } from "./_components/extraction-task-list";
import { OutlineLivePreview } from "@/components/outline-workflow/outline-live-preview";

export default function DashboardPage() {
  const [automatic, setAutomatic] = useState<ReplacementSource | null>(null);
  const [preview, setPreview] = useState<{ id: string; name: string } | null>(null);
  const upload = useExtractionUploadState();
  const [projects, setProjects] = useState<Project[]>([]);
  const [rows, setRows] = useState<OutlineWorkflowRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const jobId = upload.job?.id;
  const jobStatus = upload.job?.status;

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const refresh = async () => {
      try {
        const [nextProjects, nextRows] = await Promise.all([
          projectApi.list(),
          outlineWorkflowApi.rows(controller.signal),
        ]);
        if (!active) return;
        const updated = new Map(nextRows.map(({ projectId, original, replacement }) => [
          projectId, Math.max(...[original, replacement].map((job) => job ? Date.parse(job.updatedAt) : 0)),
        ]));
        const lastEdit = (project: Project) => Math.max(updated.get(project.id) ?? 0, Date.parse(project.updateTime));
        setProjects([...nextProjects].sort((a, b) => lastEdit(b) - lastEdit(a)));
        setRows(nextRows);
        setError(null);
      } catch (cause: unknown) {
        if (active) setError(getApiErrorMessage(cause));
      } finally {
        if (active) {
          setLoading(false);
          timer = setTimeout(refresh, 5000);
        }
      }
    };
    void refresh();
    return () => {
      active = false;
      controller.abort();
      clearTimeout(timer);
    };
  }, [refreshKey, jobId, jobStatus]);

  const refresh = () => setRefreshKey((key) => key + 1);
  const current = rows.find((row) => row.projectId === upload.job?.projectId);
  return (
    <div className="@container space-y-6">
      <ExtractionComposer />
      <ExtractionTaskList projects={projects} rows={rows} loading={loading} error={error} />
      {jobId && jobStatus && !["draft", "cancelled"].includes(jobStatus) && !upload.busy && (
        <section className="min-w-0 border-y border-border/40 py-5 sm:py-6" aria-label="大纲内容">
          <div className="mb-5 flex flex-wrap items-center justify-between gap-3 border-b border-border/30 pb-4">
            <h2 className="flex items-center gap-2 text-base font-semibold"><FileText className="size-4 text-primary" />当前大纲</h2>
            {jobStatus === "completed" && current?.original?.id === jobId && (
              <Button onClick={() => setAutomatic({ projectId: current.projectId, name: upload.title, originalJobId: jobId })}>
                自动替换
              </Button>
            )}
          </div>
          <OutlineLivePreview key={jobId} jobId={jobId} status={jobStatus} />
        </section>
      )}
      <RecentProjectPanel projects={projects} rows={rows} loading={loading} error={error}
        onPreview={(id, name) => setPreview({ id, name })}
        onAuto={setAutomatic} onRefresh={() => { setLoading(true); refresh(); }} />
      {automatic && <AutomaticReplacement source={automatic} row={rows.find((row) => row.projectId === automatic.projectId)}
        busy={upload.uploadingProjectIds.includes(automatic.projectId)} onClose={() => setAutomatic(null)}
        onCreated={(job) => {
          setPreview({ id: job.id, name: automatic.name });
          setAutomatic(null);
          refresh();
        }} />}
      <OutlineJobDialog jobId={preview?.id ?? null} projectName={preview?.name ?? ""}
        onClose={() => setPreview(null)} onChanged={refresh} />
    </div>
  );
}
