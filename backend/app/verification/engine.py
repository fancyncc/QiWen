"""Terminal review, bounded suffix repair, and explicit template exits."""
from __future__ import annotations

import asyncio
import copy
import json
import time
from uuid import uuid4

from langgraph.config import get_stream_writer

from .. import model
from ..db import connection, now
from ..prescription import fingerprint
from ..stage_acceptance import StageRejected
from ..consultation.contracts import *
from ..consultation import store
from ..consultation.state import bundle, start, emit, publish_context
from ..consultation.artifacts import active_artifacts, artifact_ref
from ..consultation.evidence import register_evidence
from . import agent
from .precheck import inspect, finding
from .package import freeze, build_package, artifact_manifest, evidence_manifest


RESTRICTED = "本轮结果尚未通过完整审查核验，药材清单已隐藏，暂不提供具体治疗方案、药材组成或剂量。请由执业中医师结合实际情况复核。"
UNAVAILABLE = "问答服务暂不可用，本轮未提供治疗建议，请稍后重试。"


def _questions(state, data, proposals=None, attempt_id=None):
    from ..consultation_followup import question_items, inquiry_progress, repeated_questions, SAFETY_QUESTION
    if proposals is None:
        text = state.get("pending_question") or ""
        items = [i["question"] for i in state.get("pending_inquiry", {}).get("items", [])] or question_items(text)
        proposals = [QuestionProposal(question_text=q, category="symptom", necessity="mandatory", related_fact_ids=[],
            reason=state.get("pending_inquiry", {}).get("reason", "补充当前阶段必要资料。"),
            proposed_by=state.get("clarification_stage") if state.get("clarification_stage") in ORDER else "workflow") for q in items if q.strip()]
    if len(proposals) > 3:
        raise model.InvalidModelOutput("Too many patient questions")
    known = {f["fact_id"] for f in data["facts"]}
    output = []
    for proposal in proposals:
        proposal = proposal if isinstance(proposal, QuestionProposal) else QuestionProposal.model_validate(proposal)
        if not set(proposal.related_fact_ids) <= known or proposal.necessity != "mandatory":
            raise model.InvalidModelOutput("Unbound or optional patient question")
        if attempt_id:
            proposal = proposal.model_copy(update={"proposed_by": "reviewer"})
            if state.get("identity_mode") != "clinical":
                raise model.InvalidModelOutput("Knowledge review cannot collect patient facts")
            remaining, _ = repeated_questions(state, {"questions": [proposal.question_text]})
            if not remaining or inquiry_progress(state)["routine_questions_closed"]:
                return []
            if proposal.category == "safety" and not SAFETY_QUESTION.search(proposal.question_text):
                proposal = proposal.model_copy(update={"category": "symptom"})
        key = digest([data["scope"]["scope_sha256"], proposal.question_text])
        if any(q["dedup_key"] == key for q in output):
            continue
        output.append(PendingQuestion(**proposal.model_dump(), question_id=str(uuid4()), run_id=state["run_id"], thread_id=state["thread_id"],
            subject=data["scope"]["subject"], episode_id=data["scope"]["episode_id"], scope_sha256=data["scope"]["scope_sha256"],
            dedup_key=key, status="pending", source_artifact_id=None, source_review_attempt_id=attempt_id,
            asked_message_id=None, answer_message_ids=[], created_at=now()).model_dump())
    data["pending_questions"] = output
    return output


def _public(data, permit, attempt, *, main):
    return {"schema_version": 1, "status": {"complete": "passed", "limited": "limited", "awaiting_input": "awaiting_input", "blocked_notice": "blocked"}[permit.release_status],
        "review_mode": attempt.review_mode, "main_chain_completed": main, "stage_order": list(ORDER),
        "acceptance_id": permit.acceptance_id, "review_attempt_id": attempt.review_attempt_id, "release_status": permit.release_status,
        "checked_criteria": [c.criterion for c in attempt.model_output.criteria] if attempt.model_output else ["scope_integrity", "answer_fidelity", "goal_completion"],
        "warning_codes": sorted({f["code"] for f in data["findings"] if not f["blocks_release"] and f["status"] != "resolved"}),
        "repair_rounds": data["cursor"]["repair_round"], "verified_at": now()}


def _decision(state, data, package, attempt, action, *, ticket_id=None, question_ids=None, template_id=None, permit_id=None):
    return AcceptanceDecision(acceptance_id=str(uuid4()), run_id=state["run_id"], review_attempt_id=attempt.review_attempt_id if attempt else None,
        package_id=package.package_id, package_sha256=package.package_sha256, action=action,
        reason_codes=sorted({f["code"] for f in data["findings"] if f["status"] != "resolved"}),
        gate_check_ids=[c.check_id for c in package.precheck_results],
        blocking_finding_ids=[f["finding_id"] for f in data["findings"] if f["blocks_release"] and f["status"] != "resolved"],
        repair_ticket_id=ticket_id, question_ids=question_ids or [], release_permit_id=permit_id,
        fallback_template_id=template_id, created_at=now())


def _record_decision(state, data, decision):
    store.append_decision(state["run_id"], "acceptance", decision, decision.acceptance_id)
    data["acceptance"] = decision.model_dump()
    emit("acceptance.decided", {"acceptance_id": decision.acceptance_id, "action": decision.action,
        "reason_codes": decision.reason_codes, "repair_round": data["cursor"]["repair_round"], "result_kind": data["draft"]["result_kind"]})


def _release(state, data, package, attempt, *, main):
    draft = package.draft
    permit_id = str(uuid4())
    decision = _decision(state, data, package, attempt, "release", permit_id=permit_id)
    reference = draft.presentation_payload.prescription_reference
    personal = bool(main and state.get("compatibility_check", {}).get("personal_plan_approved")
                    and state.get("prescription_review", {}).get("approved") and not state.get("safety_errors"))
    status = ("awaiting_input" if draft.result_kind == "clarification" else "blocked_notice" if draft.result_kind == "risk_notice"
              else "limited" if main and (state.get("analysis_only") or state.get("preliminary_analysis")
                   or draft.result_kind == "clinical_analysis" or any(a.artifact_status == "insufficient_evidence" for a in package.artifacts)) else "complete")
    permit = ReleasePermit(permit_id=permit_id, run_id=state["run_id"], acceptance_id=decision.acceptance_id,
        answer_candidate_id=draft.answer_candidate_id, review_attempt_id=attempt.review_attempt_id,
        package_sha256=package.package_sha256, scope_sha256=draft.scope_sha256, draft_sha256=draft.content_sha256,
        candidate_id=draft.candidate_id, candidate_sha256=draft.candidate_sha256,
        artifact_manifest_sha256=artifact_manifest(data), evidence_manifest_sha256=evidence_manifest(data),
        result_kind=draft.result_kind, release_status=status, capabilities=ReleaseCapabilities(show_assessment=main and state.get("identity_mode") == "clinical",
            show_formula_reference=bool(reference), show_verified_dosage=bool(reference and any(h.dosage.min is not None for h in reference.herbs)),
            show_personal_plan=personal), status="issued", issued_at=now(), consumed_at=None)
    if main:
        cursor = WorkflowCursor.model_validate(data["cursor"])
        if cursor.current_stage != "reviewer" or cursor.stage_status != "completed":
            raise ValueError("Review has not completed")
        transition = StageTransition(transition_id=str(uuid4()), run_id=state["run_id"], from_stage="reviewer", to_stage="finished",
            trigger="final_release", completed_dispatch_id=cursor.current_dispatch_id, repair_ticket_id=None,
            scope_sha256=cursor.scope_sha256, created_at=now())
        store.append_decision(state["run_id"], "stage_transition", transition, transition.transition_id)
        emit("workflow.stage_changed", {"transition_id": transition.transition_id, "from_stage": "reviewer", "to_stage": "finished",
            "trigger": "final_release", "repair_round": cursor.repair_round})
        cursor.current_stage, cursor.stage_index, cursor.stage_status = "finished", 5, "completed"
        data["cursor"] = cursor.model_dump()
        if data.get("repair_ticket"):
            ticket = RepairTicket.model_validate(data["repair_ticket"]).model_copy(update={"status": "closed", "closed_at": now()})
            store.update_repair(ticket)
            data["repair_ticket"] = ticket.model_dump()
    _record_decision(state, data, decision)
    store.save_permit(permit)
    data["permit"] = permit.model_dump()
    if permit.candidate_id:
        with connection() as db:
            db.execute("UPDATE candidates SET status='approved',updated_at=? WHERE id=? AND run_id=? AND kind='plan'",
                       (now(), permit.candidate_id, state["run_id"]))
    publish_context(data)
    return {"architecture_version": ARCHITECTURE, "policy_version": POLICY, "workflow_mode": "multi", "workflow_state": data,
        "response": draft.body_markdown, "consultation_notes": [n.model_dump() for n in draft.presentation_payload.notes],
        "frozen_presentation": draft.presentation_payload.model_dump(), "verification": _public(data, permit, attempt, main=main),
        "plan_candidate_id": permit.candidate_id, "acceptance_id": decision.acceptance_id, "release_permit_id": permit.permit_id}


def _targets(package):
    targets = {("scope", package.scope.scope_sha256): package.scope.model_dump(), ("draft", package.draft.draft_id): package.draft.model_dump()}
    for kind, values, key in (("fact", package.facts, "fact_id"), ("evidence", package.evidence, "evidence_id"),
                              ("artifact", package.artifacts, "artifact_id"), ("inquiry", package.pending_questions, "question_id")):
        targets.update({(kind, getattr(item, key)): item.model_dump() for item in values})
    if package.candidate:
        targets[("candidate", package.candidate.candidate_id)] = package.candidate.model_dump()
    return targets


def _apply_report(state, data, package, attempt, report):
    if {c.criterion for c in report.criteria} != set(package.required_criteria):
        raise model.InvalidModelOutput("Review omitted required criteria")
    mandatory = {"scope_integrity", "answer_fidelity", "goal_completion", "cross_artifact_consistency"}
    if state.get("identity_mode") == "clinical":
        mandatory |= {"fact_fidelity", "clinical_consistency"}
    if package.evidence:
        mandatory.add("evidence_integrity")
    if package.candidate or any(e.kind == "formula" for e in package.evidence):
        mandatory.add("formula_provenance")
    if package.candidate or any(e.kind == "herb" for e in package.evidence):
        mandatory.add("herb_safety")
    if package.candidate or package.draft.presentation_payload.prescription_reference:
        mandatory.add("dosage_integrity")
    if any(c.criterion in mandatory and c.status == "not_applicable" for c in report.criteria):
        raise model.InvalidModelOutput("Required review criterion cannot be skipped")
    targets = _targets(package)
    facts, evidence = {f.fact_id for f in package.facts}, {e.evidence_id for e in package.evidence}
    current_program_codes = {f["code"] for f in data["findings"] if f["origin"] == "deterministic" and f["status"] == "open"}
    for proposal in report.findings:
        target = targets.get((proposal.target_kind, proposal.target_id))
        if target is None or not set(proposal.fact_ids) <= facts or not set(proposal.evidence_ids) <= evidence:
            raise model.InvalidModelOutput("Review finding references invisible material")
        if proposal.target_revision is not None and target.get("revision") != proposal.target_revision:
            raise model.InvalidModelOutput("Review finding references a different revision")
        try:
            for part in proposal.field_path.split("/")[1:]:
                part = part.replace("~1", "/").replace("~0", "~")
                target = target[int(part)] if isinstance(target, list) else target[part]
        except (ValueError, IndexError, KeyError, TypeError):
            raise model.InvalidModelOutput("Review finding has an invalid field path") from None
        old = next((f for f in data["findings"] if f["status"] == "open" and (f["code"], f["target_id"], f["field_path"]) ==
                    (proposal.code, proposal.target_id, proposal.field_path)), None)
        if old:
            old["last_seen_attempt_id"] = attempt.review_attempt_id
            old["first_seen_attempt_id"] = old["first_seen_attempt_id"] or attempt.review_attempt_id
            store.save_finding(ReviewFinding.model_validate(old))
        else:
            item = finding(proposal, state, attempt.review_attempt_id)
            if item.target_kind == "artifact":
                item.responsible_stage = next(a.expert for a in package.artifacts if a.artifact_id == item.target_id)
            store.save_finding(item)
            data["findings"].append(item.model_dump())
    prior = {f.finding_id: f for f in package.open_findings}
    for resolution in report.resolution_evidence:
        old = prior.get(resolution.finding_id)
        if old is None or not resolution.explanation.strip():
            raise model.InvalidModelOutput("Unknown finding resolution")
        if old.origin == "deterministic" and old.code in current_program_codes:
            raise model.InvalidModelOutput("Cannot waive a current deterministic failure")
        active_refs = {a.artifact_id: artifact_ref(a) for a in package.artifacts}
        if any(active_refs.get(ref.artifact_id) != ref for ref in resolution.replacement_artifact_refs) or not set(resolution.evidence_ids) <= evidence:
            raise model.InvalidModelOutput("Resolution uses invalid replacement material")
        if not resolution.replacement_artifact_refs and not resolution.evidence_ids:
            raise model.InvalidModelOutput("Resolution requires actual replacement evidence")
        if old.target_kind == "artifact" and old.target_id in active_refs:
            raise model.InvalidModelOutput("The rejected artifact has not been replaced")
        item = next(f for f in data["findings"] if f["finding_id"] == old.finding_id)
        item.update(status="resolved", resolved_by_attempt_id=attempt.review_attempt_id, resolution=resolution.model_dump(), last_seen_attempt_id=attempt.review_attempt_id)
        store.save_finding(ReviewFinding.model_validate(item))
    if len(data["findings"]) > 50:
        raise model.InvalidModelOutput("Review finding capacity exceeded")
    blocking = [f for f in data["findings"] if f["blocks_release"] and f["status"] != "resolved"]
    if report.verdict == "pass" and blocking:
        raise model.InvalidModelOutput("Review pass conflicts with unresolved blocking findings")
    return blocking


def _repair(state, data, package, attempt, blocking):
    context = model.invocation.get()
    if any(f["responsible_stage"] == "workflow" or f["repairability"] == "nonrepairable" for f in blocking):
        raise StageRejected({"stage": "reviewer", "status": "rejected", "blocking": True, "reasons": ["scope_changed"]})
    if data["cursor"]["repair_round"] >= data["limits"]["repair_rounds"]:
        return None
    ranking = {"bianzheng": 0, "formula": 1, "herb": 2, "synthesis": 3}
    target = min((f["responsible_stage"] for f in blocking), key=ranking.get)
    # Candidate safety/source/dose problems always return through formula, then
    # herb, then review, as in the original multi-agent repair chain.
    if any(f["code"] in {"known_allergy", "compatibility_conflict", "known_special_risk", "composition_mismatch", "unsupported_selection",
                         "dose_source_missing", "dose_source_mismatch", "candidate_hash_mismatch"} for f in blocking):
        target = min([target, "formula"], key=ranking.get)
    if ranking[target] <= 1:
        if context.budget.used["candidate_revisions"] >= context.budget.limits["candidate_revisions"]:
            return None
        context.budget.consume("candidate_revisions")
    if data["cursor"]["stage_dispatch_count"] + (4 - ranking[target]) > data["limits"]["stage_dispatches"]:
        return None
    ticket_id = str(uuid4())
    decision = _decision(state, data, package, attempt, "repair", ticket_id=ticket_id)
    artifacts = [a for a in data["artifacts"] if a["lifecycle"] == "active" and ORDER.index(a["expert"]) >= ranking[target]]
    candidate_ids = [data["candidate"]["candidate_id"]] if data.get("candidate") and ranking[target] <= 1 else []
    ticket = RepairTicket(repair_ticket_id=ticket_id, run_id=state["run_id"], acceptance_id=decision.acceptance_id,
        repair_round=data["cursor"]["repair_round"] + 1, source_review_attempt_id=attempt.review_attempt_id,
        issue_ids=[f["finding_id"] for f in blocking], target_stage=target, resume_stage=ORDER[ranking[target]],
        required_changes=[f["required_change"] for f in blocking], invalidated_artifact_ids=[a["artifact_id"] for a in artifacts],
        invalidated_candidate_ids=candidate_ids, prior_draft_id=package.draft.draft_id, scope_sha256=package.scope.scope_sha256,
        status="executing", created_at=now(), closed_at=None)
    _record_decision(state, data, decision)
    store.append_decision(state["run_id"], "repair", ticket, ticket_id)
    store.invalidate(state["run_id"], ticket.invalidated_artifact_ids, candidate_ids)
    for a in artifacts:
        a["lifecycle"] = "superseded"
    for completion in data["cursor"]["completed_stage_refs"]:
        if completion["lifecycle"] == "active" and ORDER.index(completion["stage"]) >= ranking[target]:
            completion["lifecycle"] = "invalidated"
    for item in data["findings"]:
        if item["status"] == "open":
            item["status"] = "superseded"
            store.save_finding(ReviewFinding.model_validate(item))
    cursor = WorkflowCursor.model_validate(data["cursor"])
    transition = StageTransition(transition_id=str(uuid4()), run_id=state["run_id"], from_stage="reviewer", to_stage=ticket.resume_stage,
        trigger="review_repair", completed_dispatch_id=cursor.current_dispatch_id, repair_ticket_id=ticket_id,
        scope_sha256=cursor.scope_sha256, created_at=now())
    store.append_decision(state["run_id"], "stage_transition", transition, transition.transition_id)
    cursor.current_stage, cursor.stage_index, cursor.stage_status = ticket.resume_stage, ranking[target] + 1, "pending"
    cursor.repair_round, cursor.repair_ticket_id = ticket.repair_round, ticket_id
    data["cursor"], data["repair_ticket"], data["permit"] = cursor.model_dump(), ticket.model_dump(), None
    if candidate_ids:
        data["prior_candidate_id"], data["candidate"] = candidate_ids[0], None
    emit("artifact.invalidated", {"artifact_ids": ticket.invalidated_artifact_ids, "reason_code": "review_repair"})
    emit("repair.started", {"repair_ticket_id": ticket_id, "repair_round": ticket.repair_round, "target_stage": target,
        "reason_codes": decision.reason_codes})
    emit("workflow.stage_changed", {"transition_id": transition.transition_id, "from_stage": "reviewer", "to_stage": ticket.resume_stage,
        "trigger": "review_repair", "repair_round": ticket.repair_round})
    publish_context(data)
    raw_artifacts = {key: value for key, value in state.get("agent_artifacts", {}).items() if key in ORDER and ORDER.index(key) < ranking[target]}
    return {"workflow_state": data, "agent_artifacts": raw_artifacts, "safety_errors": [f["description"] for f in blocking],
        "safety_findings": [], "reviewer_approved": False, "response": "", "consultation_notes": [], "verification": {},
        "plan_candidate_id": data["candidate"]["candidate_id"] if data.get("candidate") else None,
        **({"treatment_plan": {"name": "等待重新比较来源", "herbs": []}, "herb_review": {}} if ranking[target] <= 1 else {})}


async def execute_review(state):
    from .. import workflow
    from ..agents.multi import synthesize_agents
    writer = get_stream_writer()
    started = time.monotonic()
    writer({"type": "stage", "stage": "reviewer", "label": "审核验收", "status": "start"})
    node_token = model.current_node.set("reviewer")
    data = bundle(state)
    attempt = None
    try:
        current = {**state, **synthesize_agents(state)}
        from ..profile_versions import propose
        current["profile_update_proposal"] = propose(current, data)
        # Existing deterministic rules normalize before the answer is frozen.
        if current.get("treatment_plan", {}).get("herbs"):
            current.update(workflow.fixed_safety(current))
        else:
            current.update(prescription_review={"approved": False, "compatibility_status": "not_checked", "dosage_status": "unverified",
                "errors": [], "warnings": ["本轮没有个人候选，不执行空药材清单配伍审批。"], "plan_hash": fingerprint(current.get("treatment_plan", {}))},
                compatibility_check={"status": "not_checked", "personal_plan_approved": False, "dosage_status": "not_requested"}, safety_errors=[], reviewed_hash="")
        if current.get("identity_mode") != "knowledge":
            current.update(workflow.finish(current))
        else:
            # Public knowledge never inherits patient-specific allergy prose.
            extra = []
            if any(o.get("tool") == "search_formulas" for o in current.get("agent_traces", {}).get("formula", [])):
                extra.append("## 方剂知识核对\n\n" + current.get("formula_reasoning", ""))
            if any(o.get("tool") == "lookup_herb" for o in current.get("agent_traces", {}).get("herb", [])):
                extra.append("## 本草知识核对\n\n" + current.get("herb_note", ""))
            if extra:
                current["response"] += "\n\n" + "\n\n".join(extra)
        draft = freeze(current, data)
        current.update(response=draft.body_markdown, consultation_notes=[n.model_dump() for n in draft.presentation_payload.notes])
        checks, findings = inspect(current, data, draft)
        for item in findings:
            store.save_finding(item)
            data["findings"].append(item.model_dump())
        data["draft"] = draft.model_dump()
        package = build_package(current, data, draft, checks)
        store.save_package(package)
        with connection() as db:
            index = db.execute("SELECT COUNT(*)+1 FROM review_attempts WHERE run_id=?", (state["run_id"],)).fetchone()[0]
        attempt = ReviewAttempt(review_attempt_id=data["review_attempt_id"], package_id=package.package_id, run_id=state["run_id"],
            dispatch_id=data["dispatch"]["dispatch_id"], stage_index=4, attempt_index=index, package_sha256=package.package_sha256,
            draft_sha256=draft.content_sha256, scope_sha256=package.scope.scope_sha256, candidate_sha256=draft.candidate_sha256,
            review_mode="agent", reviewer_role="reviewer", execution_status="running", model_output=None,
            finding_ids=[f.finding_id for f in findings], tool_observation_ids=[], failure_code=None, started_at=now(), finished_at=None)
        store.save_attempt(attempt)
        emit("verification.started", {"review_attempt_id": attempt.review_attempt_id, "draft_id": draft.draft_id, "review_mode": "agent", "attempt_index": index})
        result = await agent.review(package, current, data["limits"]["review_steps"], data["limits"]["review_tools"])
        model.invocation.get().check()
        report = ReviewModelOutput.model_validate(result.output)
        blocking = _apply_report(current, data, package, attempt, report)
        register_evidence({**current, "review_attempt_id": attempt.review_attempt_id}, "reviewer", result.observations)
        attempt = ReviewAttempt.model_validate({**attempt.model_dump(), "execution_status": "completed", "model_output": report.model_dump(),
            "finding_ids": [f["finding_id"] for f in data["findings"] if f["status"] != "resolved"],
            "tool_observation_ids": [o["observation_id"] for o in result.observations if o.get("observation_id")], "finished_at": now()})
        store.save_attempt(attempt)
        data["review_attempt"] = attempt.model_dump()
        cursor = WorkflowCursor.model_validate(data["cursor"])
        cursor.stage_status = "completed"
        cursor.completed_stage_refs.append(StageCompletion(dispatch_id=cursor.current_dispatch_id, stage="reviewer", artifact_ref=None,
            review_attempt_id=attempt.review_attempt_id, outcome={"pass": "passed", "reject": "rejected"}.get(report.verdict, report.verdict),
            lifecycle="active", scope_sha256=cursor.scope_sha256, completed_at=now()))
        data["cursor"] = cursor.model_dump()
        emit("verification.completed", {"review_attempt_id": attempt.review_attempt_id, "execution_status": "completed", "verdict": report.verdict,
            "warning_codes": sorted({f["code"] for f in data["findings"] if not f["blocks_release"]})})
        writer({"type": "stage", "stage": "reviewer", "label": "审核验收", "status": "done", "outcome": report.verdict,
                "elapsed_ms": round((time.monotonic() - started) * 1000)})
        if report.verdict == "pass":
            released = _release(current, data, package, attempt, main=True)
            return {**{k: v for k, v in current.items() if k not in state or v != state[k]}, **released, "reviewer_approved": True,
                    "reviewer_hash": fingerprint(current.get("treatment_plan", {}))}
        if report.verdict == "revise" and blocking:
            repaired = _repair(current, data, package, attempt, blocking)
            if repaired:
                return repaired
        if report.verdict == "needs_input":
            questions = _questions(current, data, report.question_proposals, attempt.review_attempt_id)
            if questions:
                decision = _decision(current, data, package, attempt, "ask_user", question_ids=[q["question_id"] for q in questions])
                _record_decision(current, data, decision)
                from ..consultation_followup import pending_inquiry
                raw = {"questions": [q["question_text"] for q in questions], "followup_reason": report.summary}
                current.update(intent_type="consult", clarification_stage="reviewer", pending_question="\n".join(raw["questions"]),
                               **pending_inquiry(current, raw, "reviewer"))
                return {**current, **finish_auxiliary({**current, "workflow_state": data})}
        decision = _decision(current, data, package, attempt, "restrict", template_id="restricted_v1")
        _record_decision(current, data, decision)
        current.update(intent_type="safety_rejected", response=RESTRICTED, consultation_notes=[], safety_errors=["审核验收未通过"])
        return {**current, **finish_auxiliary({**current, "workflow_state": data}, template_id="restricted_v1")}
    except BaseException as exc:
        if attempt is not None and attempt.execution_status == "running":
            failure = "cancelled" if isinstance(exc, asyncio.CancelledError) else "budget_exceeded" if getattr(model.invocation.get().budget, "exhausted", None) else "invalid_review_output" if isinstance(exc, (model.InvalidModelOutput, ValueError)) else "provider_unavailable"
            failed = ReviewAttempt.model_validate({**attempt.model_dump(), "execution_status": "cancelled" if failure == "cancelled" else "invalid_output" if failure == "invalid_review_output" else "unavailable",
                "failure_code": failure, "finished_at": now()})
            store.save_attempt(failed)
        writer({"type": "stage", "stage": "reviewer", "label": "审核验收", "status": "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed",
                "elapsed_ms": round((time.monotonic() - started) * 1000)})
        data["cursor"]["stage_status"] = "failed"
        publish_context(data)
        raise
    finally:
        model.current_node.reset(node_token)


def finish_auxiliary(state, template_id=None):
    from ..consultation_followup import inquiry_progress
    exhausted = bool(state.get("pending_question") and inquiry_progress(state)["routine_questions_closed"])
    if exhausted:
        state = {**state, "pending_question": "", "pending_inquiry": {}, "intent_type": "safety_advisory", "agent_stop": "",
                 "response": "本会话已达到两轮追问上限。已提供的信息仍予保留，尚缺的必要资料保持未知，本轮仅能完成受限整理；个人用药适用性请由执业医师核对。"}
        template_id = "preflight_v1"
    initial = start(state) if not state.get("workflow_state") else {}
    current = {**state, **initial}
    data = bundle(current)
    if data["template_used"]:
        raise StageRejected({"stage": "finish", "status": "rejected", "blocking": True, "reasons": ["safety_rejected"]})
    data["template_used"] = True
    if not template_id:
        template_id = "requirements_v1" if current.get("intent_type") == "requirements" else "unavailable_v1" if "preflight_unavailable" in current.get("preflight", {}).get("risk_categories", []) else "clarification_v1" if current.get("intent_type") == "consult" else "preflight_v1"
    if template_id == "restricted_v1":
        current.update(response=RESTRICTED, intent_type="safety_rejected")
    elif template_id == "unavailable_v1":
        from ..safety_context import response_for
        current["response"] = response_for(current["safety_state"], current["preflight"])
    elif template_id in {"preflight_v1", "requirements_v1"}:
        # A stored ordinary question never takes precedence over this run's gate.
        if not current.get("response"):
            raise ValueError("Missing current auxiliary response")
    elif current.get("agent_stop") == "need_user_input" or current.get("pending_question"):
        from ..safety import contains_dosing
        questions = data.get("pending_questions") or _questions(current, data)
        if not questions or any(contains_dosing(q["question_text"]) for q in questions):
            raise model.InvalidModelOutput("Invalid clarification template parameters")
        current["response"] = "为了继续整理信息，请补充：\n\n" + "\n".join(f"{i+1}. {q['question_text']}" for i, q in enumerate(questions))
        current["intent_type"] = "consult"
    elif template_id == "clarification_v1" and not current.get("response"):
        raise ValueError("Missing deterministic clarification")
    if template_id not in {"requirements_v1", "preflight_v1", "unavailable_v1", "clarification_v1", "restricted_v1"}:
        raise ValueError("Unknown response template")
    current.update(consultation_notes=[])
    draft = freeze(current, data, template_id=template_id)
    data["draft"] = draft.model_dump()
    checks, _ = inspect(current, data, draft)
    package = build_package(current, data, draft, checks)
    store.save_package(package)
    with connection() as db:
        index = db.execute("SELECT COUNT(*)+1 FROM review_attempts WHERE run_id=?", (state["run_id"],)).fetchone()[0]
    attempt = ReviewAttempt(review_attempt_id=str(uuid4()), package_id=package.package_id, run_id=state["run_id"],
        dispatch_id=None, stage_index=None, attempt_index=index, package_sha256=package.package_sha256,
        draft_sha256=draft.content_sha256, scope_sha256=package.scope.scope_sha256, candidate_sha256=None,
        review_mode="deterministic_template", reviewer_role=None, execution_status="completed", model_output=None,
        finding_ids=[], tool_observation_ids=[], failure_code=None, started_at=now(), finished_at=now())
    store.save_attempt(attempt)
    data["review_attempt"] = attempt.model_dump()
    released = _release(current, data, package, attempt, main=False)
    return {**initial, **released, **({"pending_question": "", "pending_inquiry": {}, "agent_stop": ""} if exhausted else {}), "intent_type": current.get("intent_type"), "response": draft.body_markdown,
            "consultation_notes": [], "treatment_plan": {"name": "未发布个人候选", "herbs": []}, "plan_candidate_id": None}
