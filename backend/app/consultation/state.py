"""Program-owned workflow state, scope and execution limits."""
from __future__ import annotations

import copy
import json
from uuid import uuid4

from .. import model
from ..db import one, now
from ..stage_acceptance import StageRejected
from . import store
from .contracts import ARCHITECTURE, CRITERIA, ORDER, POLICY, ConsultationGoal, RunEnvelope, WorkflowCursor
from .evidence import scope_snapshot, fact_records

import os
import warnings


def limits():
    result = {}
    for key, default, low, high in (("stage_dispatches", 12, 4, 12), ("repair_rounds", 2, 0, 2),
                                  ("review_steps", 6, 1, 6), ("review_tools", 12, 1, 12)):
        variable = {"stage_dispatches": "QIWEN_WORKFLOW_MAX_STAGE_DISPATCHES", "repair_rounds": "QIWEN_ACCEPTANCE_MAX_REPAIR_ROUNDS",
                    "review_steps": "QIWEN_REVIEW_MAX_MODEL_STEPS", "review_tools": "QIWEN_REVIEW_MAX_TOOL_CALLS"}[key]
        try:
            raw = os.getenv(variable)
            if raw is None and key == "stage_dispatches" and "QIWEN_ORCHESTRATOR_MAX_STAGE_DISPATCHES" in os.environ:
                warnings.warn("QIWEN_ORCHESTRATOR_MAX_STAGE_DISPATCHES is deprecated; use QIWEN_WORKFLOW_MAX_STAGE_DISPATCHES", DeprecationWarning, stacklevel=2)
                raw = os.environ["QIWEN_ORCHESTRATOR_MAX_STAGE_DISPATCHES"]
            number = int(raw if raw is not None else str(default))
            if not low <= number <= high:
                raise ValueError
        except ValueError:
            raise RuntimeError("Invalid configuration: " + variable) from None
        result[key] = number
    return result


def emit(kind, payload):
    context = model.invocation.get()
    if context:
        context.check()
        if context.emit:
            context.emit(kind, {"event_version": 1, **payload})


def bundle(state):
    result = copy.deepcopy(state["workflow_state"])
    if scope_snapshot(state).scope_sha256 != result["scope"]["scope_sha256"]:
        raise StageRejected({"stage": "finish", "blocking": True, "status": "rejected", "reasons": ["scope_changed"]})
    return result


def publish_context(data):
    if data.get("envelope"):
        envelope = RunEnvelope.model_validate(data["envelope"])
        envelope.workflow_cursor = WorkflowCursor.model_validate(data["cursor"])
        envelope.result_kind = data["draft"]["result_kind"] if data.get("draft") else None
        envelope.workflow_phase = ("awaiting_commit" if data.get("permit") else "terminal" if data["cursor"]["stage_status"] == "failed"
            else "verifying" if data["cursor"]["current_stage"] == "reviewer"
            else "repairing" if data.get("repair_ticket") else "consulting")
        data["envelope"] = envelope.model_dump()
    context = model.invocation.get()
    if context:
        context.architecture_version = ARCHITECTURE
        context.workflow_cursor = copy.deepcopy(data["cursor"])


def start(state):
    scope = scope_snapshot(state)
    cursor = WorkflowCursor(scope_sha256=scope.scope_sha256)
    row = one("SELECT source_message_id,source_files FROM chat_runs WHERE id=? AND user_id=?", (state["run_id"], state["user_id"]))
    if row is None:
        raise ValueError("Run must be registered before workflow execution")
    from ..consultation_followup import answer_preferences
    preferences = answer_preferences(state) if state.get("identity_mode") == "clinical" else {}
    focus = [state["message"][:300]]
    if preferences.get("skip_classics"):
        focus.append("用户要求不检索古籍，仍需核对实际方药来源及安全性。")
    if preferences.get("omit_dose"):
        focus.append("用户要求不展示剂量，仍须审核用药风险。")
    if preferences.get("comparison_only"):
        focus.append("方药仅作知识对照，禁止提出个人处方或确认适用性。")
    goal = ConsultationGoal(goal_id=str(uuid4()), answer_focus=focus,
        allowed_result_kinds=["knowledge"] if state.get("identity_mode") == "knowledge" else
            ["clinical_analysis"] if preferences.get("comparison_only") else ["clinical_analysis", "formula_reference"],
        completion_criteria=CRITERIA)
    envelope = RunEnvelope(workflow_cursor=cursor, run_id=state["run_id"], thread_id=state["thread_id"], user_id=state["user_id"],
        source_message_id=row["source_message_id"], original_query=state["message"], selected_upload_ids=json.loads(row["source_files"]),
        workflow_phase="consulting", result_kind=None, started_at=now(), scope=scope)
    data = {"envelope": envelope.model_dump(), "cursor": cursor.model_dump(), "scope": scope.model_dump(),
            "goal": goal.model_dump(), "facts": [f.model_dump() for f in fact_records(state)], "artifacts": [], "evidence": [],
            "candidate": None, "candidate_revision": 0, "prior_candidate_id": None, "findings": [], "repair_ticket": None,
            "draft": None, "review_attempt": None, "acceptance": None, "permit": None, "limits": limits(), "template_used": False}
    store.mark_architecture(state["run_id"])
    publish_context(data)
    updates = {"architecture_version": ARCHITECTURE, "policy_version": POLICY, "workflow_mode": "multi", "workflow_state": data,
               "input_pending_inquiry": copy.deepcopy(state.get("pending_inquiry", {}))}
    if state.get("identity_mode") == "knowledge":
        from ..knowledge import resolve_question
        question, topics, ambiguous = resolve_question(state)
        updates.update(knowledge_question=question, knowledge_state=topics, knowledge_ambiguous=ambiguous)
        if ambiguous:
            updates.update(intent_type="consult", pending_question="你想继续了解哪个中医概念？请说明概念名称。",
                           response="你想继续了解哪个中医概念？请说明概念名称。")
    return updates


def require_prefix(data, stage):
    from .artifacts import active_artifacts
    cursor = WorkflowCursor.model_validate(data["cursor"])
    if cursor.current_stage != stage or cursor.stage_status != "pending":
        raise ValueError("Stage dispatch does not match current cursor")
    active = {a.expert: a for a in active_artifacts(data)}
    for required in ORDER[:ORDER.index(stage)]:
        if required not in active or active[required].artifact_status == "need_user_input":
            raise ValueError("Missing completed predecessor")
        if not any(c["stage"] == required and c["lifecycle"] == "active" and c["artifact_ref"]
                   and c["artifact_ref"]["artifact_id"] == active[required].artifact_id for c in data["cursor"]["completed_stage_refs"]):
            raise ValueError("Missing actual stage execution")
    return cursor
