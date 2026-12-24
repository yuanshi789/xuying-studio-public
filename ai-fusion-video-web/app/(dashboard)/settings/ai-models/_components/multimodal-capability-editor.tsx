"use client";

import { Checkbox } from "@/components/ui/checkbox";
import type {
  MultimodalInputTransport,
  MultimodalInputTransports,
  MultimodalInputType,
} from "@/lib/api/ai-model";

const INPUT_TYPE_OPTIONS = [
  { value: "image", label: "图片" },
  { value: "video", label: "视频" },
  { value: "audio", label: "音频" },
  { value: "file", label: "文件" },
] satisfies Array<{ value: MultimodalInputType; label: string }>;

const TRANSPORT_OPTIONS = [
  { value: "base64", label: "Base64", description: "随请求发送文件" },
  { value: "url", label: "URL", description: "发送可访问的文件地址" },
] satisfies Array<{ value: MultimodalInputTransport; label: string; description: string }>;

interface MultimodalCapabilityEditorProps {
  inputTypes: MultimodalInputType[];
  transports: MultimodalInputTransports;
  onChange: (inputTypes: MultimodalInputType[], transports: MultimodalInputTransports) => void;
}

export function MultimodalCapabilityEditor({
  inputTypes,
  transports,
  onChange,
}: MultimodalCapabilityEditorProps) {
  const toggleType = (type: MultimodalInputType) => {
    if (inputTypes.includes(type)) {
      const nextTransports = { ...transports };
      delete nextTransports[type];
      onChange(inputTypes.filter((item) => item !== type), nextTransports);
      return;
    }
    onChange([...inputTypes, type], { ...transports, [type]: ["base64"] });
  };

  const toggleTransport = (type: MultimodalInputType, transport: MultimodalInputTransport) => {
    const current = transports[type] ?? [];
    const next = current.includes(transport)
      ? current.filter((item) => item !== transport)
      : [...current, transport];
    if (!next.length) return;
    onChange(inputTypes, { ...transports, [type]: next });
  };

  return (
    <fieldset className="min-w-0 space-y-3">
      <legend className="text-xs text-muted-foreground">支持的输入（除文本外）</legend>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
        {INPUT_TYPE_OPTIONS.map(({ value, label }) => (
          <label key={value} className="inline-flex cursor-pointer items-center gap-2 text-sm">
            <Checkbox checked={inputTypes.includes(value)} onCheckedChange={() => toggleType(value)} />
            {label}
          </label>
        ))}
      </div>
      {INPUT_TYPE_OPTIONS.filter(({ value }) => inputTypes.includes(value)).map(({ value: type, label }) => (
        <div key={type} role="group" aria-label={`${label}传入方式`}
          className="flex flex-wrap items-center gap-x-5 gap-y-2 text-xs">
          <span className="text-muted-foreground">{label}传入方式</span>
          {TRANSPORT_OPTIONS.map((transport) => (
            <label key={transport.value} title={transport.description} className="inline-flex cursor-pointer items-center gap-2">
              <Checkbox
                checked={(transports[type] ?? []).includes(transport.value)}
                onCheckedChange={() => toggleTransport(type, transport.value)}
              />
              {transport.label}
            </label>
          ))}
        </div>
      ))}
      <p className="text-xs leading-5 text-muted-foreground">仅勾选模型支持的类型。本机提取大纲需要图片或视频的 Base64 输入。</p>
    </fieldset>
  );
}
