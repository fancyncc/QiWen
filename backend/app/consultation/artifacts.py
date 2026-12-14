"""Actual specialist execution, typed artifacts and candidate provenance."""
from __future__ import annotations

from uuid import uuid4

from .. import model
from ..db import connection, now
from . import store
from .contracts import (ArtifactRef, BianzhengPayload, CandidateEnvelope, CandidatePlan, CheckResult,
                        ClinicalBasisItem, DifferentialItem, ExpertArtifact, ExpertTask, FormulaComparisonItem,
                        FormulaPayload, HerbCheckItem, HerbPayload, StageCompletion, WorkflowCursor, canonical, digest)
from .evidence import scope_snapshot, register_evidence

import asyncio
from ..prescription import fingerprint
from .state import bundle, emit, publish_context


def active_artifacts(data):
    return [ExpertArtifact.model_validate(a) for a in data["artifacts"] if a["lifecycle"] == "active"]


def artifact_ref(artifact):
    artifact = artifact if isinstance(artifact, ExpertArtifact) else ExpertArtifact.model_validate(artifact)
    return ArtifactRef(artifact_id=artifact.artifact_id, revision=artifact.revision, payload_sha256=artifact.payload_sha256)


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
    from ..consultation_followup import answer_preferences, requested_formula
    refs = {a.expert: artifact_ref(a) for a in active_artifacts(data)}
    if stage == "bianzheng":
        return BianzhengPayload(knowledge_answers=raw.get("knowledge_answers", []), historical_fact_ids=raw.get("historical_fact_ids", []), syndrome_assessments=raw.get("syndrome_assessments", []), constitution_assessments=raw.get("constitution_assessments", []),
            conclusion=raw.get("conclusion", ""), summary=raw.get("summary", ""),
            supporting_fact_ids=raw.get("supporting_fact_ids", []), opposing_fact_ids=raw.get("opposing_fact_ids", []),
            clinical_basis=[ClinicalBasisItem(basis_id=str(uuid4()), statement=value["statement"], supporting_fact_ids=value["supporting_fact_ids"],
                                             opposing_fact_ids=value.get("opposing_fact_ids", []), evidence_ids=value["evidence_ids"])
                            for value in raw.get("clinical_basis", [])],
            differentials=[DifferentialItem(**value)
                           for value in raw.get("differentials", [])], treatment_principle=raw.get("treatment_principle", ""))
    if stage == "formula":
        candidate = _candidate(state, data, refs["bianzheng"])
        data["candidate"] = candidate.model_dump() if candidate else None
        comparison = raw.get("comparison", "")
        compared = [FormulaComparisonItem(
            formula_evidence_id=candidate.formula_evidence_ids[0], name=candidate.plan.name,
            supporting_fact_ids=raw.get("supporting_fact_ids", []), opposing_fact_ids=raw.get("opposing_fact_ids", []),
            fit_explanation=comparison[:1000], unmet_conditions=raw.get("uncertainties", [])[:10])] if candidate else []
        if not candidate and answer_preferences(state).get("comparison_only"):
            entry = requested_formula(state, observations)
            if entry and entry["name"] in comparison:
                ids = [e["evidence_id"] for e in data["evidence"] if e["kind"] == "formula"
                       and e["source_id"] == entry["name"] and e["verification_status"] == "source_verified"]
                if len(ids) == 1:
                    compared.append(FormulaComparisonItem(formula_evidence_id=ids[0], name=entry["name"],
                        supporting_fact_ids=[], opposing_fact_ids=[], fit_explanation=comparison[:1000],
                        unmet_conditions=raw.get("uncertainties", [])[:10]))
        return FormulaPayload(assessment_ref=refs["bianzheng"], comparison=comparison, compared_formulas=compared,
            selected_formula_evidence_id=candidate.formula_evidence_ids[0] if candidate else None,
            selection_reason=comparison[:1500], unmet_conditions=raw.get("uncertainties", [])[:10], candidate=candidate)
    plan = state.get("treatment_plan", {})
    candidate = data.get("candidate")
    successful = [o for o in observations if o.get("status") == "success"]
    def check(tool, fields, code):
        observations = [o for o in successful if o.get("tool") == tool]
        # A source comparison can have a full compatibility check without
        # becoming a patient-specific prescription or an approval.
        scope = items if tool == "check_herb_compatibility" else plan.get("herbs", [])
        herbs = {item["name"] for item in scope}
        failed = any(o["result"].get(k) for o in observations for k in fields)
        complete = any(herbs == set(o.get("arguments", {}).get("herbs", []))
                       and (tool != "check_herb_compatibility" or o["result"].get("status") == "passed")
                       for o in observations)
        return CheckResult(status="failed" if failed else "not_applicable" if not herbs or (
            not observations and not plan.get("herbs")) else "passed" if complete else "unknown",
            finding_codes=[code] if failed else [], evidence_ids=[],
            observation_ids=list(dict.fromkeys(o["observation_id"] for o in observations)))
    lookups = {o["result"]["name"]: o["result"] for o in successful if o.get("tool") == "lookup_herb" and o.get("result", {}).get("found")}
    checks = []
    items = plan.get("herbs", [])
    if not items and not candidate and answer_preferences(state).get("comparison_only"):
        entry = requested_formula(state)
        if entry:
            items = [dict(item, verification_status="not_requested") for item in entry["herbs"]]
    for item in items:
        lookup = lookups.get(item["name"])
        evidence = [e["evidence_id"] for e in data["evidence"] if e["kind"] == "herb" and e["source_id"] == item["name"]]
        checks.append(HerbCheckItem(herb_id=item["herb_id"], name=item["name"], identity_status="passed" if lookup and lookup.get("herb_id") == item["herb_id"] else "unknown",
            preparation_status="unknown", dosage_status=item.get("verification_status", "unverified"), evidence_ids=evidence,
            effect_explanation=lookup.get("effects", "") if lookup else "",
            risk_notes=[lookup["contraindications"]] if lookup and lookup.get("contraindications") else []))
    recommendation = {"approved": "no_objection", "revise": "revise_candidate", "rejected": "revise_candidate",
                      "clarify": "need_patient_input"}.get(raw["status"], "insufficient_evidence")
    if not candidate and recommendation == "no_objection" and state.get("identity_mode") == "clinical":
        recommendation = "insufficient_evidence"
    return HerbPayload(formula_ref=refs["formula"], candidate_id=candidate["candidate_id"] if candidate else None,
        candidate_sha256=candidate["plan_sha256"] if candidate else None,
        recommendation=recommendation,
        clinical_review=raw.get("clinical_review", ""), herb_checks=checks,
        compatibility=check("check_herb_compatibility", ("violations",), "compatibility_conflict"),
        patient_risk=check("check_user_risks", ("allergy_risks", "special_risks", "uncovered_allergens"), "known_special_risk"),
        problems=raw.get("problems", []), required_actions=raw.get("required_actions", []))


async def execute_expert(state, stage, specialist):
    from .. import workflow
    data = bundle(state)
    task = ExpertTask.model_validate(data["current_task"])
    emit("task.started", {"task_id": task.task_id, "expert": stage, "purpose": task.purpose, "repair_round": data["cursor"]["repair_round"]})
    try:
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
            artifact_status="need_user_input" if paused else "insufficient_evidence" if (
                receipt["status"] == "insufficient_evidence" or raw.get("information_gap") == "evidence") else "completed",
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
        publish_context(data)
        return {**result, "workflow_state": data, "plan_candidate_id": data["candidate"]["candidate_id"] if data.get("candidate") else None}
    except BaseException as exc:
        store.update_task(task.model_copy(update={"status": "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed", "finished_at": now()}))
        data["cursor"]["stage_status"] = "failed"
        publish_context(data)
        raise
