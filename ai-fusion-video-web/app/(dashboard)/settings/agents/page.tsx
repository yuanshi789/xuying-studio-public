"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { agentConfigApi, type AgentBuiltinSkill, type AgentMcpServer, type AgentUserSkill } from "@/lib/api/agent-config";
import { getApiErrorMessage } from "@/lib/api/api-error";
import { McpServersSection } from "./_components/mcp-servers-section";
import { SkillsSection } from "./_components/skills-section";

export default function PersonalToolsPage() {
  const [skills, setSkills] = useState<AgentUserSkill[]>([]);
  const [builtinSkills, setBuiltinSkills] = useState<AgentBuiltinSkill[]>([]);
  const [mcpServers, setMcpServers] = useState<AgentMcpServer[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    void Promise.all([agentConfigApi.skills(), agentConfigApi.builtinSkills(), agentConfigApi.mcpServers()])
      .then(([personal, builtin, servers]) => {
        if (!active) return;
        setSkills(personal);
        setBuiltinSkills(builtin);
        setMcpServers(servers);
      })
      .catch((cause) => { if (active) setError(getApiErrorMessage(cause)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [attempt]);

  const refreshSkills = useCallback(async () => setSkills(await agentConfigApi.skills()), []);
  const refreshMcp = useCallback(async () => setMcpServers(await agentConfigApi.mcpServers()), []);

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">个人工具</h1>
        <Button nativeButton={false} variant="outline" render={<Link href="/settings/profile" />}>返回个人设置</Button>
      </header>
      {loading ? (
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="size-4 animate-spin motion-reduce:animate-none" />正在读取工具…
        </p>
      ) : error ? (
        <div className="space-y-3">
          <p role="alert" className="text-sm text-destructive">{error}</p>
          <Button variant="outline" onClick={() => { setError(""); setLoading(true); setAttempt((value) => value + 1); }}>重新加载</Button>
        </div>
      ) : (
        <>
          <SkillsSection skills={skills} builtinSkills={builtinSkills} onRefresh={refreshSkills} />
          <McpServersSection servers={mcpServers} onRefresh={refreshMcp} />
        </>
      )}
    </div>
  );
}
