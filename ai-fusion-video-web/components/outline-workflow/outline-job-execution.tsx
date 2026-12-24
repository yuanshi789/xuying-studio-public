import type { OutlineJobSummary } from "@/lib/api/outline-workflow";
import { ExecutionConfigView } from "./execution-config-view";

/** 任务冻结的模型标识独立于运行中间文件，完成清理后仍可查看。 */
export function OutlineJobExecution({ job }: { job: OutlineJobSummary }) {
  if (!job.executionModel && !job.executionSourceModel && !job.executionManifest) return null;
  return (
    <section aria-label="本次任务模型" className="space-y-3">
      <dl className="flex flex-wrap gap-x-6 gap-y-3 text-sm leading-6">
        {job.executionSourceModel && (
          <div className="min-w-0">
            <dt className="text-muted-foreground">视频读取</dt>
            <dd className="break-all font-medium text-foreground">{job.executionSourceModel}</dd>
          </div>
        )}
        {job.executionModel && (
          <div className="min-w-0">
            <dt className="text-muted-foreground">{job.kind === "original" ? "大纲生成" : "大纲替换"}</dt>
            <dd className="break-all font-medium text-foreground">
              {job.executionModel}
              {job.executionEffort && <span className="ml-2 font-normal text-muted-foreground">
                {job.executionEffort === "provider_default" ? "供应方默认强度" : job.executionEffort.toUpperCase()}
              </span>}
            </dd>
          </div>
        )}
      </dl>
      <ExecutionConfigView value={job.executionManifest} />
    </section>
  );
}
