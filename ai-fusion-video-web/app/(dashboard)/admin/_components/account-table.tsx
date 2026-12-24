"use client";

import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/confirm-dialog";
import { toastApiError } from "@/lib/api/toast-api-error";
import type { UserRespVO } from "@/lib/api/types";
import { useAuthStore } from "@/lib/store/auth-store";
import { cn } from "@/lib/utils";
import { accountActions, changeAccount, type AccountAction } from "./account-api";

const dateFormat = new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });

function formatDate(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : dateFormat.format(date);
}

export function AccountTable({ users, onUpdated }: {
  users: UserRespVO[];
  onUpdated: () => void;
}) {
  const currentId = useAuthStore((state) => state.user?.id);
  const { confirm } = useConfirm();
  const [busy, setBusy] = useState(false);

  async function run(user: UserRespVO, action: AccountAction) {
    if (busy || user.id === currentId) return;
    const { label, effect } = accountActions[action];
    const proceed = await confirm({
      title: `${label} · ${user.username}`,
      description: effect,
      confirmText: label,
      variant: action === "disable" || action === "revoke" ? "destructive" : "warning",
    });
    if (!proceed) return;
    setBusy(true);
    try {
      await changeAccount(user, action);
      toast.success(`已更新 ${user.username} 的账号`);
      onUpdated();
    } catch (error) {
      toastApiError(error, `${label}失败`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <table className="block w-full table-fixed border-b border-border/60 text-left text-sm md:table">
      <caption className="sr-only">账号、角色、状态及管理操作</caption>
      <thead className="sr-only text-xs text-muted-foreground md:not-sr-only md:table-header-group">
        <tr className="border-b border-border/60">
          <th scope="col" className="py-3 font-medium">账号</th>
          <th scope="col" className="w-24 py-3 font-medium">角色</th>
          <th scope="col" className="w-20 py-3 font-medium">状态</th>
          <th scope="col" className="w-28 py-3 font-medium xl:w-36">注册日期</th>
          <th scope="col" className="w-48 py-3 text-right font-medium">操作</th>
        </tr>
      </thead>
      <tbody className="block divide-y divide-border/50 md:table-row-group">
        {users.map((user) => {
          const isSelf = currentId === user.id;
          const isAdmin = user.roles.includes("admin");
          const enabled = user.status === 1;
          const roleAction = isAdmin ? "revoke" : "grant";
          const statusAction = enabled ? "disable" : "enable";
          return (
            <tr key={user.id} className="grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-x-3 gap-y-2 py-4 md:table-row md:p-0">
              <th scope="row" className="min-w-0 font-normal md:py-3 md:pr-5">
                <p className="break-all font-medium">{user.nickname || user.username}</p>
                {user.nickname && user.nickname !== user.username && (
                  <p className="mt-0.5 break-all text-xs text-muted-foreground">@{user.username}</p>
                )}
              </th>
              <td className="text-xs md:text-sm">{isAdmin ? "管理员" : "普通成员"}</td>
              <td className={cn("text-xs md:text-sm", !enabled && "text-muted-foreground")}>
                {enabled ? "已启用" : "已停用"}
              </td>
              <td className="text-xs tabular-nums text-muted-foreground">
                <span className="sr-only md:hidden">注册日期：</span>{formatDate(user.createTime)}
              </td>
              <td className="col-span-2">
                {isSelf ? (
                  <p className="text-right text-xs text-muted-foreground">当前账号</p>
                ) : (
                  <div className="flex justify-end gap-2">
                    <Button variant="ghost" size="sm" disabled={busy} onClick={() => run(user, roleAction)}
                      aria-label={`${accountActions[roleAction].label}：${user.username}`}>
                      {accountActions[roleAction].label}
                    </Button>
                    <Button variant={enabled ? "destructive-ghost" : "ghost"} size="sm" disabled={busy}
                      onClick={() => run(user, statusAction)} aria-label={`${accountActions[statusAction].label}：${user.username}`}>
                      {enabled ? "停用" : "启用"}
                    </Button>
                  </div>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
