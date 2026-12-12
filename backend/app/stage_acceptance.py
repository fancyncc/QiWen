"""Deterministic stage receipts. Only structured references are machine-verified."""
from __future__ import annotations

import hashlib
import json


STAGES = {"bianzheng", "formula", "herb", "reviewer", "safety", "finish"}
STATUSES = {"passed", "needs_input", "insufficient_evidence", "rejected"}
REASONS = {
    "contract_satisfied", "patient_input_required", "evidence_gap", "no_candidate",
    "unknown_evidence_reference", "invalid_supporting_fact", "invalid_opposing_fact",
    "scope_changed", "unconfirmed_subject", "composition_not_sourced", "unknown_plan_source",
    "tool_risk_ignored", "candidate_rejected", "review_fingerprint_mismatch",
    "safety_rejected", "missing_stage", "candidate_changed", "empty_assessment",
    "missing_question",
}


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def scope_signature(state: dict) -> str:
    safe = state.get("safety_state", {})
    return digest({"user": state.get("user_id"), "thread": state.get("thread_id"), "run": state.get("run_id"),
                   "subject": safe.get("subject"), "confirmed": safe.get("subject_confirmed"),
                   "epoch": safe.get("subject_epoch"), "episode": state.get("episode_id"),
                   "profile": state.get("profile", {}), "facts": state.get("symptom_facts", [])})


class StageRejected(RuntimeError):
    stop_code = "stage_rejected"
    public_message = "本轮阶段验收未通过，已停止，未提交最终答复，请稍后重试。"

    def __init__(self, receipt: dict):
        self.receipt = receipt
        super().__init__("Stage acceptance rejected")


def source_ids(observations: list[dict]) -> set[str]:
    """Extract only known evidence fields from successful, program-owned results."""
    ids = set()
    for observation in observations:
        if observation.get("status") != "success":
            continue
        data = observation.get("result", {})
        if not isinstance(data, dict):
            continue
        for key in ("documents", "evidence"):
            ids.update(row["id"] for row in data.get(key, []) if isinstance(row, dict) and isinstance(row.get("id"), str))
        ids.update(value for value in data.get("source_ids", []) if isinstance(value, str))
        for row in data.get("formulas", []):
            for herb in row.get("herbs", []):
                if isinstance(herb, dict):
                    ids.update(value for value in herb.get("source_ids", []) if isinstance(value, str))
    return ids


def evaluate_stage(stage: str, state: dict, artifact: dict, *, observations=(), sources=(),
                   visible_observations=None, visible_docs=None) -> dict:
    from .consultation_followup import needs_patient_answer
    from .formula_selection import matches_source
    from .prescription import fingerprint

    if stage not in STAGES:
        raise ValueError("Unsupported acceptance stage")
    allowed = source_ids(list(observations))
    allowed.update(source_ids([{"status": "success", "result": {"formulas": list(sources)}}]))
    allowed.update(row["id"] for row in state.get("docs", []) if isinstance(row.get("id"), str))
    visible = (source_ids(list(observations) if visible_observations is None else visible_observations)
               | {row["id"] for row in (state.get("docs", []) if visible_docs is None else visible_docs)
                  if isinstance(row.get("id"), str)})
    if visible_observations is None:
        visible |= source_ids([{"status": "success", "result": {"formulas": list(sources)}}])
    reasons, status, blocking = [], "passed", False

    def reject(reason):
        nonlocal status, blocking
        reasons.append(reason)
        status, blocking = "rejected", True

    def limit(reason):
        nonlocal status
        reasons.append(reason)
        if status == "passed":
            status = "insufficient_evidence"

    if set(artifact.get("evidence_ids", [])) - visible:
        reject("unknown_evidence_reference")
    safe = state.get("safety_state", {})
    if stage in {"bianzheng", "formula", "herb"} and state.get("identity_mode") == "clinical" and not safe.get("subject_confirmed"):
        reject("unconfirmed_subject")
    from .fact_catalog import catalog
    facts = catalog(state)
    for claim in [artifact, *artifact.get("syndrome_assessments", []), *artifact.get("clinical_basis", []), *artifact.get("differentials", [])]:
        if not isinstance(claim, dict):
            reject("invalid_supporting_fact")
            continue
        for field, code in (("supporting_fact_ids", "invalid_supporting_fact"), ("opposing_fact_ids", "invalid_opposing_fact")):
            for ref in claim.get(field, []):
                usage = "support" if field == "supporting_fact_ids" else "opposition"
                if ref not in facts or usage not in facts[ref]["allowed_usages"]:
                    reject(code)
        if set(claim.get("evidence_ids", [])) - visible:
            reject("unknown_evidence_reference")
    for assessment in artifact.get("constitution_assessments", []):
        if safe.get("subject") != "self" or any(ref not in facts for ref in assessment.get("basis_fact_ids", [])):
            reject("invalid_supporting_fact")
    for ref in artifact.get("historical_fact_ids", []):
        if ref not in facts or "history" not in facts[ref]["allowed_usages"]:
            reject("invalid_opposing_fact")
    expected_queries = {item["query_id"] for item in state.get("knowledge_query_items", [])}
    seen_queries = set()
    for answer in artifact.get("knowledge_answers", []):
        if answer["query_id"] not in expected_queries or answer["query_id"] in seen_queries or set(answer.get("evidence_ids", [])) - visible:
            reject("unknown_evidence_reference")
        seen_queries.add(answer["query_id"])
    if stage == "bianzheng" and state.get("identity_mode") == "clinical" and expected_queries - seen_queries:
        reject("unknown_evidence_reference")
    if stage == "bianzheng" and not artifact.get("conclusion", "").strip() and not needs_patient_answer(artifact):
        reject("empty_assessment")
    if artifact.get("information_gap") == "evidence":
        limit("evidence_gap")
    if stage == "formula" and not needs_patient_answer(artifact):
        plan = artifact.get("plan") or {key: artifact.get(key) for key in ("name", "herbs")}
        if not plan.get("herbs"):
            limit("no_candidate")
        else:
            all_sources = list(sources) + [row for item in observations if item.get("status") == "success"
                                         for row in item.get("result", {}).get("formulas", [])]
            plan_refs = {ref for herb in plan["herbs"] for ref in herb.get("source_ids", [])}
            if plan_refs - allowed:
                reject("unknown_plan_source")
            if not matches_source(plan, all_sources):
                limit("composition_not_sourced")
    if stage == "herb":
        risks = any(item.get("status") == "success" and (
            item.get("result", {}).get("violations") or item.get("result", {}).get("allergy_risks")
            or item.get("result", {}).get("special_risks")) for item in observations)
        if risks and artifact.get("status") == "approved":
            reject("tool_risk_ignored")
        elif artifact.get("status") in {"revise", "rejected"}:
            reasons.append("candidate_rejected")
            status = "rejected"
    if stage in {"reviewer", "safety"}:
        if artifact.get("reviewer_hash") != fingerprint(state.get("treatment_plan", {})):
            if stage == "reviewer":
                reject("review_fingerprint_mismatch")
            else:
                reasons.append("review_fingerprint_mismatch")
                status = "rejected"
        if artifact.get("safety_errors") or not artifact.get("reviewer_approved", True):
            reasons.append("safety_rejected")
            status = "rejected"
    if not blocking and needs_patient_answer(artifact):
        if not (artifact.get("question", "").strip() or any(value.strip() for value in artifact.get("questions", []))):
            reject("missing_question")
        else:
            status = "needs_input"
            reasons.append("patient_input_required")
    return {"version": 1, "stage": stage, "status": status, "blocking": blocking,
            "reasons": list(dict.fromkeys(reasons)) or ["contract_satisfied"],
            "evidence_count": len(visible), "fact_reference_count": sum(len(artifact.get(key, [])) for key in
                ("supporting_fact_ids", "opposing_fact_ids")),
            "scope_sha256": scope_signature(state), "artifact_sha256": digest(artifact),
            "candidate_sha256": fingerprint(state.get("treatment_plan", {})) if stage in {"herb", "reviewer", "safety"} else None}


def accept_stage(stage, state, artifact, *, context=None, observations=(), sources=(), visible_observations=None, visible_docs=None):
    receipt = evaluate_stage(stage, state, artifact, observations=observations, sources=sources,
                             visible_observations=visible_observations, visible_docs=visible_docs)
    if receipt["blocking"]:
        from .conversation_store import diagnostic
        diagnostic(state.get("run_id"), stage, "rejected_artifact", {"artifact": artifact, "receipt": receipt})
    if context is not None:
        context.check()
        context.acceptances.append(receipt)
        if context.emit:
            context.emit("stage.acceptance", receipt)
    if receipt["blocking"]:
        raise StageRejected(receipt)
    return receipt


def verify_commit(state: dict, context, *, emit=True):
    """Require fresh receipts for any clinical result entering the commit transaction."""
    if state.get("architecture_version"):
        from .verification.permits import verify
        verify(state, context)
        return
    from .prescription import fingerprint
    latest = {receipt["stage"]: receipt for receipt in context.acceptances}
    required = {"bianzheng", "formula", "safety"} if state.get("intent_type") == "diagnose" else set()
    if required and state.get("workflow_mode") == "multi":
        required |= {"herb", "reviewer"}
    code = "missing_stage" if required - latest.keys() else None
    for stage, receipt in latest.items():
        if receipt.get("blocking"):
            code = receipt["reasons"][0]
        if receipt.get("scope_sha256") != scope_signature(state):
            code = "scope_changed"
        if receipt.get("candidate_sha256") and receipt["candidate_sha256"] != fingerprint(state.get("treatment_plan", {})):
            code = "candidate_changed"
    if code:
        receipt = {"version": 1, "stage": "finish", "status": "rejected", "blocking": True,
                   "reasons": [code], "scope_sha256": scope_signature(state), "artifact_sha256": digest({}),
                   "candidate_sha256": None, "evidence_count": 0, "fact_reference_count": 0}
        context.acceptances.append(receipt)
        if emit and context.emit:
            context.emit("stage.acceptance", receipt)
        raise StageRejected(receipt)
