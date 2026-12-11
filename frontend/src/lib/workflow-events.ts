import type { WorkflowProgress } from "./types";

const stages = new Set(["bianzheng", "formula", "herb", "reviewer", "finished"]);
export function workflowProgress(type: unknown, payload: Record<string, unknown>): WorkflowProgress | null {
  if (type === "task.started" && typeof payload.expert === "string" && stages.has(payload.expert)) {
    return { current_stage: payload.expert as WorkflowProgress["current_stage"] };
  }
  if (type === "orchestrator.decision" && typeof payload.current_stage === "string" && stages.has(payload.current_stage)) {
    return { current_stage: payload.current_stage as WorkflowProgress["current_stage"] };
  }
  if (type === "workflow.stage_changed" && typeof payload.to_stage === "string" && stages.has(payload.to_stage)) {
    return { current_stage: payload.to_stage as WorkflowProgress["current_stage"] };
  }
  if (type === "verification.started") return { current_stage: "reviewer", review_running: true };
  if (type === "verification.completed") return { review_running: false };
  if (type === "repair.started" && typeof payload.repair_round === "number" && Number.isInteger(payload.repair_round) && payload.repair_round >= 0) {
    return { repair_rounds: payload.repair_round, review_running: false };
  }
  return null;
}
