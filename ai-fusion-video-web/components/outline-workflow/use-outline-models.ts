"use client";

import { useEffect, useState } from "react";
import { aiModelApi, type AiModel } from "@/lib/api/ai-model";
import { outlineWorkflowApi, type OutlineCapabilities } from "@/lib/api/outline-workflow";
import { http } from "@/lib/api/client";
import { getApiErrorMessage } from "@/lib/api/api-error";
import {
  availableOutlineModels,
  OUTLINE_MODEL_CONFIG_KEYS,
  resolveOutlineDefaultModel,
} from "@/app/(dashboard)/projects/[id]/outlines/_lib/outline-model-selection";

export function useOutlineModels(mode: "extract" | "replace") {
  const [capabilities, setCapabilities] = useState<OutlineCapabilities>();
  const [models, setModels] = useState<AiModel[]>([]);
  const [modelId, setModelId] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let mounted = true;
    void Promise.allSettled([
      aiModelApi.listByType(1),
      http.get<never, string | null>(
        `/api/system/config/${OUTLINE_MODEL_CONFIG_KEYS[mode]}`,
      ),
      mode === "extract" ? outlineWorkflowApi.capabilities() : undefined,
    ]).then(([modelsResponse, configResponse, workflow]) => {
      if (!mounted) return;
      try {
        if (modelsResponse.status === "rejected") throw modelsResponse.reason;
        if (workflow.status === "rejected") throw workflow.reason;
        setCapabilities(workflow.value);
        const available = availableOutlineModels(modelsResponse.value, mode, workflow.value);
        setModels(available);
        if (configResponse.status === "rejected") throw configResponse.reason;
        setModelId(
          resolveOutlineDefaultModel(mode, configResponse.value, available),
        );
      } catch (cause) {
        setError(getApiErrorMessage(cause));
      } finally {
        setLoading(false);
      }
    });
    return () => {
      mounted = false;
    };
  }, [mode]);
  return { models, modelId, setModelId, loading, error, capabilities };
}
