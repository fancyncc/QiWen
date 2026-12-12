"use client";

import { useParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

export default function RunDiagnosticsPage() {
  const { runId } = useParams<{ runId: string }>();
  const { data, error, isPending, refetch } = useQuery({ queryKey: ["ops-run", runId], queryFn: () => api.getRunDiagnostics(runId), retry: false });
  return <main className="mx-auto max-w-5xl space-y-4 p-6">
    <h1 className="text-xl font-semibold">运行诊断</h1>
    <p className="text-sm text-muted-foreground">需要诊断角色及目标用户范围授权，访问会被记录。</p>
    {isPending && <p role="status">正在读取诊断记录…</p>}
    {error && <p role="alert">{error instanceof Error ? error.message : "无法读取记录"}</p>}
    {data && <>
      <button className="rounded border px-3 py-1" onClick={() => { void refetch(); }}>刷新记录</button>
      <details><summary>运行状态与预算</summary><pre className="overflow-auto whitespace-pre-wrap break-words text-xs">{JSON.stringify(data.telemetry, null, 2)}</pre></details>
      {data.records.map((record, index) => <details className="rounded border p-3" key={index}>
        <summary>{record.stage} · {record.kind} · {record.created_at}</summary>
        <pre className="mt-2 overflow-auto whitespace-pre-wrap break-words text-xs">{JSON.stringify(record.payload, null, 2)}</pre>
      </details>)}
    </>}
  </main>;
}
