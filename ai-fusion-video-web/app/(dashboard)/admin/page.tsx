"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { userApi } from "@/lib/api/user";
import { getApiErrorMessage } from "@/lib/api/api-error";
import type { PageResult, UserRespVO } from "@/lib/api/types";
import { AccountTable } from "./_components/account-table";
import { CreateAccountDialog } from "./_components/create-account-dialog";

const PAGE_SIZE = 20;

export default function AdminAccountsPage() {
  const [createOpen, setCreateOpen] = useState(false);
  const [query, setQuery] = useState({ keyword: "", page: 1 });
  const [result, setResult] = useState<{
    query: typeof query;
    data?: PageResult<UserRespVO>;
    error?: string;
  }>();
  const { page, keyword } = query;
  const loaded = result?.query === query;
  const data = loaded ? result.data : undefined;
  const pageCount = data ? Math.ceil(data.total / PAGE_SIZE) : 0;

  useEffect(() => {
    let active = true;
    const timer = window.setTimeout(() => {
      userApi.page({ pageNo: query.page, pageSize: PAGE_SIZE, username: query.keyword.trim() || undefined })
        .then((data) => { if (active) setResult({ query, data }); })
        .catch((cause) => { if (active) setResult({ query, error: getApiErrorMessage(cause) }); });
    }, query.keyword ? 250 : 0);
    return () => { active = false; window.clearTimeout(timer); };
  }, [query]);

  function refresh() {
    setQuery((current) => ({ ...current }));
  }

  return (
    <section aria-label="账号管理" className="min-w-0">
      <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-4 border-b border-border/40 pb-4 sm:grid-cols-[minmax(0,1fr)_12rem_auto] lg:gap-x-6">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-3">
          <h1 className="studio-page-title">成员</h1>
          <span role="status" className="text-sm tabular-nums text-muted-foreground">
            {data && `${keyword.trim() ? "找到 " : "共 "}${data.total} 人`}
          </span>
        </div>
        <Input type="search" aria-label="按用户名搜索" placeholder="搜索用户名" value={keyword}
          className="col-span-full row-start-2 rounded-none border-0 border-b border-input bg-transparent px-0 sm:col-span-1 sm:row-start-auto"
          onChange={(event) => setQuery({ keyword: event.target.value, page: 1 })} />
        <Button onClick={() => setCreateOpen(true)}>新增账号</Button>
      </div>
      {!loaded ? (
        <p role="status" className="py-8 text-sm text-muted-foreground">正在读取成员…</p>
      ) : result.error ? (
        <div className="space-y-3 py-8">
          <p role="alert" className="text-sm text-destructive">{result.error}</p>
          <Button variant="outline" onClick={refresh}>重新加载</Button>
        </div>
      ) : data?.list.length ? (
        <AccountTable users={data.list} onUpdated={refresh} />
      ) : (
        <div className="flex flex-wrap items-center gap-2 py-8">
          <p role="status" className="text-sm text-muted-foreground">
            {keyword.trim() ? "没有找到匹配的账号。" : "暂无成员。"}
          </p>
          {keyword.trim() && (
            <Button variant="link" onClick={() => setQuery({ keyword: "", page: 1 })}>清除搜索</Button>
          )}
        </div>
      )}
      {pageCount > 1 && (
        <nav aria-label="成员分页" className="flex flex-wrap items-center gap-2 pt-3">
          <span className="mr-auto text-xs tabular-nums text-muted-foreground">第 {page} 页，共 {pageCount} 页</span>
          <Button size="sm" variant="ghost" disabled={page <= 1}
            onClick={() => setQuery({ keyword, page: page - 1 })}>上一页</Button>
          <Button size="sm" variant="ghost" disabled={page >= pageCount}
            onClick={() => setQuery({ keyword, page: page + 1 })}>下一页</Button>
        </nav>
      )}
      {createOpen && (
        <CreateAccountDialog onClose={() => setCreateOpen(false)} onCreated={() => {
          setCreateOpen(false);
          setQuery({ keyword: "", page: 1 });
        }} />
      )}
    </section>
  );
}
