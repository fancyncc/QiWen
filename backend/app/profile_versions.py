"""Immutable account portrait snapshots, independent from conversation history."""
import json
from .db import now


def init_schema(db):
    columns = {r[1] for r in db.execute("PRAGMA table_info(profiles)")}
    if "family_history" not in columns:
        db.execute("ALTER TABLE profiles ADD COLUMN family_history TEXT NOT NULL DEFAULT ''")
    if "constitution_analysis_json" not in columns:
        db.execute("ALTER TABLE profiles ADD COLUMN constitution_analysis_json TEXT NOT NULL DEFAULT '[]'")
    db.executescript("""
      CREATE TABLE IF NOT EXISTS profile_versions(
        profile_version_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        version_no INTEGER NOT NULL, base_version_id TEXT,
        safety_revision INTEGER NOT NULL, reported_json TEXT NOT NULL,
        constitution_analysis_json TEXT NOT NULL, confirmed_facts_json TEXT NOT NULL,
        change_origin TEXT NOT NULL, source_run_id TEXT,
        proposal_hash TEXT, created_at TEXT NOT NULL,
        UNIQUE(user_id,version_no), UNIQUE(user_id,safety_revision));
    """)
    values = """lower(hex(randomblob(16))),NEW.user_id,
      (SELECT COALESCE(MAX(version_no),0)+1 FROM profile_versions WHERE user_id=NEW.user_id),
      (SELECT profile_version_id FROM profile_versions WHERE user_id=NEW.user_id ORDER BY version_no DESC LIMIT 1),
      NEW.safety_revision,
      json_object('constitution',NEW.constitution,'allergies',NEW.allergies,'history',NEW.history,'family_history',NEW.family_history),
      NEW.constitution_analysis_json,
      COALESCE((SELECT json_group_array(json_object('id',id,'category',category,'entity',entity,
        'assertion',json_extract(fact,'$.assertion'),'temporal_scope',json_extract(fact,'$.temporal_scope')))
        FROM patient_safety_facts WHERE user_id=NEW.user_id AND status='active'),'[]'),
      'reported_update',NULL,NULL,NEW.updated_at"""
    # One revision is created after the authoritative safety_revision changes,
    # so manual field writes and their counter update form one snapshot.
    for name, event, condition in (("profile_version_insert", "INSERT", ""),
                                    ("profile_version_update", "UPDATE", "WHEN NEW.safety_revision<>OLD.safety_revision")):
        db.execute(f"CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON profiles {condition} BEGIN INSERT INTO profile_versions VALUES({values}); END")
    for row in db.execute("SELECT * FROM profiles WHERE user_id NOT IN (SELECT user_id FROM profile_versions)").fetchall():
        import uuid
        db.execute("INSERT INTO profile_versions VALUES(?,?,1,NULL,?,?,?,'[]','migration_baseline',NULL,NULL,?)",
                   (uuid.uuid4().hex, row["user_id"], row["safety_revision"], json.dumps({k: row[k] for k in ("constitution", "allergies", "history", "family_history")}, ensure_ascii=False),
                    row["constitution_analysis_json"], row["updated_at"]))


def current(db, user_id):
    row = db.execute("SELECT * FROM profile_versions WHERE user_id=? ORDER BY version_no DESC LIMIT 1", (user_id,)).fetchone()
    return dict(row) if row else None


def public(row):
    return {"profile_version_id": row["profile_version_id"], "version_no": row["version_no"], "base_version_id": row["base_version_id"],
            "reported_profile": json.loads(row["reported_json"]), "constitution_analysis": json.loads(row["constitution_analysis_json"]),
            "confirmed_facts": json.loads(row["confirmed_facts_json"]), "change_origin": row["change_origin"], "created_at": row["created_at"]}


def propose(state, data):
    if state.get("identity_mode") != "clinical" or state.get("safety_state", {}).get("subject") != "self":
        return None
    assessment = next((a for a in reversed(data["artifacts"]) if a["expert"] == "bianzheng" and a["lifecycle"] == "active"), None)
    items = assessment["payload"].get("constitution_assessments", []) if assessment else []
    items = [item for item in items if item["assessment_status"] != "insufficient"]
    base = state.get("profile", {}).get("_profile_version_id")
    if not items or not base:
        return None
    facts = {f["fact_id"]: f for f in data["facts"]}
    ids = {key for item in items for key in item["basis_fact_ids"]}
    if not ids or any(key not in facts or not facts[key].get("fact_version_id") for key in ids):
        raise ValueError("Portrait proposal has no versioned sources")
    from .conversation_store import digest
    proposal = {"proposal_id": digest([state["run_id"], base, items]), "user_id": state["user_id"], "base_profile_version_id": base,
                "constitution_assessments": items, "source_fact_version_ids": sorted({facts[key]["fact_version_id"] for key in ids})}
    proposal["proposal_hash"] = digest(proposal)
    return proposal


def commit_reviewed(db, state):
    proposal = state.get("profile_update_proposal")
    if not proposal:
        return
    from .conversation_store import digest, canonical
    from .clinical_output import PortraitProposal
    proposal = PortraitProposal.model_validate(proposal).model_dump()
    report = (state.get("workflow_state", {}).get("review_attempt") or {}).get("model_output") or {}
    if report.get("verdict") != "pass" or report.get("profile_proposal_decision") != "approve":
        return
    if report.get("profile_proposal_hash") != proposal["proposal_hash"] or digest({k: v for k, v in proposal.items() if k != "proposal_hash"}) != proposal["proposal_hash"]:
        raise ValueError("Portrait proposal review mismatch")
    latest = current(db, state["user_id"])
    if not latest or latest["profile_version_id"] != proposal["base_profile_version_id"]:
        raise ValueError("Portrait changed after review")
    if state.get("safety_state", {}).get("subject") != "self" or proposal["user_id"] != state["user_id"]:
        raise PermissionError("Portrait proposal owner mismatch")
    for identifier in proposal["source_fact_version_ids"]:
        source = db.execute("SELECT v.payload_json FROM conversation_fact_versions v JOIN conversation_fact_heads h ON h.fact_version_id=v.fact_version_id JOIN threads t ON t.id=v.thread_id WHERE v.fact_version_id=? AND v.thread_id=? AND t.user_id=?",
                            (identifier, state.get("thread_id"), state["user_id"])).fetchone()
        if not source or json.loads(source[0]).get("subject") != "self":
            raise ValueError("Portrait source changed or left its conversation scope")
    changed = db.execute("UPDATE profiles SET constitution_analysis_json=?,safety_revision=safety_revision+1,updated_at=? WHERE user_id=? AND safety_revision=?",
               (canonical(proposal["constitution_assessments"]), now(), state["user_id"], latest["safety_revision"])).rowcount
    if not changed:
        raise ValueError("Portrait revision changed during commit")
    saved = current(db, state["user_id"])
    db.execute("UPDATE profile_versions SET change_origin='reviewed_conversation',source_run_id=?,proposal_hash=? WHERE profile_version_id=?",
               (state["run_id"], proposal["proposal_hash"], saved["profile_version_id"]))
