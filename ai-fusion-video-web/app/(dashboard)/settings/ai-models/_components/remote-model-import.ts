import { getApiErrorMessage } from "@/lib/api/api-error";
import type { AiModelCreateReq, ModelPreset, RemoteModel } from "@/lib/api/ai-model";

export function modelDiscoveryError(cause: unknown) {
  const message = getApiErrorMessage(cause);
  const status = message.match(/HTTP\s+(\d{3})/)?.[1];
  if (status === "401") return "密钥验证失败（HTTP 401），请检查 API 密钥。";
  if (status === "403") return "密钥无权读取模型列表（HTTP 403）。";
  if (status === "404") return "找不到模型列表（HTTP 404），请检查服务地址和 /v1 设置。";
  if (status === "429") return "请求过于频繁（HTTP 429），请稍后重试。";
  if (status) return `服务返回 HTTP ${status}，请稍后重试。`;
  if (/超时|timeout|timed out/i.test(message)) return "拉取超时，请检查网络或代理。";
  if (message.includes("New API 实际网关地址")) return "请先填写 New API 实际网关地址。";
  if (/JSON|解析模型列表/.test(message)) return "服务未返回有效列表，请检查 API 地址。";
  return "无法拉取模型，请检查服务地址、密钥和网络。";
}

export function remoteModelRequest(model: RemoteModel, serviceId: number, defaultType: number, preset?: ModelPreset): AiModelCreateReq {
  return {
    name: model.displayName || model.id,
    code: model.id,
    capabilityPresetCode: model.capabilityPresetCode || undefined,
    modelProtocol: model.modelProtocol || preset?.modelProtocol || undefined,
    modelType: model.modelType ?? defaultType,
    description: preset?.description,
    supportVision: preset?.multimodalInputTypes?.includes("image") ?? false,
    multimodalInputTypes: preset?.multimodalInputTypes ?? [],
    multimodalInputTransports: preset?.multimodalInputTransports ?? {},
    supportReasoning: preset?.supportReasoning ?? false,
    reasoningEffortLevels: preset?.reasoningEffortLevels ?? [],
    contextWindow: preset?.contextWindow,
    apiConfigId: serviceId,
  };
}
