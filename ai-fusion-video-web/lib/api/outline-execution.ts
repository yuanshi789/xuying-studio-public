export interface OutlineExecutionRole {
  model: string;
  requestedEffort: string;
  effectiveEffort: string;
  transport?: "gemini-generate-content" | "chat-completions" | "responses";
  engine?: "codex-app-server" | "gemini-native";
  networkRoute: "direct_https" | "http_proxy";
  providerOrigin: string;
  endpoint: string;
}

interface OutlineExecutionManifestFields {
  schema: "outline-execution-config-v1";
  profile: string;
  planVersion?: string;
  runtimeFingerprint: string;
  sourceManifestSHA256: string | null;
  roles: Partial<Record<"videoReader" | "outlineWriter" | "coreWriter" | "mapping" | "complexWriter" | "compactReviewer", OutlineExecutionRole>>;
  modelReviewPerformed: boolean;
  contentRevisionEnabled: boolean;
  programValidationOnly: boolean;
  sourceSupplementLimit?: number;
  modelGlobalConcurrency?: number;
  templateNetCharacters: number[];
  tolerancePercent: number;
}

export interface OutlineNativeExecutionManifest extends OutlineExecutionManifestFields {
  engine: "native-http-v1";
  media?: {
    input: "complete-original-mp4-with-audio";
    localFramesExtracted: number;
    requestedFps: number;
    requestedResolution: string;
    providerSamplingVerified: false;
  };
  gatewayObservations: Array<{
    role: string;
    status: string;
    httpStatus: number | null;
    gatewayConfigurationObserved: true;
    providerExecutionVerified: false;
  }>;
}

export interface OutlineDesktopExecutionManifest extends OutlineExecutionManifestFields {
  engine: "codex-app-server";
  profile: "desktop-agent-v1";
  media: {
    input: "complete-original-mp4-with-audio" | "original-and-rule-workbooks" | "server-local-original-png-and-asr";
    localFramesExtracted: null;
    providerSamplingVerified: false;
  };
  authorConcurrency: number;
  readerConcurrency: number;
}

export interface OutlineGeminiDesktopExecutionManifest extends Omit<OutlineNativeExecutionManifest, "engine" | "media"> {
  engine: "gemini-native";
  media: Omit<NonNullable<OutlineNativeExecutionManifest["media"]>, "localFramesExtracted"> & { localFramesExtracted: null };
  profile: "desktop-agent-v1";
  authorConcurrency: number;
  readerConcurrency: number;
}

export type OutlineExecutionManifest = OutlineNativeExecutionManifest | OutlineDesktopExecutionManifest | OutlineGeminiDesktopExecutionManifest;
