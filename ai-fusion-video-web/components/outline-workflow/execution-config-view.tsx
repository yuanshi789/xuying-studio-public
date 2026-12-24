"use client";

import type { OutlineExecutionManifest, OutlineExecutionRole } from "@/lib/api/outline-execution";

const roleLabels = {
  videoReader: "读取视频",
  outlineWriter: "生成正文",
  coreWriter: "核心事件与人物",
  mapping: "识别替换规则",
  complexWriter: "情节替换",
  compactReviewer: "复杂情节检查",
} as const;

function effortLabel(role: OutlineExecutionRole) {
  return role.requestedEffort === "provider_default" ? "默认强度" : role.requestedEffort.toUpperCase();
}

function modelLabel(role: OutlineExecutionRole) {
  if (role.model.toLowerCase().startsWith("gemini")) return "Gemini";
  if (role.model.toLowerCase().startsWith("gpt")) return "GPT";
  return role.model;
}

export function ExecutionConfigView({ value }: { value?: OutlineExecutionManifest }) {
  if (!value) return null;
  const desktop = value.engine === "codex-app-server";
  const writer = value.roles.outlineWriter ?? value.roles.complexWriter;
  const summary = value.roles.videoReader && writer
    ? `${modelLabel(value.roles.videoReader)} 读取 · ${modelLabel(writer)} 生成 · ${effortLabel(writer)}`
    : writer ? `${modelLabel(writer)} 替换 · ${effortLabel(writer)}` : "执行配置";
  return <details className="text-xs text-muted-foreground">
    <summary className="w-fit cursor-pointer rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">{summary}</summary>
    <dl className="mt-3 space-y-2 leading-6">
      {Object.entries(value.roles).map(([name, role]) => role && <div key={name} className="flex flex-wrap gap-x-3">
        <dt>{roleLabels[name as keyof typeof roleLabels]}</dt>
        <dd>{role.model} · {effortLabel(role)}{role.requestedEffort !== role.effectiveEffort && `（实际发送 ${role.effectiveEffort}）`}</dd>
      </div>)}
      <div className="flex flex-wrap gap-x-3"><dt>运行方式</dt><dd>{desktop ? "服务器 Codex 工作流" : "模型 API 工作流"}</dd></div>
      {writer && <>
        <div className="flex flex-wrap gap-x-3"><dt>模型网址</dt><dd>{writer.providerOrigin}</dd></div>
        <div className="flex flex-wrap gap-x-3"><dt>网络路由</dt><dd>{writer.networkRoute === "direct_https" ? "HTTPS 直连" : "HTTP 代理"}</dd></div>
      </>}
      {value.media && <div className="flex flex-wrap gap-x-3"><dt>视频参数</dt><dd>{desktop
        ? value.media.input === "original-and-rule-workbooks" ? "原文大纲与替换表"
          : value.media.input === "server-local-original-png-and-asr" ? "原视频画面与语音转写（抽样画面）" : "完整原视频与音轨"
        : <>已请求 {value.media.requestedFps} fps / HIGH，供应商采样未验证</>}</dd></div>}
      <div className="flex flex-wrap gap-x-3"><dt>配置核对</dt><dd>{desktop ? "配置来自服务器 Codex 执行任务"
        : value.gatewayObservations.length ? "网关已返回实际请求配置" : "等待实际请求响应"}</dd></div>
      <div className="flex flex-wrap gap-x-3"><dt>执行版本</dt><dd className="break-all">{value.planVersion ?? value.profile} · {value.runtimeFingerprint.slice(0, 12)}</dd></div>
    </dl>
  </details>;
}
