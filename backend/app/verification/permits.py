"""Release permits are consumed in the answer transaction, never by models."""
from __future__ import annotations

import json

from ..db import connection, now
from .. import model, safety_store
from ..prescription import fingerprint, patient_fingerprint
from ..stage_acceptance import StageRejected
from ..consultation.contracts import (ARCHITECTURE, POLICY, ORDER, ReleasePermit, ReviewPackage, ReviewAttempt,
    ExpertArtifact, AnswerDraft, FrozenPresentation, canonical, digest, draft_hash, package_hash)
from ..consultation.evidence import scope_snapshot, verify_structured_sources
from .package import artifact_manifest, evidence_manifest


def reject(reason):
    raise StageRejected({"version": 1, "stage": "finish", "status": "rejected", "blocking": True,
                         "reasons": [reason]})


def verify(state, context, db=None):
    if db is None:
        with connection() as current:
            return verify(state, context, current)
    data = state.get("workflow_state", {})
    if not data.get("permit") or not data.get("draft"):
        reject("missing_stage")
    permit = ReleasePermit.model_validate(data["permit"])
    draft = AnswerDraft.model_validate(data["draft"])
    row = db.execute("SELECT * FROM release_permits WHERE permit_id=? AND run_id=?", (permit.permit_id, state["run_id"])).fetchone()
    run = db.execute("SELECT * FROM chat_runs WHERE id=? AND user_id=? AND thread_id=?", (state["run_id"], state["user_id"], state["thread_id"])).fetchone()
    if not row or row["status"] != "issued" or not run or run["status"] != "running":
        reject("candidate_changed")
    context.check()
    stored = ReleasePermit.model_validate_json(row["payload_json"])
    if stored != permit or permit.policy_version != POLICY or run["architecture_version"] != ARCHITECTURE or run["policy_version"] != POLICY:
        reject("candidate_changed")
    if scope_snapshot(state).scope_sha256 != permit.scope_sha256 or data["scope"]["scope_sha256"] != permit.scope_sha256:
        reject("scope_changed")
    safe = state.get("safety_state", {})
    current_state = db.execute("SELECT version FROM thread_safety_state WHERE thread_id=? AND user_id=?", (state["thread_id"], state["user_id"])).fetchone()
    if (current_state[0] if current_state else 0) != state.get("safety_state_version", 0):
        reject("scope_changed")
    personal = state.get("identity_mode") == "clinical" and safe.get("subject") == "self" and safe.get("subject_confirmed") and not state.get("identity_urgent")
    if personal and state.get("manual_profile_hash") != patient_fingerprint(safety_store.effective_profile(db, state["user_id"])):
        reject("scope_changed")
    if draft_hash(draft) != draft.content_sha256 or draft.content_sha256 != permit.draft_sha256:
        reject("candidate_changed")
    if state.get("response") != draft.body_markdown or FrozenPresentation.model_validate(state.get("frozen_presentation", {})) != draft.presentation_payload:
        reject("candidate_changed")
    if state.get("consultation_notes", []) != [n.model_dump() for n in draft.presentation_payload.notes]:
        reject("candidate_changed")
    if draft.answer_candidate_id != permit.answer_candidate_id or getattr(context, "answer_candidate_id", None) != permit.answer_candidate_id:
        reject("candidate_changed")
    answer = db.execute("SELECT kind FROM candidates WHERE id=? AND run_id=?", (permit.answer_candidate_id, state["run_id"])).fetchone()
    if not answer or answer[0] != "answer":
        reject("candidate_changed")
    pkg_row = db.execute("SELECT package_json FROM review_packages WHERE run_id=? AND package_sha256=?", (state["run_id"], permit.package_sha256)).fetchone()
    attempt_row = db.execute("SELECT report_json FROM review_attempts WHERE review_attempt_id=? AND run_id=?", (permit.review_attempt_id, state["run_id"])).fetchone()
    if not pkg_row or not attempt_row:
        reject("missing_stage")
    package = ReviewPackage.model_validate_json(pkg_row[0])
    attempt = ReviewAttempt.model_validate_json(attempt_row[0])
    if package_hash(package) != permit.package_sha256 or package.draft != draft or attempt.package_sha256 != permit.package_sha256 or attempt.execution_status != "completed":
        reject("candidate_changed")
    if draft.content_origin == "model":
        if attempt.review_mode != "agent" or attempt.model_output is None or attempt.model_output.verdict != "pass":
            reject("safety_rejected")
        if {c.criterion for c in attempt.model_output.criteria} != set(package.required_criteria):
            reject("missing_stage")
        active = [a for a in data["artifacts"] if a["lifecycle"] == "active"]
        if [a["expert"] for a in active] != ORDER[:3]:
            reject("missing_stage")
        completed = [r for r in data["cursor"]["completed_stage_refs"] if r["lifecycle"] == "active"]
        if [r["stage"] for r in completed] != ORDER or completed[-1]["review_attempt_id"] != attempt.review_attempt_id:
            reject("missing_stage")
        for index, raw in enumerate(active):
            artifact = ExpertArtifact.model_validate(raw)
            actual = db.execute("SELECT payload_json,receipt_json,lifecycle FROM consultation_artifacts WHERE artifact_id=? AND run_id=?", (artifact.artifact_id, state["run_id"])).fetchone()
            if not actual or actual["lifecycle"] != "active" or ExpertArtifact.model_validate_json(actual["payload_json"]) != artifact:
                reject("candidate_changed")
            receipt = json.loads(actual["receipt_json"])
            if receipt.get("blocking") or receipt.get("receipt_id") != artifact.acceptance_receipt_id:
                reject("missing_stage")
            if [r.artifact_id for r in artifact.input_artifact_refs] != [a["artifact_id"] for a in active[:index]]:
                reject("missing_stage")
            task = db.execute("SELECT status FROM consultation_tasks WHERE task_id=? AND run_id=?", (artifact.task_id, state["run_id"])).fetchone()
            if not task or task[0] != "completed" or artifact.artifact_status == "need_user_input":
                reject("missing_stage")
        if db.execute("SELECT 1 FROM review_findings WHERE run_id=? AND blocks_release=1 AND status!='resolved' LIMIT 1", (state["run_id"],)).fetchone():
            reject("safety_rejected")
    elif attempt.review_mode != "deterministic_template" or draft.template_id not in {"clarification_v1", "preflight_v1", "requirements_v1", "restricted_v1", "unavailable_v1", "limited_v1"}:
        reject("safety_rejected")
    if artifact_manifest(data) != permit.artifact_manifest_sha256 or evidence_manifest(data) != permit.evidence_manifest_sha256:
        reject("candidate_changed")
    for evidence in data["evidence"]:
        actual = db.execute("SELECT payload_json FROM run_evidence WHERE run_id=? AND evidence_id=?", (state["run_id"], evidence["evidence_id"])).fetchone()
        if not actual or json.loads(actual[0]) != evidence:
            reject("candidate_changed")
    try:
        verify_structured_sources(db, data["evidence"])
    except ValueError:
        reject("scope_changed")
    if permit.candidate_id:
        candidate = db.execute("SELECT plan,status FROM candidates WHERE id=? AND run_id=? AND kind='plan'", (permit.candidate_id, state["run_id"])).fetchone()
        if not candidate or candidate["status"] != "approved" or fingerprint(json.loads(candidate["plan"])) != permit.candidate_sha256:
            reject("candidate_changed")
        if fingerprint(state.get("treatment_plan", {})) != permit.candidate_sha256:
            reject("candidate_changed")
    elif draft.candidate_id is not None:
        reject("candidate_changed")
    return permit


def consume(db, state, context):
    permit = verify(state, context, db)
    consumed = permit.model_copy(update={"status": "consumed", "consumed_at": now()})
    changed = db.execute("UPDATE release_permits SET status='consumed',consumed_at=?,payload_json=? WHERE permit_id=? AND run_id=? AND status='issued'",
                         (consumed.consumed_at, canonical(consumed), permit.permit_id, state["run_id"])).rowcount
    if changed != 1:
        reject("candidate_changed")
    if permit.candidate_id:
        db.execute("UPDATE candidates SET status='final',updated_at=? WHERE id=? AND run_id=? AND kind='plan'",
                   (now(), permit.candidate_id, state["run_id"]))
    state["workflow_state"]["envelope"]["workflow_phase"] = "terminal"
    return permit
