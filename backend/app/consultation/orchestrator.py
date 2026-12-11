"""A fixed-stage orchestrator. Models organize tasks; code owns transitions."""
from __future__ import annotations

import asyncio
import copy
import json
import os
from uuid import uuid4

from .. import model
from ..db import connection, one, now
from ..prescription import fingerprint, names
from ..stage_acceptance import StageRejected
from . import store
from .contracts import *
from .evidence import scope_snapshot, fact_records, register_evidence


def limits():
    result = {}
    for key, default, low, high in (("stage_dispatches", 12, 4, 12), ("repair_rounds", 2, 0, 2),
                                  ("review_steps", 6, 1, 6), ("review_tools", 12, 1, 12)):
        variable = {"stage_dispatches": "QIWEN_ORCHESTRATOR_MAX_STAGE_DISPATCHES", "repair_rounds": "QIWEN_ACCEPTANCE_MAX_REPAIR_ROUNDS",
                    "review_steps": "QIWEN_REVIEW_MAX_MODEL_STEPS", "review_tools": "QIWEN_REVIEW_MAX_TOOL_CALLS"}[key]
        try:
            number = int(os.getenv(variable, str(default)))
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
    result = copy.deepcopy(state["orchestration"])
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
        raise ValueError("Run must be registered before orchestration")
    goal = ConsultationGoal(goal_id=str(uuid4()), answer_focus=[state["message"][:300]],
        allowed_result_kinds=["knowledge"] if state.get("identity_mode") == "knowledge" else ["clinical_analysis", "formula_reference"],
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
    updates = {"architecture_version": ARCHITECTURE, "policy_version": POLICY, "workflow_mode": "multi", "orchestration": data,
               "input_pending_inquiry": copy.deepcopy(state.get("pending_inquiry", {}))}
    if state.get("identity_mode") == "knowledge":
        from ..knowledge import resolve_question
        question, topics, ambiguous = resolve_question(state)
        updates.update(knowledge_question=question, knowledge_state=topics, knowledge_ambiguous=ambiguous)
        if ambiguous:
            updates.update(intent_type="consult", pending_question="你想继续了解哪个中医概念？请说明概念名称。",
                           response="你想继续了解哪个中医概念？请说明概念名称。")
    return updates


def active_artifacts(data):
    return [ExpertArtifact.model_validate(a) for a in data["artifacts"] if a["lifecycle"] == "active"]


def artifact_ref(artifact):
    artifact = artifact if isinstance(artifact, ExpertArtifact) else ExpertArtifact.model_validate(artifact)
    return ArtifactRef(artifact_id=artifact.artifact_id, revision=artifact.revision, payload_sha256=artifact.payload_sha256)


def require_prefix(data, stage):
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


async def prepare_current(state):
    data = bundle(state)
    stage = data["cursor"]["current_stage"]
    cursor = require_prefix(data, stage)
    if cursor.stage_dispatch_count >= data["limits"]["stage_dispatches"]:
        from ..agents.runtime import AgentLoopError
        raise AgentLoopError("Stage dispatch limit reached", "step_limit")
    refs = [artifact_ref(a) for a in active_artifacts(data)]
    ticket = data.get("repair_ticket")
    goal_text = {"bianzheng": "解释原始问题，形成有依据的辨证或知识分析，保留否定、未知、鉴别和治法。",
                 "formula": "依据完整辨证及治法比较真实来源方剂；不合适时明确空候选。",
                 "herb": "承接方剂产物，实际核对药材、炮制、配伍、已知风险和剂量依据；无候选明确核对范围。",
                 "reviewer": "独立验收原始Query、三个专业产物及完整最终正文、卡片、来源和风险表达。"}[stage]
    proposed = dict(current_stage=stage, action="dispatch_current", purpose="repair" if ticket else "initial", goal_text=goal_text,
        input_artifact_ids=[r.artifact_id for r in refs], evidence_ids=[], issue_ids=ticket["issue_ids"] if ticket else [], question_ids=[],
        repair_ticket_id=ticket["repair_ticket_id"] if ticket else None, reason_code="review_repair" if ticket else "initial_analysis" if stage == "bianzheng" else "upstream_ready")
    if model.MODEL_MODE != "mock":
        from ..consultation_followup import inquiry_progress
        payload = {"original_query": state["message"], "current_stage": stage, "stage_order": ORDER,
            "facts": data["facts"], "profile": state.get("profile", {}) if state.get("identity_mode") == "clinical" else {},
            "inquiry_progress": inquiry_progress(state),
            "prior_artifacts": [{"artifact_id": a.artifact_id, "revision": a.revision, "expert": a.expert,
                "payload": a.payload.model_dump(), "information_gap": a.information_gap, "uncertainties": a.uncertainties}
                for a in active_artifacts(data)], "repair_requirements": ticket,
            "allowed_action": "dispatch_current", "allowed_artifact_ids": proposed["input_artifact_ids"],
            "allowed_evidence_ids": [e["evidence_id"] for e in data["evidence"]]}
        for repair in range(2):
            value = await model.acomplete_json("你是岐问Orchestrator。主链固定为辨证→方剂→本草→审核。"
                "仅为给定current_stage组织任务重点，action必须为dispatch_current，不能选择或跳过其他Agent。"
                "保留全部前序产物ID，引用仅限允许的ID；不修改病例、不作审核批准。"
                "需要返工时遵守已给返工要求。purpose和repair_ticket_id按repair_requirements原样绑定。"
                "输出严格Schema，goal_text写当前阶段具体任务，reason_code为upstream_ready、initial_analysis或review_repair。"
                + ("上次输出与固定阶段契约不符，请修正。" if repair else ""),
                json.dumps(payload, ensure_ascii=False), role="orchestrator", schema=OrchestratorDecision, stream_output=False)
            try:
                decision = OrchestratorDecision.model_validate(value)
                if (decision.current_stage != stage or decision.action != "dispatch_current"
                    or set(decision.input_artifact_ids) != set(proposed["input_artifact_ids"])
                    or not set(decision.evidence_ids) <= set(payload["allowed_evidence_ids"])
                    or decision.repair_ticket_id != proposed["repair_ticket_id"]
                    or set(decision.issue_ids) != set(proposed["issue_ids"]) or decision.question_ids
                    or decision.purpose != proposed["purpose"]):
                    raise ValueError("Dispatch attempts to change stage or scope")
                break
            except ValueError:
                if repair:
                    raise model.InvalidModelOutput("Invalid orchestrator dispatch") from None
                model.invocation.get().budget.consume("format_repairs")
    else:
        decision = OrchestratorDecision.model_validate(proposed)
    decision_id, dispatch_id = str(uuid4()), str(uuid4())
    store.append_decision(state["run_id"], "orchestrator", {**decision.model_dump(), "decision_id": decision_id,
        "run_id": state["run_id"], "decision_index": cursor.stage_dispatch_count + 1, "scope_sha256": cursor.scope_sha256,
        "created_at": now(), "decision_sha256": digest(decision)}, decision_id)
    emit("orchestrator.decision", {"decision_id": decision_id, "decision_index": cursor.stage_dispatch_count + 1,
        "current_stage": stage, "action": decision.action, "reason_code": decision.reason_code})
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
            evidence_ids=decision.evidence_ids, issue_ids=decision.issue_ids, expected_payload_type=stage + ".v1",
            tool_allowlist=tool_names, max_model_steps={"bianzheng": 6, "formula": 8, "herb": 12}[stage],
            status="running", created_at=now(), started_at=now(), finished_at=None)
        store.save_task(task, digest([stage, task.purpose, cursor.scope_sha256, [r.model_dump() for r in refs], task.issue_ids,
                                     [e["source_sha256"] for e in data["evidence"]]]))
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
    return {"orchestration": data, "orchestrator_task": task.model_dump() if task else {"goal_text": decision.goal_text},
            "review_attempt_id": review_id}


def _candidate(state, data, assessment):
    from ..formula_selection import matches_source
    plan = state.get("treatment_plan", {})
    sources = [e for e in data["evidence"] if e["kind"] == "formula"]
    matching = []
    from .evidence import structured_source
    for source in sources:
        row = structured_source("formula", source["source_id"])
        if row and matches_source(plan, [row]):
            matching.append(source)
    if not plan.get("herbs") or not matching or state.get("identity_mode") == "knowledge":
        return None
    data["candidate_revision"] += 1
    candidate = CandidateEnvelope(candidate_id=str(uuid4()), revision=data["candidate_revision"],
        supersedes_candidate_id=data.get("prior_candidate_id"), scope_sha256=data["scope"]["scope_sha256"],
        assessment_ref=assessment, formula_evidence_ids=[e["evidence_id"] for e in matching], plan=CandidatePlan.model_validate(plan),
        plan_sha256=fingerprint(plan), status="draft")
    with connection() as db:
        db.execute("INSERT INTO candidates(id,run_id,status,plan,kind,metadata_json,created_at,updated_at) VALUES(?,?,'generated',?,'plan',?,?,?)",
            (candidate.candidate_id, state["run_id"], canonical(candidate.plan), canonical(candidate), now(), now()))
    return candidate


def _payload(stage, state, data, raw, observations):
    refs = {a.expert: artifact_ref(a) for a in active_artifacts(data)}
    if stage == "bianzheng":
        return BianzhengPayload(syndrome=raw.get("syndrome", ""), conclusion=raw.get("conclusion", ""), summary=raw.get("summary", ""),
            supporting_fact_ids=raw.get("supporting_fact_ids", []), opposing_fact_ids=raw.get("opposing_fact_ids", []),
            clinical_basis=[ClinicalBasisItem(basis_id=str(uuid4()), statement=value, supporting_fact_ids=[], evidence_ids=[])
                            for value in raw.get("clinical_basis", [])],
            differentials=[DifferentialItem(name=value[:200], supporting_fact_ids=[], opposing_fact_ids=[], unknown_items=[], explanation=value)
                           for value in raw.get("differentials", [])], treatment_principle=raw.get("treatment_principle", ""), confidence=raw.get("confidence"))
    if stage == "formula":
        candidate = _candidate(state, data, refs["bianzheng"])
        data["candidate"] = candidate.model_dump() if candidate else None
        comparison = raw.get("comparison", "")
        return FormulaPayload(assessment_ref=refs["bianzheng"], comparison=comparison, compared_formulas=[FormulaComparisonItem(
            formula_evidence_id=candidate.formula_evidence_ids[0], name=candidate.plan.name, supporting_fact_ids=[], opposing_fact_ids=[],
            fit_explanation=comparison[:1000], unmet_conditions=raw.get("uncertainties", [])[:10])] if candidate else [],
            selected_formula_evidence_id=candidate.formula_evidence_ids[0] if candidate else None,
            selection_reason=comparison[:1500], unmet_conditions=raw.get("uncertainties", [])[:10], candidate=candidate)
    plan = state.get("treatment_plan", {})
    candidate = data.get("candidate")
    successful = [o for o in observations if o.get("status") == "success"]
    compatibility = next((o for o in reversed(successful) if o.get("tool") == "check_herb_compatibility"), None)
    risk = next((o for o in reversed(successful) if o.get("tool") == "check_user_risks"), None)
    compat_failed = bool(compatibility and compatibility.get("result", {}).get("violations"))
    risk_failed = bool(risk and any(risk.get("result", {}).get(k) for k in ("allergy_risks", "special_risks", "uncovered_allergens")))
    def check(observation, failed, codes):
        return CheckResult(status="not_applicable" if not plan.get("herbs") else "failed" if failed else "passed" if observation else "unknown",
            finding_codes=codes if failed else [], evidence_ids=[], observation_ids=[observation["observation_id"]] if observation else [])
    lookups = {o["result"]["name"]: o["result"] for o in successful if o.get("tool") == "lookup_herb" and o.get("result", {}).get("found")}
    checks = []
    for item in plan.get("herbs", []):
        lookup = lookups.get(item["name"])
        evidence = [e["evidence_id"] for e in data["evidence"] if e["kind"] == "herb" and e["source_id"] == item["name"]]
        checks.append(HerbCheckItem(herb_id=item["herb_id"], name=item["name"], identity_status="passed" if lookup and lookup.get("herb_id") == item["herb_id"] else "unknown",
            preparation_status="unknown", dosage_status=item.get("verification_status", "unverified"), evidence_ids=evidence,
            effect_explanation=lookup.get("effects", "") if lookup else "", risk_notes=[]))
    return HerbPayload(formula_ref=refs["formula"], candidate_id=candidate["candidate_id"] if candidate else None,
        candidate_sha256=candidate["plan_sha256"] if candidate else None,
        recommendation={"approved": "no_objection", "revise": "revise_candidate", "rejected": "revise_candidate", "clarify": "need_patient_input"}.get(raw["status"], "insufficient_evidence"),
        clinical_review=raw.get("clinical_review", ""), herb_checks=checks,
        compatibility=check(compatibility, compat_failed, ["compatibility_conflict"]), patient_risk=check(risk, risk_failed, ["known_special_risk"]),
        problems=raw.get("problems", []), required_actions=raw.get("required_actions", []))


async def execute_current(state):
    from .. import workflow
    from ..agents import multi
    data = bundle(state)
    stage = data["cursor"]["current_stage"]
    if stage == "reviewer":
        from ..verification.engine import execute_review
        return await execute_review(state)
    task = ExpertTask.model_validate(data["current_task"])
    emit("task.started", {"task_id": task.task_id, "expert": stage, "purpose": task.purpose, "repair_round": data["cursor"]["repair_round"]})
    try:
        if state.get("identity_mode") == "knowledge":
            from .knowledge_agents import run
            async def specialist(current):
                return await run(stage, current)
        else:
            specialist = {"bianzheng": multi.bianzheng_agent, "formula": multi.formula_agent, "herb": multi.herb_agent}[stage]
        result = await workflow.instrument(stage, specialist)(state)
        merged = {**state, **result}
        if scope_snapshot(merged).scope_sha256 != data["scope"]["scope_sha256"]:
            raise ValueError("Specialist changed the scope")
        context = model.invocation.get()
        observations = context.stage_observations.get(stage, [])
        evidence = {e["evidence_id"]: e for e in data["evidence"]}
        evidence.update({e.evidence_id: e.model_dump() for e in register_evidence(merged, stage, observations)})
        data["evidence"] = list(evidence.values())
        if len(data["evidence"]) > 128:
            raise ValueError("Evidence capacity exceeded")
        raw = result.get("agent_artifacts", {}).get(stage) or context.stage_artifacts.get(stage)
        if raw is None:
            raise ValueError("Specialist did not produce an actual artifact")
        payload = _payload(stage, merged, data, raw, observations)
        paused = merged.get("agent_stop") == "need_user_input"
        receipt = next(r for r in reversed(context.acceptances) if r["stage"] == stage)
        receipt_id = receipt.setdefault("receipt_id", str(uuid4()))
        prior = next((a for a in reversed(data["artifacts"]) if a["expert"] == stage), None)
        artifact = ExpertArtifact(artifact_id=str(uuid4()), run_id=state["run_id"], task_id=task.task_id, expert=stage,
            revision=prior["revision"] + 1 if prior else 1, supersedes_artifact_id=prior["artifact_id"] if prior else None,
            scope_sha256=data["scope"]["scope_sha256"], input_artifact_refs=task.input_artifact_refs,
            artifact_status="need_user_input" if paused else "insufficient_evidence" if receipt["status"] == "insufficient_evidence" else "completed",
            information_gap=raw.get("information_gap", "none"), question_ids=[], uncertainties=raw.get("uncertainties", []),
            evidence_ids=raw.get("evidence_ids", []), payload=payload, payload_sha256=digest(payload), acceptance_receipt_id=receipt_id,
            lifecycle="active", created_at=now())
        if paused:
            from ..verification.engine import _questions
            questions = _questions(merged, data)
            for question in questions:
                question["source_artifact_id"] = artifact.artifact_id
            artifact.question_ids = [q["question_id"] for q in questions]
        store.save_artifact(artifact, receipt)
        data["artifacts"].append(artifact.model_dump())
        task = task.model_copy(update={"status": "completed", "finished_at": now()})
        store.update_task(task)
        cursor = WorkflowCursor.model_validate(data["cursor"])
        cursor.completed_stage_refs.append(StageCompletion(dispatch_id=task.dispatch_id, stage=stage, artifact_ref=artifact_ref(artifact),
            review_attempt_id=None, outcome="needs_input" if paused else "no_candidate" if stage == "formula" and not data.get("candidate")
            else "insufficient_evidence" if artifact.artifact_status == "insufficient_evidence" else "completed", lifecycle="active",
            scope_sha256=cursor.scope_sha256, completed_at=now()))
        cursor.stage_status = "awaiting_input" if paused else "completed"
        data["cursor"] = cursor.model_dump()
        emit("task.completed", {"task_id": task.task_id, "expert": stage, "artifact_id": artifact.artifact_id, "artifact_status": artifact.artifact_status})
        if not paused:
            advance(state, data)
        publish_context(data)
        return {**result, "orchestration": data, "plan_candidate_id": data["candidate"]["candidate_id"] if data.get("candidate") else None}
    except BaseException as exc:
        store.update_task(task.model_copy(update={"status": "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed", "finished_at": now()}))
        data["cursor"]["stage_status"] = "failed"
        publish_context(data)
        raise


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
