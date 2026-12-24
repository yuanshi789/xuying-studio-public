"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Menu } from "@base-ui/react/menu";
import { Check, ChevronDown, Eye, EyeOff, Loader2, PlugZap } from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { toastApiError } from "@/lib/api/toast-api-error";
import {
  apiConfigApi,
  PLATFORM_OPTIONS,
  supportsModelDiscovery,
  type ApiConfig,
  type ApiConfigSaveReq,
} from "@/lib/api/ai-model";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
  DialogClose,
} from "@/components/ui/dialog";
import {
  Select,
  SelectTrigger,
  SelectValue,
  SelectContent,
  SelectGroup,
  SelectItem,
} from "@/components/ui/select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Checkbox } from "@/components/ui/checkbox";
import { getPlatformFields } from "../../_shared";
import { getProtocolOptionsForModelType } from "./model-config-support";
import { comfyUiWorkflowApi } from "@/lib/api/comfyui-workflow";

export interface ApiConfigDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  editingConfig: ApiConfig | null;
  onSaved: (service: Pick<ApiConfig, "id" | "name">, pullModels: boolean) => void;
}

export const PROXY_TYPE_OPTIONS = [
  { value: "none", label: "不使用代理", description: "直连模型服务" },
  { value: "socks5", label: "SOCKS5", description: "常见本地代理，如 127.0.0.1:7890" },
  { value: "http", label: "HTTP", description: "HTTP/HTTPS 出站代理" },
] as const;

export const UNSET_PROTOCOL_VALUE = "__unset_protocol__";

export const API_PROVIDER_PRESETS = [
  { id: "deepseek", platform: "openai_compatible", label: "DeepSeek", url: "https://api.deepseek.com", textProtocol: "openai_compatible", imageProtocol: "", videoProtocol: "" },
  { id: "dashscope", platform: "dashscope", label: "通义千问", url: "https://dashscope.aliyuncs.com", textProtocol: "dashscope", imageProtocol: "dashscope", videoProtocol: "dashscope" },
  { id: "openai", platform: "openai_compatible", label: "OpenAI", url: "https://api.openai.com", textProtocol: "openai_compatible", imageProtocol: "openai", videoProtocol: "openai" },
  { id: "agnes", platform: "openai_compatible", label: "Agnes AI", url: "https://apihub.agnes-ai.com", textProtocol: "openai_compatible", imageProtocol: "agnes", videoProtocol: "agnes" },
  { id: "comfyui", platform: "comfyui", label: "ComfyUI", url: "http://localhost:8188", textProtocol: "", imageProtocol: "comfyui", videoProtocol: "comfyui" },
] as const;

function serviceHostname(address: string) {
  if (!/^https?:\/\//i.test(address)) return "";
  try {
    return new URL(address).hostname.slice(0, 128);
  } catch {
    return "";
  }
}

function ServiceSelect({ id, label, value, options, disabled, onChange }: {
  id: string;
  label: string;
  value: string;
  options: ReadonlyArray<{ value: string; label: string }>;
  disabled?: boolean;
  onChange: (value: string) => void;
}) {
  const items = options.map(({ value, label }) => ({ value, label }));
  return (
    <div className="min-w-0 space-y-2">
      <Label htmlFor={id}>{label}</Label>
      <Select value={value} items={items} disabled={disabled} onValueChange={(next) => { if (next != null) onChange(next); }}>
        <SelectTrigger id={id} className="w-full text-sm">
          <SelectValue className="studio-select-text" placeholder={`选择${label}`} />
        </SelectTrigger>
        <SelectContent className="max-w-[calc(100vw-2rem)] text-sm">
          <SelectGroup>
            {items.map((item) => (
              <SelectItem key={item.value} value={item.value} className="text-sm">
                <span className="whitespace-normal wrap-anywhere">{item.label}</span>
              </SelectItem>
            ))}
          </SelectGroup>
        </SelectContent>
      </Select>
    </div>
  );
}

function SecretToggle({ label, visible, onToggle }: { label: string; visible: boolean; onToggle: () => void }) {
  return (
    <div className="absolute inset-y-0 right-1 flex items-center">
      <Button variant="ghost" size="icon-sm" aria-label={`${visible ? "隐藏" : "显示"}${label}`} onClick={onToggle}>
        {visible ? <EyeOff /> : <Eye />}
      </Button>
    </div>
  );
}

export function ApiConfigDialog({ open, onOpenChange, editingConfig, onSaved }: ApiConfigDialogProps) {
  const fieldId = useId();
  const advanced = useRef<HTMLDetailsElement>(null);
  const [saving, setSaving] = useState(false);
  const [testingConnection, setTestingConnection] = useState(false);
  const [form, setForm] = useState<ApiConfigSaveReq>({ name: "" });
  const [showSecrets, setShowSecrets] = useState<Record<string, boolean>>({});
  const [addressTouched, setAddressTouched] = useState(false);

  useEffect(() => {
    if (open) {
      if (editingConfig) {
        setForm({
          id: editingConfig.id,
          name: editingConfig.name,
          platform: editingConfig.platform === "deepseek" ? "openai_compatible" : editingConfig.platform || "",
          textProtocol: editingConfig.textProtocol === "deepseek" ? "openai_compatible" : editingConfig.textProtocol || "",
          imageProtocol: editingConfig.imageProtocol || "",
          videoProtocol: editingConfig.videoProtocol || "",
          apiUrl: editingConfig.apiUrl || "",
          autoAppendV1Path: editingConfig.autoAppendV1Path ?? true,
          proxyType: editingConfig.proxyType || "none",
          proxyHost: editingConfig.proxyHost || "",
          proxyPort: editingConfig.proxyPort ?? undefined,
          proxyUsername: editingConfig.proxyUsername || "",
          proxyPassword: editingConfig.proxyPassword || "",
          apiKey: editingConfig.apiKey || "",
          appId: editingConfig.appId || "",
          appSecret: editingConfig.appSecret || "",
          status: editingConfig.status,
          remark: editingConfig.remark || "",
        });
      } else {
        setForm({ name: "", platform: "openai_compatible", textProtocol: "openai_compatible", imageProtocol: "openai", videoProtocol: "openai", apiUrl: "", autoAppendV1Path: true, proxyType: "none", proxyHost: "", proxyPort: undefined, proxyUsername: "", proxyPassword: "", apiKey: "", appId: "", appSecret: "", status: 1 });
      }
      setShowSecrets({});
      setTestingConnection(false);
      setAddressTouched(false);
    }
  }, [open, editingConfig]);

  const updateField = <K extends keyof ApiConfigSaveReq>(key: K, value: ApiConfigSaveReq[K]) => {
    setForm(prev => ({ ...prev, [key]: value }));
  };

  const canPull = supportsModelDiscovery(form.platform);
  const autoName = !editingConfig && (form.platform === "openai_compatible" || form.platform === "newapi");
  const address = form.apiUrl?.trim() || "";
  const suggestedName = !autoName ? "" : !address && form.platform === "openai_compatible" ? "官方 OpenAI" : serviceHostname(address);
  const serviceName = form.name.trim() || suggestedName;
  const invalidAddress = autoName && !!address && !suggestedName;
  const gatewayMissing = form.platform === "newapi" && (!address || /^https?:\/\/docs\.newapi\.ai(?:[/?#:]|$)/i.test(address));
  const handleSave = async (pullModels: boolean) => {
    if (saveDisabled) return;
    setSaving(true);
    try {
      const payload: ApiConfigSaveReq = {
        ...form,
        name: serviceName,
        apiUrl: address,
        apiKey: form.apiKey?.trim(),
        proxyType: proxyEnabled ? form.proxyType : "none",
        proxyHost: proxyEnabled ? form.proxyHost?.trim() : "",
        proxyPort: proxyEnabled ? form.proxyPort : undefined,
        proxyUsername: proxyEnabled ? form.proxyUsername?.trim() : "",
        proxyPassword: proxyEnabled && form.proxyUsername?.trim() ? form.proxyPassword : "",
      };
      let id: number;
      if (editingConfig) {
        await apiConfigApi.update(payload);
        id = editingConfig.id;
      } else {
        id = await apiConfigApi.create(payload);
      }
      onOpenChange(false);
      onSaved({ id, name: serviceName }, pullModels && canPull);
    } catch (err) {
      toastApiError(err, "保存服务失败");
    } finally {
      setSaving(false);
    }
  };

  const handleTestConnection = async () => {
    if (!editingConfig) return;
    setTestingConnection(true);
    try {
      const result = await comfyUiWorkflowApi.testConnection(editingConfig.id);
      toast.success("ComfyUI 连接成功", {
        description: `版本 ${result.version || "未知"}，Jobs API ${result.jobsApiSupported ? "可用" : "不可用"}`,
      });
    } catch (err) {
      toastApiError(err, "检测 ComfyUI 连接失败");
    } finally {
      setTestingConnection(false);
    }
  };

  const fields = getPlatformFields(form.platform || "");
  const proxyEnabled = form.proxyType && form.proxyType !== "none";
  const proxyIssue = !proxyEnabled ? null
    : !form.proxyHost?.trim() ? { key: "proxyHost", message: "请填写代理主机。" }
    : !form.proxyPort || form.proxyPort < 1 || form.proxyPort > 65535 ? { key: "proxyPort", message: "代理端口应为 1 至 65535。" }
    : form.proxyPassword && !form.proxyUsername?.trim() ? { key: "proxyUsername", message: "设置代理密码时，请同时填写用户名。" }
    : null;
  const comfyUiInvalid = form.platform === "comfyui" && !form.apiUrl?.trim();
  const saveDisabled = saving || !serviceName || !!proxyIssue || comfyUiInvalid || gatewayMissing || invalidAddress
    || (autoName && !address && !form.apiKey?.trim());
  const changePlatform = (platform: string) => {
    setAddressTouched(false);
    setForm((current) => {
      if (platform === "comfyui") {
        return {
          ...current, platform, textProtocol: "", imageProtocol: "comfyui", videoProtocol: "comfyui",
          apiUrl: "http://localhost:8188", autoAppendV1Path: false,
        };
      }
      return { ...current, platform, ...(platform === "openai_compatible" && { autoAppendV1Path: true }) };
    });
  };
  const applyPreset = (preset: typeof API_PROVIDER_PRESETS[number]) => {
    setForm((current) => ({
      ...current,
      name: editingConfig || current.name.trim() ? current.name : preset.label,
      platform: preset.platform,
      apiUrl: preset.url,
      textProtocol: preset.textProtocol,
      imageProtocol: preset.imageProtocol,
      videoProtocol: preset.videoProtocol,
      ...(preset.platform === "openai_compatible" && { autoAppendV1Path: true }),
      ...(preset.platform === "comfyui" && { autoAppendV1Path: false }),
    }));
  };
  const proxyField = (key: string) => ({
    id: `${fieldId}-${key}`,
    "aria-invalid": proxyIssue?.key === key,
    "aria-describedby": proxyIssue?.key === key ? `${fieldId}-proxy-error` : undefined,
  });

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!saving) onOpenChange(next); }}>
      <DialogContent className="flex max-h-[calc(100vh-2rem)] flex-col gap-4 overflow-hidden p-5 sm:max-w-xl sm:p-6">
        <DialogHeader className="shrink-0">
          <div className="flex flex-wrap items-center justify-between gap-2 pr-8">
            <DialogTitle>{editingConfig ? "编辑服务" : "添加服务"}</DialogTitle>
            <Menu.Root>
              <Menu.Trigger render={<Button variant="ghost" size="sm" />}>
                常用预设<ChevronDown aria-hidden="true" />
              </Menu.Trigger>
              <Menu.Portal>
                <Menu.Positioner align="end" sideOffset={4} className="z-[70]">
                  <Menu.Popup aria-label="常用预设" className="max-h-[var(--available-height)] w-64 max-w-[calc(100vw-2rem)] overflow-y-auto rounded-xl border border-border/40 bg-popover p-1 text-popover-foreground shadow-sm outline-none">
                    {API_PROVIDER_PRESETS.map((provider) => {
                      const selected = form.platform === provider.platform && form.apiUrl?.replace(/\/+$/, "") === provider.url;
                      return (
                        <Menu.Item key={provider.id} onClick={() => applyPreset(provider)}
                          className="flex cursor-pointer items-center justify-between gap-2 rounded-lg px-3 py-2 text-sm outline-none data-highlighted:bg-muted">
                          <span className="min-w-0">
                            {provider.label}
                            <span className="block text-xs wrap-anywhere text-muted-foreground">{provider.url}</span>
                          </span>
                          {selected && <Check className="size-4 shrink-0" aria-label="当前服务地址" />}
                        </Menu.Item>
                      );
                    })}
                  </Menu.Popup>
                </Menu.Positioner>
              </Menu.Portal>
            </Menu.Root>
          </div>
          <DialogDescription className="sr-only">填写接入信息，或使用常用预设填入地址与协议。</DialogDescription>
        </DialogHeader>
        <div className="-mx-1 min-h-0 space-y-3 overflow-y-auto px-1 py-1">
          {fields.map((field) => {
            const key = field.key as keyof ApiConfigSaveReq;
            const secret = field.type === "password";
            const id = `${fieldId}-${key}`;
            const addressError = key === "apiUrl" && invalidAddress && addressTouched;
            const help = addressError ? "请填写以 http:// 或 https:// 开头的完整地址。"
              : key === "appSecret" ? "留空时使用服务器的默认凭证（ADC）。"
              : key === "apiUrl" && form.platform === "comfyui" ? "只填服务根地址，不含 /api 或 /v1。"
              : null;
            const props = {
              id, value: String(form[key] ?? ""), placeholder: field.placeholder,
              "aria-required": field.required, "aria-describedby": help ? `${id}-help` : undefined,
              autoComplete: secret || field.multiline ? "new-password" : "off", spellCheck: false,
            };
            return (
              <div key={key} className="min-w-0 space-y-2">
                <Label htmlFor={id} className="leading-5">
                  {field.label}{field.required && <span aria-hidden="true" className="text-destructive">*</span>}
                </Label>
                <div className="relative">
                  {field.multiline ? (
                    <Textarea {...props} onChange={(event) => updateField(key, event.target.value)}
                      className="max-h-60 min-h-28 resize-none overflow-auto font-mono text-xs leading-relaxed break-all whitespace-pre-wrap" />
                  ) : (
                    <Input {...props} type={secret && !showSecrets[key] ? "password" : "text"}
                      aria-invalid={key === "apiUrl" && (comfyUiInvalid || gatewayMissing || addressError)}
                      onBlur={key === "apiUrl" ? () => setAddressTouched(true) : undefined}
                      onChange={(event) => updateField(key, event.target.value)} className={cn(secret && "pr-10")} />
                  )}
                  {secret && <SecretToggle label={field.label} visible={!!showSecrets[key]}
                    onToggle={() => setShowSecrets((prev) => ({ ...prev, [key]: !prev[key] }))} />}
                </div>
                {help && <p id={`${id}-help`} className={cn("text-xs", addressError ? "text-destructive" : "text-muted-foreground")}>{help}</p>}
              </div>
            );
          })}
          <div className="grid min-w-0 gap-3 sm:grid-cols-2">
            <ServiceSelect id={`${fieldId}-platform`} label="接入类型" value={form.platform || "openai_compatible"}
              options={PLATFORM_OPTIONS} onChange={changePlatform} />
            <div className="min-w-0 space-y-2">
              <Label htmlFor={`${fieldId}-name`}>
                服务名称{autoName && <span className="text-xs font-normal text-muted-foreground" aria-hidden="true">可选</span>}
              </Label>
              <Input id={`${fieldId}-name`} value={form.name} aria-required={!autoName}
                placeholder={autoName ? suggestedName || "按地址自动命名" : "例如：DeepSeek / Gemini"}
                onChange={(event) => updateField("name", event.target.value)} />
            </div>
          </div>
          <details ref={advanced} className="group border-t border-border/30">
            <summary className="flex min-h-11 cursor-pointer list-none flex-wrap items-center gap-2 rounded-sm text-sm focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
              <ChevronDown aria-hidden="true" className="size-4 -rotate-90 group-open:rotate-0" />
              <span className="font-medium">高级设置</span>
            </summary>
            <div className="space-y-4 pt-1">
              {form.platform === "openai_compatible" && (
                <div className="flex items-center gap-2">
                  <Checkbox id={`${fieldId}-append`} checked={!!form.autoAppendV1Path}
                    onCheckedChange={(checked) => updateField("autoAppendV1Path", checked)} />
                  <Label htmlFor={`${fieldId}-append`} className="cursor-pointer leading-6">自动补充 /v1 路径</Label>
                </div>
              )}
              <div className="grid min-w-0 gap-4 sm:grid-cols-3">
                {([
                  { key: "textProtocol", label: "文本协议", type: 1 },
                  { key: "imageProtocol", label: "图片协议", type: 2 },
                  { key: "videoProtocol", label: "视频协议", type: 3 },
                ] as const).map(({ key, label, type }) => (
                  <ServiceSelect key={key} id={`${fieldId}-${key}`} label={label} value={form[key] || UNSET_PROTOCOL_VALUE}
                    options={[{ value: UNSET_PROTOCOL_VALUE, label: "未配置" }, ...getProtocolOptionsForModelType(type)]}
                    disabled={form.platform === "comfyui"}
                    onChange={(value) => updateField(key, value === UNSET_PROTOCOL_VALUE ? "" : value)} />
                ))}
              </div>
              <ServiceSelect id={`${fieldId}-proxyType`} label="出站代理" value={form.proxyType || "none"}
                options={PROXY_TYPE_OPTIONS} onChange={(proxyType) => setForm((current) => ({
                  ...current, proxyType,
                  ...(proxyType === "none" && { proxyHost: "", proxyPort: undefined, proxyUsername: "", proxyPassword: "" }),
                }))} />
              {proxyEnabled && (
                <div className="grid min-w-0 gap-4 sm:grid-cols-2">
                  <div className="min-w-0 space-y-2">
                    <Label htmlFor={`${fieldId}-proxyHost`}>代理主机</Label>
                    <Input {...proxyField("proxyHost")} placeholder="127.0.0.1" value={form.proxyHost || ""}
                      onChange={(event) => updateField("proxyHost", event.target.value)} />
                  </div>
                  <div className="min-w-0 space-y-2">
                    <Label htmlFor={`${fieldId}-proxyPort`}>端口</Label>
                    <Input {...proxyField("proxyPort")} type="number" min={1} max={65535} placeholder="7890" value={form.proxyPort ?? ""}
                      onChange={(event) => updateField("proxyPort", event.target.value ? Number(event.target.value) : undefined)} />
                  </div>
                  <div className="min-w-0 space-y-2">
                    <Label htmlFor={`${fieldId}-proxyUsername`}>代理用户名</Label>
                    <Input {...proxyField("proxyUsername")} placeholder="可选" autoComplete="off" value={form.proxyUsername || ""}
                      onChange={(event) => updateField("proxyUsername", event.target.value)} />
                  </div>
                  <div className="min-w-0 space-y-2">
                    <Label htmlFor={`${fieldId}-proxyPassword`}>代理密码</Label>
                    <div className="relative">
                      <Input id={`${fieldId}-proxyPassword`} type={showSecrets.proxyPassword ? "text" : "password"}
                        autoComplete="new-password" placeholder="可选" value={form.proxyPassword || ""} className="pr-10"
                        onChange={(event) => updateField("proxyPassword", event.target.value)} />
                      <SecretToggle label="代理密码" visible={!!showSecrets.proxyPassword}
                        onToggle={() => setShowSecrets((prev) => ({ ...prev, proxyPassword: !prev.proxyPassword }))} />
                    </div>
                  </div>
                </div>
              )}
              <div className="space-y-2">
                <Label htmlFor={`${fieldId}-remark`}>备注</Label>
                <Input id={`${fieldId}-remark`} placeholder="可选备注信息" value={form.remark || ""}
                  onChange={(event) => updateField("remark", event.target.value)} />
              </div>
            </div>
          </details>
        </div>

        {proxyIssue && (
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2">
            <p role="alert" id={`${fieldId}-proxy-error`} className="text-sm text-destructive">{proxyIssue.message}</p>
            <Button size="sm" variant="link" onClick={() => {
              if (advanced.current) advanced.current.open = true;
              document.getElementById(`${fieldId}-${proxyIssue.key}`)?.focus();
            }}>修改代理</Button>
          </div>
        )}
        {comfyUiInvalid && <p role="alert" className="shrink-0 text-sm text-destructive">请填写 ComfyUI 地址。</p>}
        {gatewayMissing && <p role="alert" className="shrink-0 text-sm text-destructive">请填写 New API 实际网关地址。</p>}
        <DialogFooter className="shrink-0 flex-row flex-wrap justify-end">
          {editingConfig?.platform === "comfyui" && (
            <Button variant="outline" onClick={handleTestConnection} disabled={testingConnection || saving}>
              {testingConnection ? <Loader2 className="animate-spin motion-reduce:animate-none" /> : <PlugZap />}
              测试连接
            </Button>
          )}
          <DialogClose render={<Button disabled={saving} variant="ghost" />}>取消</DialogClose>
          <Button variant={canPull ? "outline" : "default"} onClick={() => void handleSave(false)} disabled={saveDisabled}>
            {canPull ? "仅保存" : "保存"}
          </Button>
          {canPull && (
            <Button onClick={() => void handleSave(true)} disabled={saveDisabled}>
              {saving && <Loader2 className="animate-spin motion-reduce:animate-none" />}
              保存并拉取
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
