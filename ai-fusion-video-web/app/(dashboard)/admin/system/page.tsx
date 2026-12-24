"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { http } from "@/lib/api/client";
import { getApiErrorMessage } from "@/lib/api/api-error";

const fields = [
  { key: "site_base_url", label: "站点地址", help: "用于生成密码重置邮件中的链接。" },
  { key: "resource_base_url", label: "资源访问地址", help: "供模型读取参考图等素材的根地址，不含末尾的 /api。" },
] as const;

type Settings = { allow_register: string; site_base_url: string; resource_base_url: string };

export default function AdminSystemPage() {
  const [saved, setSaved] = useState<Settings>();
  const [draft, setDraft] = useState<Settings>();
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    const read = (key: keyof Settings) => http.get<never, string | null>(`/api/system/config/${key}`);
    void Promise.all([read("allow_register"), read("site_base_url"), read("resource_base_url")])
      .then(([registration, siteUrl, resourceUrl]) => {
        if (!active) return;
        const settings = {
          allow_register: registration?.toLowerCase() === "true" ? "true" : "false",
          site_base_url: siteUrl ?? "",
          resource_base_url: resourceUrl ?? "",
        };
        setSaved(settings);
        setDraft(settings);
      })
      .catch((cause) => { if (active) setError(getApiErrorMessage(cause)); });
    return () => { active = false; };
  }, [attempt]);

  if (!draft || !saved) {
    return error ? (
      <div className="space-y-3">
        <p role="alert" className="text-sm text-destructive">{error}</p>
        <Button variant="outline" onClick={() => { setError(""); setAttempt((v) => v + 1); }}>重新加载</Button>
      </div>
    ) : <p role="status" className="text-sm text-muted-foreground">正在读取设置…</p>;
  }

  const changes = Object.fromEntries(Object.entries(draft).filter(([key, value]) => saved[key as keyof Settings] !== value));
  const dirty = Object.keys(changes).length > 0;

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft || !dirty || saving) return;
    setSaving(true);
    setError("");
    try {
      await http.put("/api/system/config", changes);
      toast.success("系统设置已保存");
      setDraft(undefined);
      setSaved(undefined);
      setAttempt((value) => value + 1);
    } catch (cause) {
      setError(getApiErrorMessage(cause));
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={save} className="divide-y divide-border/30 rounded-xl border border-border/30 bg-card">
      <h1 className="studio-page-title px-5 py-4">注册与访问</h1>
      <div className="grid items-center gap-3 p-5 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)] sm:gap-8">
        <div>
          <Label htmlFor="allow-register">开放注册</Label>
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">关闭后，只有管理员可以新增账号。</p>
        </div>
        <div className="flex min-h-9 items-center gap-3">
          <Checkbox id="allow-register" checked={draft.allow_register === "true"} disabled={saving}
            onCheckedChange={(enabled) => setDraft({ ...draft, allow_register: String(enabled) })} />
          <Label htmlFor="allow-register">允许新成员自行注册</Label>
        </div>
      </div>
      {fields.map(({ key, label, help }) => (
        <div key={key} className="grid items-center gap-3 p-5 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)] sm:gap-8">
          <div>
            <Label htmlFor={key}>{label}</Label>
            <p id={`${key}-help`} className="mt-1 text-xs leading-relaxed text-muted-foreground">{help}</p>
          </div>
          <Input id={key} aria-describedby={`${key}-help`} type="url" value={draft[key]} disabled={saving}
            onChange={(event) => setDraft({ ...draft, [key]: event.target.value })} placeholder="https://example.com" />
        </div>
      ))}
      <div className="flex flex-wrap items-center justify-end gap-2 p-5">
        {error && <p role="alert" className="mr-auto text-sm text-destructive">{error}</p>}
        <Button type="button" variant="outline" onClick={() => { setDraft(saved); setError(""); }} disabled={saving || !dirty}>撤销修改</Button>
        <Button type="submit" disabled={saving || !dirty}>
          {saving && <Loader2 className="animate-spin motion-reduce:animate-none" />}保存设置
        </Button>
      </div>
    </form>
  );
}
