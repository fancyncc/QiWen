import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { WorkflowVerification } from "../WorkflowVerification";
import { workflowProgress } from "@/lib/workflow-events";
import type { WorkflowPresentation } from "@/lib/types";

describe("四阶段验收展示", () => {
  it.each(["workflow_sequential_agents_v1", "workflow_sequential_agents_v2"] as const)("%s 暂停模板不显示为完整主链验收", (version) => {
    const flow: WorkflowPresentation = {
      mode: "multi", architecture_version: version, intent: "consult", status: "awaiting_input",
      compatibility: { status: "not_checked" },
      steps: [
        { stage: "bianzheng", label: "辨证", status: "waiting" },
        { stage: "formula", label: "方剂", status: "not_run" },
        { stage: "herb", label: "本草", status: "not_run" },
        { stage: "reviewer", label: "审核验收", status: "not_run" },
      ],
      verification: { schema_version: 1, status: "awaiting_input", review_mode: "deterministic_template",
        main_chain_completed: false, stage_order: ["bianzheng", "formula", "herb", "reviewer"],
        acceptance_id: "acceptance", review_attempt_id: "attempt", release_status: "awaiting_input",
        checked_criteria: [], warning_codes: [], repair_rounds: 0, verified_at: "synthetic" },
    };
    render(<WorkflowVerification flow={flow} />);
    expect(screen.getByText("等待补充资料")).toBeInTheDocument();
    expect(screen.getByText("审核验收：未执行")).toBeInTheDocument();
    expect(screen.getByText("本轮未完成四阶段主链。")).toBeInTheDocument();
    expect(screen.queryByText("审核验收完成")).not.toBeInTheDocument();
  });

  it("返工事件只提取进度元数据", () => {
    expect(workflowProgress("task.started", { expert: "formula", goal_text: "private task" }))
      .toEqual({ current_stage: "formula" });
    expect(workflowProgress("task.started", { expert: "invented" })).toBeNull();
    expect(workflowProgress("repair.started", { repair_round: 1, private_draft: "must-not-enter-state" }))
      .toEqual({ repair_rounds: 1, review_running: false });
    expect(workflowProgress("workflow.stage_changed", { to_stage: "reviewer", response: "private-draft" }))
      .toEqual({ current_stage: "reviewer" });
    expect(workflowProgress("workflow.stage_changed", { to_stage: "invented_stage" })).toBeNull();
    expect(workflowProgress("repair.started", { repair_round: -1 })).toBeNull();
  });
});
