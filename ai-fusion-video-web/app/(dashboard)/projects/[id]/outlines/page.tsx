"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowRight, FileSpreadsheet, Film, Repeat2 } from "lucide-react";
import { MainContentFrame } from "@/components/dashboard/main-content-frame";
import { useProject } from "../project-context";

export default function OutlineToolsPage() {
  const { id } = useParams();
  const { project } = useProject();
  const tools = [
    {
      route: "extract",
      title: "从视频整理原文",
      icon: Film,
      input: "全集视频 / 视频文件夹",
      description: "上传视频文件夹，服务器自动提取、审校并导出逐集大纲。",
      action: "进入原文提取",
    },
    {
      route: "replace",
      title: "基于原稿生成新故事",
      icon: Repeat2,
      input: "原文大纲 / 替换表",
      description: "在项目表上传替换表，自动生成并审校替换后的大纲。",
      action: "进入替换改写",
    },
  ];
  return (
    <MainContentFrame width="full">
      <div className="space-y-6">
        <header className="flex flex-wrap items-end justify-between gap-4 border-b border-border/30 pb-5">
          <div>
            <p className="mb-3 text-xs text-muted-foreground">大纲工作室</p>
            <h1 className="qm-work-title break-words text-3xl text-primary sm:text-4xl">{project?.name ?? "当前作品"}</h1>
          </div>
          <p className="text-sm text-muted-foreground">选一个起点，继续这部作品。</p>
        </header>
        <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1.6fr)_minmax(18rem,1fr)]">
          <section aria-labelledby="outline-start-title">
            <div className="border-b border-border/30 pb-4">
              <h2 id="outline-start-title" className="text-sm font-semibold">创作起点</h2>
            </div>
            <div className="divide-y divide-border/20">
              {tools.map((tool) => (
                <Link
                  key={tool.route}
                  href={tool.route === "extract" ? "/dashboard" : `/projects?project=${encodeURIComponent(String(id))}`}
                  className="group grid gap-4 rounded-xl px-3 py-6 transition-colors hover:bg-primary/5 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring motion-reduce:transition-none sm:grid-cols-[2.5rem_minmax(0,1fr)_auto] sm:gap-5 sm:py-8"
                >
                  <tool.icon className="mt-1 size-6 text-primary" />
                  <div className="min-w-0">
                    <p className="text-xs text-muted-foreground">{tool.input}</p>
                    <h3 className="qm-work-title mt-2 text-2xl">{tool.title}</h3>
                    <p className="mt-2 max-w-lg text-sm leading-7 text-muted-foreground">{tool.description}</p>
                    <span className="mt-5 inline-flex items-center gap-2 text-sm font-medium text-primary">
                      {tool.action}
                    </span>
                  </div>
                  <ArrowRight className="size-5 self-center text-muted-foreground transition-transform duration-150 group-hover:translate-x-1 group-hover:text-primary motion-reduce:transition-none" />
                </Link>
              ))}
            </div>
          </section>
          <aside className="space-y-5 rounded-xl border border-border/30 bg-card p-5 sm:p-6" aria-labelledby="outline-delivery-title">
            <FileSpreadsheet className="size-5 text-primary" />
            <div>
              <h2 id="outline-delivery-title" className="qm-work-title text-xl">成稿与交付</h2>
              <p className="mt-2 text-sm leading-7 text-muted-foreground">自动修订并复核，按你的模板导出 Excel。</p>
            </div>
            <dl className="divide-y divide-border/30 border-y border-border/30">
              {[
                ["逐集大纲", "剧情简介、剧情梗概、本集内容"],
                ["核心事件", "涉及集数、关键人物、推动作用"],
                ["核心人物", "身份关系、人物特征、行动与结局"],
              ].map(([title, description]) => (
                <div key={title} className="space-y-2 py-4">
                  <dt className="text-sm font-medium">{title}</dt>
                  <dd className="text-xs leading-relaxed text-muted-foreground">{description}</dd>
                </div>
              ))}
            </dl>
            <p className="text-xs leading-relaxed text-muted-foreground">已生成的稿件在项目表中查看和下载。</p>
          </aside>
        </div>
      </div>
    </MainContentFrame>
  );
}
