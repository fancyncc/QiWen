"""Private owner-bound records. Public replay must project metadata explicitly."""
from __future__ import annotations

import json
from uuid import uuid4

from ..db import connection, now
from .contracts import (ARCHITECTURE, POLICY, canonical, Contract, ExpertTask, ExpertArtifact,
    EvidenceRecord, ToolObservation, ReviewPackage, ReviewAttempt, ReviewFinding, ReleasePermit)


def init_schema(db):
    for table, column, declaration in (
        ("chat_runs", "architecture_version", "TEXT"), ("chat_runs", "policy_version", "TEXT"),
        ("candidates", "kind", "TEXT NOT NULL DEFAULT 'legacy'"),
        ("candidates", "metadata_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("messages", "acceptance_id", "TEXT"), ("messages", "release_permit_id", "TEXT"),
    ):
        if column not in {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS consultation_tasks (
      task_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,
      decision_id TEXT NOT NULL, expert TEXT NOT NULL, status TEXT NOT NULL, dedup_key TEXT NOT NULL,
      scope_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      UNIQUE(run_id,dedup_key));
    CREATE INDEX IF NOT EXISTS consultation_tasks_run ON consultation_tasks(run_id,status);
    CREATE TABLE IF NOT EXISTS consultation_artifacts (
      artifact_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,
      task_id TEXT NOT NULL REFERENCES consultation_tasks(task_id) ON DELETE CASCADE, expert TEXT NOT NULL,
      revision INTEGER NOT NULL, lifecycle TEXT NOT NULL, scope_sha256 TEXT NOT NULL,
      payload_sha256 TEXT NOT NULL, receipt_json TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL,
      UNIQUE(task_id,revision));
    CREATE INDEX IF NOT EXISTS consultation_artifacts_run ON consultation_artifacts(run_id,expert,lifecycle);
    CREATE TABLE IF NOT EXISTS workflow_decisions (
      record_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,
      kind TEXT NOT NULL, record_index INTEGER NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL,
      UNIQUE(run_id,kind,record_index));
    CREATE TABLE IF NOT EXISTS run_evidence (
      run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE, evidence_id TEXT NOT NULL,
      source_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL, PRIMARY KEY(run_id,evidence_id));
    CREATE TABLE IF NOT EXISTS tool_observations (
      observation_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,
      task_id TEXT, review_attempt_id TEXT, outcome TEXT NOT NULL, observation_json TEXT NOT NULL,
      private_result_json TEXT, created_at TEXT NOT NULL,
      CHECK((task_id IS NULL) != (review_attempt_id IS NULL)));
    CREATE INDEX IF NOT EXISTS tool_observations_run ON tool_observations(run_id);
    CREATE TABLE IF NOT EXISTS review_packages (
      package_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,
      package_sha256 TEXT NOT NULL, draft_sha256 TEXT NOT NULL, package_json TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS review_attempts (
      review_attempt_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,
      package_id TEXT NOT NULL REFERENCES review_packages(package_id) ON DELETE CASCADE,
      attempt_index INTEGER NOT NULL, package_sha256 TEXT NOT NULL, draft_sha256 TEXT NOT NULL,
      execution_status TEXT NOT NULL, report_json TEXT, started_at TEXT NOT NULL, finished_at TEXT,
      UNIQUE(run_id,attempt_index));
    CREATE INDEX IF NOT EXISTS review_attempts_run ON review_attempts(run_id,draft_sha256);
    CREATE TABLE IF NOT EXISTS review_findings (
      finding_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,
      first_seen_attempt_id TEXT, status TEXT NOT NULL, code TEXT NOT NULL, blocks_release INTEGER NOT NULL,
      target_id TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS review_findings_run ON review_findings(run_id,status,blocks_release);
    CREATE TABLE IF NOT EXISTS release_permits (
      permit_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,
      acceptance_id TEXT NOT NULL UNIQUE, answer_candidate_id TEXT NOT NULL,
      draft_sha256 TEXT NOT NULL, status TEXT NOT NULL, payload_json TEXT NOT NULL,
      issued_at TEXT NOT NULL, consumed_at TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS release_permits_one_final ON release_permits(run_id) WHERE status='consumed';
    """)


def owned(db, run_id, user_id=None):
    row = db.execute("SELECT * FROM chat_runs WHERE id=?", (run_id,)).fetchone()
    if row is None or user_id is not None and row["user_id"] != user_id:
        raise ValueError("Run record is not accessible")
    return row


def append_decision(run_id, kind, value: Contract | dict, record_id=None):
    if kind not in {"workflow_dispatch", "stage_dispatch", "stage_transition", "acceptance", "repair"}:
        raise ValueError("Unknown decision kind")
    data = value.model_dump() if isinstance(value, Contract) else value
    with connection() as db:
        owned(db, run_id)
        index = db.execute("SELECT COALESCE(MAX(record_index),0)+1 FROM workflow_decisions WHERE run_id=? AND kind=?", (run_id, kind)).fetchone()[0]
        db.execute("INSERT INTO workflow_decisions VALUES(?,?,?,?,?,?)",
                   (record_id or str(uuid4()), run_id, kind, index, canonical(data), now()))


def save_task(task: ExpertTask, dedup_key):
    with connection() as db:
        owned(db, task.run_id)
        db.execute("INSERT INTO consultation_tasks VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (task.task_id, task.run_id, task.decision_id, task.expert, task.status,
                    dedup_key, task.scope_sha256, canonical(task), task.created_at, now()))


def update_task(task: ExpertTask):
    with connection() as db:
        changed = db.execute("UPDATE consultation_tasks SET status=?,payload_json=?,updated_at=? WHERE task_id=? AND run_id=?",
                             (task.status, canonical(task), now(), task.task_id, task.run_id)).rowcount
        if changed != 1:
            raise ValueError("Task execution is not registered")


def save_artifact(artifact: ExpertArtifact, receipt):
    with connection() as db:
        parent = db.execute("SELECT run_id FROM consultation_tasks WHERE task_id=?", (artifact.task_id,)).fetchone()
        if not parent or parent["run_id"] != artifact.run_id:
            raise ValueError("Artifact belongs to a different run")
        db.execute("INSERT INTO consultation_artifacts VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (artifact.artifact_id, artifact.run_id, artifact.task_id, artifact.expert, artifact.revision,
                    artifact.lifecycle, artifact.scope_sha256, artifact.payload_sha256, canonical(receipt), canonical(artifact), artifact.created_at))


def invalidate(run_id, artifact_ids, candidate_ids):
    with connection() as db:
        for artifact_id in artifact_ids:
            row = db.execute("SELECT payload_json FROM consultation_artifacts WHERE artifact_id=? AND run_id=?", (artifact_id, run_id)).fetchone()
            if not row:
                raise ValueError("Unknown artifact invalidation")
            data = json.loads(row[0])
            data["lifecycle"] = "superseded"
            db.execute("UPDATE consultation_artifacts SET lifecycle='superseded',payload_json=? WHERE artifact_id=? AND run_id=?",
                       (canonical(ExpertArtifact.model_validate(data)), artifact_id, run_id))
        for candidate_id in candidate_ids:
            db.execute("UPDATE candidates SET status='superseded',updated_at=? WHERE id=? AND run_id=? AND kind='plan'", (now(), candidate_id, run_id))
        invalidate_permits(db, run_id)


def save_evidence(run_id, evidence: EvidenceRecord):
    with connection() as db:
        old = db.execute("SELECT payload_json FROM run_evidence WHERE run_id=? AND evidence_id=?", (run_id, evidence.evidence_id)).fetchone()
        if old:
            previous = EvidenceRecord.model_validate_json(old[0])
            if previous.source_sha256 != evidence.source_sha256 or previous.excerpt_sha256 != evidence.excerpt_sha256:
                raise ValueError("Evidence changed during the run")
            return previous
        db.execute("INSERT INTO run_evidence VALUES(?,?,?,?)", (run_id, evidence.evidence_id, evidence.source_sha256, canonical(evidence)))
    return evidence


def save_observation(observation: ToolObservation, private_result):
    with connection() as db:
        if observation.task_id:
            row = db.execute("SELECT run_id FROM consultation_tasks WHERE task_id=?", (observation.task_id,)).fetchone()
        else:
            row = db.execute("SELECT run_id FROM review_attempts WHERE review_attempt_id=?", (observation.review_attempt_id,)).fetchone()
        if not row or row[0] != observation.run_id:
            raise ValueError("Observation belongs to a different execution")
        db.execute("INSERT INTO tool_observations VALUES(?,?,?,?,?,?,?,?)",
                   (observation.observation_id, observation.run_id, observation.task_id, observation.review_attempt_id,
                    observation.outcome, canonical(observation), canonical(private_result) if private_result is not None else None, now()))


def save_package(package: ReviewPackage):
    with connection() as db:
        owned(db, package.run_id)
        db.execute("INSERT INTO review_packages VALUES(?,?,?,?,?,?)",
                   (package.package_id, package.run_id, package.package_sha256, package.draft.content_sha256, canonical(package), package.created_at))


def save_attempt(attempt: ReviewAttempt):
    with connection() as db:
        parent = db.execute("SELECT run_id FROM review_packages WHERE package_id=?", (attempt.package_id,)).fetchone()
        if not parent or parent[0] != attempt.run_id:
            raise ValueError("Review package belongs to a different run")
        db.execute("INSERT INTO review_attempts VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(review_attempt_id) DO UPDATE SET "
                   "execution_status=excluded.execution_status,report_json=excluded.report_json,finished_at=excluded.finished_at",
                   (attempt.review_attempt_id, attempt.run_id, attempt.package_id, attempt.attempt_index,
                    attempt.package_sha256, attempt.draft_sha256, attempt.execution_status, canonical(attempt), attempt.started_at, attempt.finished_at))


def save_finding(finding: ReviewFinding):
    with connection() as db:
        owned(db, finding.run_id)
        db.execute("INSERT INTO review_findings VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(finding_id) DO UPDATE SET "
                   "status=excluded.status,blocks_release=excluded.blocks_release,payload_json=excluded.payload_json,updated_at=excluded.updated_at",
                   (finding.finding_id, finding.run_id, finding.first_seen_attempt_id, finding.status, finding.code,
                    int(finding.blocks_release), finding.target_id, canonical(finding), now(), now()))


def save_permit(permit: ReleasePermit):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if owned(db, permit.run_id)["status"] != "running":
            raise ValueError("Cannot issue a permit for a terminal run")
        invalidate_permits(db, permit.run_id)
        db.execute("INSERT INTO release_permits VALUES(?,?,?,?,?,?,?,?,?)",
                   (permit.permit_id, permit.run_id, permit.acceptance_id, permit.answer_candidate_id,
                    permit.draft_sha256, permit.status, canonical(permit), permit.issued_at, permit.consumed_at))


def invalidate_permits(db, run_id):
    for row in db.execute("SELECT permit_id,payload_json FROM release_permits WHERE run_id=? AND status='issued'", (run_id,)).fetchall():
        data = json.loads(row["payload_json"])
        data["status"] = "invalidated"
        db.execute("UPDATE release_permits SET status='invalidated',payload_json=? WHERE permit_id=?", (canonical(data), row["permit_id"]))


def mark_architecture(run_id):
    with connection() as db:
        changed = db.execute("UPDATE chat_runs SET architecture_version=?,policy_version=? WHERE id=? AND status='running'",
                             (ARCHITECTURE, POLICY, run_id)).rowcount
        if changed != 1:
            raise ValueError("Run is no longer active")


def update_repair(ticket):
    with connection() as db:
        changed = db.execute("UPDATE workflow_decisions SET payload_json=? WHERE record_id=? AND run_id=? AND kind='repair'",
                             (canonical(ticket), ticket.repair_ticket_id, ticket.run_id)).rowcount
        if changed != 1:
            raise ValueError("Repair ticket is not registered")
