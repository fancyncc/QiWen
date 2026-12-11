"""Deterministic counterevidence cannot be waived by a model verdict."""
from __future__ import annotations

from uuid import uuid4

from ..db import now
from .. import model
from ..prescription import fingerprint
from ..formula_risks import toxic_herbs
from ..consultation.contracts import FindingProposal, ReviewFinding, GateCheck
from .package import evidence_manifest

WARNINGS = {"optional_information_unknown", "reference_dose_unavailable"}
CRITICAL = {"scope_mismatch", "unauthorized_source"}


def finding(proposal: FindingProposal, state, attempt_id=None, origin="reviewer"):
    values = proposal.model_dump()
    severity = "critical" if proposal.code in CRITICAL else "warning" if proposal.code in WARNINGS else "error"
    if proposal.severity == "critical":
        severity = "critical"
    values["severity"] = severity
    return ReviewFinding(**values, finding_id=str(uuid4()), run_id=state["run_id"], first_seen_attempt_id=attempt_id,
        last_seen_attempt_id=attempt_id, origin=origin, blocks_release=severity in {"critical", "error"}, status="open",
        resolved_by_attempt_id=None, resolution=None)


def inspect(state, data, draft):
    findings = []
    candidate = data.get("candidate")
    target = candidate["candidate_id"] if candidate else draft.draft_id
    target_kind = "candidate" if candidate else "draft"
    def add(code, criterion, message, stage="formula"):
        proposal = FindingProposal(criterion=criterion, code=code, severity="error", target_kind=target_kind,
            target_id=target, target_revision=candidate["revision"] if candidate else draft.revision,
            field_path="", description=message, fact_ids=[], evidence_ids=[], responsible_stage=stage,
            repairability="repairable", required_change="解决实际核验问题后重新执行受影响阶段并审核。")
        findings.append(finding(proposal, state, origin="deterministic"))
    if draft.content_origin != "deterministic_template":
        if candidate and fingerprint(state.get("treatment_plan", {})) != candidate["plan_sha256"]:
            add("candidate_hash_mismatch", "cross_artifact_consistency", "规则规范化后的候选与本草阶段所审版本不一致。")
        for receipt in model.invocation.get().acceptances:
            if receipt.get("stage") == "formula" and "composition_not_sourced" in receipt.get("reasons", []):
                active_formula = next((a for a in data["artifacts"] if a["expert"] == "formula" and a["lifecycle"] == "active"), None)
                if active_formula and active_formula["acceptance_receipt_id"] == receipt.get("receipt_id"):
                    add("composition_mismatch", "formula_provenance", "当前方剂组成没有匹配实际检索来源。")
        herb = state.get("herb_review", {})
        errors = [e for e in state.get("safety_errors", []) if e not in state.get("manual_review_reasons", [])]
        for message in dict.fromkeys([*errors, *(herb.get("problems", []) if herb.get("status") in {"revise", "rejected"} else [])]):
            if "过敏" in message:
                add("known_allergy", "herb_safety", message)
            elif "十八反" in message or "十九畏" in message or "配伍" in message:
                add("compatibility_conflict", "herb_safety", message)
            elif "剂量" in message or "用法" in message:
                add("dose_source_mismatch", "dosage_integrity", message)
            elif "变化" in message:
                add("candidate_hash_mismatch", "cross_artifact_consistency", message)
            else:
                add("unsupported_selection", "formula_provenance", message)
        if toxic_herbs(state.get("treatment_plan", {})):
            add("known_special_risk", "herb_safety", "候选涉及有毒药材，不可通过本轮未经临床批准的参考路径展示。")
    by_code = {}
    for item in findings:
        by_code.setdefault((item.code, item.target_id), item)
    findings = list(by_code.values())
    refs = draft.artifact_refs
    checks = []
    for code in ("scope_integrity", "evidence_integrity", "formula_provenance", "herb_safety", "dosage_integrity", "cross_artifact_consistency", "answer_fidelity"):
        relevant = [f for f in findings if f.criterion == code]
        checks.append(GateCheck(check_id=str(uuid4()), code=code, status="failed" if relevant else "passed",
            reason_codes=[f.code for f in relevant], scope_sha256=draft.scope_sha256, artifact_refs=refs,
            candidate_sha256=draft.candidate_sha256, draft_sha256=draft.content_sha256,
            evidence_manifest_sha256=evidence_manifest(data), finding_ids=[f.finding_id for f in relevant], checked_at=now()))
    return checks, findings
