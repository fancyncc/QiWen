import { isSequentialWorkflow } from "@/lib/workflow-architecture";
import type { ConsultationNote, WorkflowPresentation, WorkflowProgress } from "@/lib/types";

export function WorkflowVerification({ flow, progress, streaming, notes }: { flow?: WorkflowPresentation; progress?: WorkflowProgress; streaming?: boolean; notes?: ConsultationNote[] }) {
  if (streaming && progress) {
    const labels = { bianzheng: "辨证分析", formula: "方剂分析", herb: "本草核对", reviewer: "审核验收", finished: "整理最终结果" };
    return <p className="mb-2 text-xs text-muted-foreground" role="status">
      {labels[progress.current_stage ?? "bianzheng"]}中
      {!!progress.repair_rounds && ` · 正在按审核意见进行第 ${progress.repair_rounds} 轮修订`}
    </p>;
  }
  if (!isSequentialWorkflow(flow?.architecture_version) || !flow?.verification) return null;
  const review = flow.verification;
  const label = review.status === "awaiting_input" ? "等待补充资料"
    : review.status === "blocked" ? "本轮未通过完整验收"
      : review.status === "limited" ? "审核完成 · 适用范围受限"
        : review.review_mode === "deterministic_template" ? "资料校验完成" : "审核验收完成";
  return (
    <div className="mb-3 rounded-lg border border-border bg-secondary/30 px-3 py-2 text-xs" role="status" aria-label="审核验收结果">
      <p className="font-medium">{label}</p>
      <details className="mt-2">
        <summary className="cursor-pointer text-muted-foreground">查看四阶段依据</summary>
      <ol className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-muted-foreground" aria-label="四阶段执行情况">
        {flow.steps.map((step) => <li key={step.stage}>
          {step.label}：{step.status === "done" ? "已执行" : step.status === "waiting" ? "等待补充" : "未执行"}
        </li>)}
      </ol>
        {notes?.map((note, index) => <div className="mt-2" key={index}>
          <p className="font-medium">{note.specialist}</p>
          <p className="whitespace-pre-wrap break-words text-muted-foreground">{note.reasoning || "本阶段没有单独的补充说明。"}</p>
        </div>)}
      </details>
      {review.repair_rounds > 0 && <p className="mt-1 text-muted-foreground">已按审核意见修订 {review.repair_rounds} 轮。</p>}
      {!review.main_chain_completed && <p className="mt-1 text-muted-foreground">本轮未完成四阶段主链。</p>}
    </div>
  );
}
