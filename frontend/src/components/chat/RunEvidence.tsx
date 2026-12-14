"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";

type Replay = {
  status: string;
  stop_reason?: { code?: string; resource?: string };
  budget?: { used?: Record<string, number> };
  model_calls?: { context?: { repacked: boolean; split: boolean; level: number } }[];
  stage_acceptances?: { stage: string; status: string }[];
  timeline: { sequence: number; type: string; tool?: string; status?: string; outcome?: string; retry_count?: number }[];
  has_more?: boolean;
  next_after_sequence?: number | null;
};

const tools: Record<string, string> = {
  search_classics: "查询古籍", search_formulas: "查询方剂", lookup_herb: "查询本草",
  get_dosage_evidence: "查询剂量出处", get_patient_profile: "读取已确认资料",
  check_herb_compatibility: "检查配伍", check_user_risks: "核对个人风险",
  search_current_attachments: "搜索本轮附件", read_attachment_excerpt: "读取附件原文",
};
const outcomes: Record<string, string> = {
  completed: "已完成", needs_input: "等待补充资料", insufficient_evidence: "证据不足",
  safety_restricted: "受安全规则限制", budget_exhausted: "已达到运行预算",
  model_unavailable: "模型暂不可用", user_cancelled: "用户已停止", stage_rejected: "阶段验收未通过",
  step_limit: "已达到行动步数上限", service_restart: "服务重启，已停止", service_failure: "服务处理失败",
  invalid_output: "模型输出校验未通过", context_capacity: "必要资料超出处理容量，本轮已停止", client_disconnect: "连接已断开",
  service_shutdown: "服务关闭，已停止",
};
const statuses: Record<string, string> = { passed: "通过", needs_input: "待补充", insufficient_evidence: "证据不足", rejected: "未通过" };
const toolOutcomes: Record<string, string> = { success: "已返回结果", no_match: "未找到相关证据", dependency_unavailable: "检索依赖暂不可用",
  retry_exhausted: "重试次数已用完，未取得有效结果", evidence_budget_exhausted: "证据检索轮次已用完，未取得有效结果",
  failed: "调用失败", in_progress: "正在执行" };

export function RunEvidence({ runId, streaming }: { runId?: string; streaming: boolean }) {
  const [open, setOpen] = useState(false);
  const [replay, setReplay] = useState<Replay | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!runId) return;
    let cancelled = false;
    async function load() {
      try {
        const first = await api.getRunEvidence(runId!) as Replay;
        const timeline = [...first.timeline];
        let page = first;
        // Bounded pagination; the backend projection contains no questions or tool bodies.
        for (let count = 0; open && page.has_more && page.next_after_sequence != null && count < 10; count++) {
          page = await api.getRunEvidence(runId!, page.next_after_sequence) as Replay;
          timeline.push(...page.timeline);
        }
        if (!cancelled) { setReplay({ ...first, timeline }); setFailed(false); }
      } catch { if (!cancelled) setFailed(true); }
    }
    void load();
    const timer = streaming ? setInterval(() => { void load(); }, 3000) : undefined;
    return () => { cancelled = true; clearInterval(timer); };
  }, [runId, streaming, open]);
  if (!runId) return null;
  const observations = replay?.timeline.filter((entry) => entry.type === "agent.observation") ?? [];
  const stop = replay?.stop_reason?.code;
  const packed = replay?.model_calls?.filter(call => call.context?.repacked).length ?? 0;
  const split = replay?.model_calls?.some(call => call.context?.split);
  return <details className="mb-2 rounded-md border border-border/60 px-3 py-2 text-xs text-muted-foreground"
    open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer">取证与验收{observations.length ? ` · ${observations.length} 次查询` : ""}
      {stop ? ` · ${outcomes[stop] ?? "本轮已停止"}` : ""}</summary>
    <div className="mt-2 space-y-1" aria-live="polite">
      {failed ? <p>暂时无法读取取证记录，可稍后重新展开。</p> : !replay ? <p>正在读取记录…</p> : <>
        {observations.map((entry) => <p key={entry.sequence}>{tools[entry.tool ?? ""] ?? "资料查询"}：{toolOutcomes[entry.outcome ?? ""] ?? (entry.status === "failed" ? "调用失败" : "调用已结束，结果状态未记录")}{entry.retry_count ? `（已重试 ${entry.retry_count} 次）` : ""}</p>)}
        {replay.stage_acceptances?.map((entry, index) => <p key={`${entry.stage}-${index}`}>
          {{ bianzheng: "辨证", formula: "方剂", herb: "本草", reviewer: "独立审查", safety: "安全检查", finish: "最终检查" }[entry.stage] ?? "阶段"}：{statuses[entry.status] ?? "已记录"}
        </p>)}
        {replay.budget?.used && <p>模型请求 {replay.budget.used.model_requests ?? 0} 次 · 工具调用 {replay.budget.used.tool_calls ?? 0} 次</p>}
        {packed > 0 && <p>已精简 {packed} 次模型请求，原始对话保留在会话中。</p>}
        {split && <p>为控制上下文大小，已分步选择工具和生成结果。</p>}
        {!observations.length && <p>本轮没有已记录的 Agent 工具查询。</p>}
      </>}
    </div>
  </details>;
}
