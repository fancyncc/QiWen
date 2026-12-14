"""Workflow stage tasks and transitions, generated exclusively by code."""
from __future__ import annotations

from uuid import uuid4

from ..db import one, now
from ..stage_acceptance import StageRejected
from . import store
from .contracts import (ORDER, ExpertTask, HandoffContext, RepairTicket, ReviewAttempt, StageInvocation,
                        StageTransition, WorkflowCursor, WorkflowDispatchRecord, digest)


from .state import bundle, require_prefix, emit, publish_context
from .artifacts import active_artifacts, artifact_ref


def prepare_stage(state, stage):
    data = bundle(state)
    cursor = require_prefix(data, stage)
    if cursor.stage_dispatch_count >= data["limits"]["stage_dispatches"]:
        from ..agents.runtime import AgentLoopError
        raise AgentLoopError("Stage dispatch limit reached", "step_limit")
    refs = [artifact_ref(a) for a in active_artifacts(data)]
    ticket = data.get("repair_ticket")
    # A retry of the same dispatch must recover its task. A subsequent
    # authorized repair may have identical issues, input refs and evidence.
    identity = [stage, "repair" if ticket else "initial", cursor.scope_sha256, [r.model_dump() for r in refs],
                ticket["issue_ids"] if ticket else [], [e["source_sha256"] for e in data["evidence"]]]
    if ticket:
        identity.append(ticket["repair_ticket_id"])
    key = digest(identity)
    from .. import model
    context = model.invocation.get()
    if context and context.recovering:
        saved = one("SELECT * FROM consultation_tasks WHERE run_id=? AND dedup_key=?", (state["run_id"], key))
        cursor.stage_dispatch_count = one("SELECT COUNT(*) AS n FROM workflow_decisions WHERE run_id=? AND kind='stage_dispatch'", (state["run_id"],))["n"]
        if saved:
            if one("SELECT 1 FROM consultation_artifacts WHERE task_id=?", (saved["task_id"],)):
                raise RuntimeError("Stage result committed without a matching checkpoint; recovery requires verification")
            task = ExpertTask.model_validate_json(saved["payload_json"])
            registered = one("SELECT payload_json FROM workflow_decisions WHERE record_id=? AND run_id=? AND kind='stage_dispatch'", (task.dispatch_id, state["run_id"]))
            if not registered or task.scope_sha256 != cursor.scope_sha256 or task.input_artifact_refs != refs:
                raise RuntimeError("Recovery task input mismatch")
            task = task.model_copy(update={"status": "running", "finished_at": None})
            store.update_task(task)
            cursor.current_dispatch_id, cursor.stage_status = task.dispatch_id, "running"
            data.update(cursor=cursor.model_dump(), current_task=task.model_dump(), dispatch=StageInvocation.model_validate_json(registered["payload_json"]).model_dump())
            publish_context(data)
            return {"workflow_state": data, "stage_task": task.model_dump()}
    goal_text = {"bianzheng": "解释原始问题，形成有依据的辨证或知识分析，保留否定、未知、鉴别和治法。",
                 "formula": "依据完整辨证及治法比较真实来源方剂；不合适时明确空候选。",
                 "herb": "承接方剂产物，实际核对药材、炮制、配伍、已知风险和剂量依据；无候选明确核对范围。",
                 "reviewer": "独立验收原始Query、三个专业产物及完整最终正文、卡片、来源和风险表达。"}[stage]
    decision = WorkflowDispatchRecord(decision_id=str(uuid4()), run_id=state["run_id"],
        current_stage=stage, stage_index=cursor.stage_index, origin="workflow",
        purpose="repair" if ticket else "initial", goal_text=goal_text,
        input_artifact_ids=[r.artifact_id for r in refs], evidence_ids=[],
        issue_ids=ticket["issue_ids"] if ticket else [], repair_ticket_id=ticket["repair_ticket_id"] if ticket else None,
        reason_code="review_repair" if ticket else "initial_analysis" if stage == "bianzheng" else "upstream_ready",
        scope_sha256=cursor.scope_sha256, created_at=now())
    decision_id, dispatch_id = decision.decision_id, str(uuid4())
    store.append_decision(state["run_id"], "workflow_dispatch", decision, decision_id)
    task = None
    review_id = str(uuid4()) if stage == "reviewer" else None
    if stage != "reviewer":
        from ..agents.tools import attachment_tools
        tool_names = {"bianzheng": ["get_patient_profile", "search_classics"],
                      "formula": ["search_formulas", "lookup_herb", "get_dosage_evidence", "check_herb_compatibility"],
                      "herb": ["get_patient_profile", "lookup_herb", "get_dosage_evidence", "check_herb_compatibility", "check_user_risks"]}[stage]
        if state.get("identity_mode") == "knowledge":
            tool_names = {"bianzheng": ["search_classics"], "formula": ["search_formulas", "lookup_herb"], "herb": ["lookup_herb"]}[stage]
        if stage == "bianzheng":
            tool_names += [tool.name for tool in attachment_tools(state)]
            if any(term in state.get("message", "") for term in ("不用查古籍", "不需要查文献", "无需检索")):
                tool_names = [name for name in tool_names if name != "search_classics"]
        task = ExpertTask(task_id=str(uuid4()), run_id=state["run_id"], goal_id=data["goal"]["goal_id"], decision_id=decision_id,
            expert=stage, stage_index=cursor.stage_index, dispatch_id=dispatch_id, purpose=decision.purpose, goal_text=decision.goal_text,
            scope_sha256=cursor.scope_sha256, handoff_context=HandoffContext(original_query=state["message"],
                identity_mode=data["scope"]["identity_mode"], scope_sha256=cursor.scope_sha256,
                fact_ids=[f["fact_id"] for f in data["facts"]], inquiry_question_ids=[], prior_artifact_refs=refs,
                evidence_ids=[e["evidence_id"] for e in data["evidence"]]), input_artifact_refs=refs,
            evidence_ids=decision.evidence_ids, issue_ids=decision.issue_ids, expected_payload_type=stage + (".v2" if stage == "bianzheng" else ".v1"),
            tool_allowlist=tool_names, max_model_steps={"bianzheng": 6, "formula": 8, "herb": 12}[stage],
            status="running", created_at=now(), started_at=now(), finished_at=None)
        store.save_task(task, key)
    invocation = StageInvocation(dispatch_id=dispatch_id, run_id=state["run_id"], stage=stage, stage_index=cursor.stage_index,
        decision_id=decision_id, scope_sha256=cursor.scope_sha256, expert_task_id=task.task_id if task else None,
        review_attempt_id=review_id, repair_round=cursor.repair_round, started_at=now())
    store.append_decision(state["run_id"], "stage_dispatch", invocation, dispatch_id)
    cursor.stage_dispatch_count += 1
    cursor.current_dispatch_id, cursor.stage_status = dispatch_id, "running"
    data["cursor"], data["dispatch"] = cursor.model_dump(), invocation.model_dump()
    data["current_task"] = task.model_dump() if task else None
    data["review_attempt_id"] = review_id
    publish_context(data)
    return {"workflow_state": data, "stage_task": task.model_dump() if task else {"goal_text": decision.goal_text},
            "review_attempt_id": review_id}


def advance(state, data):
    cursor = WorkflowCursor.model_validate(data["cursor"])
    if cursor.stage_status != "completed" or cursor.current_stage == "reviewer":
        raise ValueError("Cannot advance an unfinished stage")
    successor = ORDER[cursor.stage_index]
    transition = StageTransition(transition_id=str(uuid4()), run_id=state["run_id"], from_stage=cursor.current_stage,
        to_stage=successor, trigger="normal_advance", completed_dispatch_id=cursor.current_dispatch_id,
        repair_ticket_id=None, scope_sha256=cursor.scope_sha256, created_at=now())
    store.append_decision(state["run_id"], "stage_transition", transition, transition.transition_id)
    cursor.current_stage, cursor.stage_index, cursor.stage_status = successor, cursor.stage_index + 1, "pending"
    data["cursor"] = cursor.model_dump()
    emit("workflow.stage_changed", {"transition_id": transition.transition_id, "from_stage": transition.from_stage,
        "to_stage": successor, "trigger": transition.trigger, "repair_round": cursor.repair_round})


def repair_destination(state):
    """Only a registered review repair can select a backward graph edge."""
    data = bundle(state)
    cursor = WorkflowCursor.model_validate(data["cursor"])
    raw = data.get("repair_ticket")
    if not raw:
        raise ValueError("Review cannot route without a release or registered repair")
    ticket = RepairTicket.model_validate(raw)
    attempt = data.get("review_attempt") or {}
    row = one("SELECT payload_json FROM workflow_decisions WHERE record_id=? AND run_id=? AND kind='repair'",
              (ticket.repair_ticket_id, state["run_id"]))
    review = one("SELECT report_json FROM review_attempts WHERE review_attempt_id=? AND run_id=?",
                 (ticket.source_review_attempt_id, state["run_id"]))
    if (not row or RepairTicket.model_validate_json(row["payload_json"]) != ticket
            or ticket.run_id != state["run_id"] or ticket.scope_sha256 != cursor.scope_sha256
            or ticket.status != "executing" or cursor.stage_status != "pending"
            or cursor.current_stage != ticket.resume_stage or cursor.repair_ticket_id != ticket.repair_ticket_id
            or cursor.repair_round != ticket.repair_round
            or not review or ReviewAttempt.model_validate_json(review["report_json"]).model_dump() != attempt
            or attempt.get("execution_status") != "completed"
            or ticket.source_review_attempt_id != attempt.get("review_attempt_id")
            or (attempt.get("model_output") or {}).get("verdict") != "revise"):
        raise StageRejected({"stage": "reviewer", "status": "rejected", "blocking": True, "reasons": ["missing_stage"]})
    return ticket.resume_stage
