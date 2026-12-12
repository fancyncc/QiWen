"""Thread-only immutable facts, message sequencing and durable input receipts."""
from __future__ import annotations

import copy
import hashlib
import json
from uuid import uuid4

from .db import connection, now


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def init_schema(db):
    if "thread_id" not in {r[1] for r in db.execute("PRAGMA table_info(uploads)")}:
        db.execute("ALTER TABLE uploads ADD COLUMN thread_id TEXT REFERENCES threads(id) ON DELETE CASCADE")
    columns = {r[1] for r in db.execute("PRAGMA table_info(chat_runs)")}
    for column in ("execution_epoch", "recovery_count"):
        if column not in columns:
            db.execute(f"ALTER TABLE chat_runs ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
    if "message_seq" not in {r[1] for r in db.execute("PRAGMA table_info(messages)")}:
        db.execute("ALTER TABLE messages ADD COLUMN message_seq INTEGER")
    # Freeze a deterministic legacy ordering; never claim to reconstruct a
    # historical order that was not originally recorded.
    for thread in db.execute("SELECT DISTINCT thread_id FROM messages WHERE message_seq IS NULL").fetchall():
        seq = db.execute("SELECT COALESCE(MAX(message_seq),0) FROM messages WHERE thread_id=?", (thread[0],)).fetchone()[0]
        for row in db.execute("SELECT id FROM messages WHERE thread_id=? AND message_seq IS NULL ORDER BY created_at,id", (thread[0],)).fetchall():
            seq += 1
            db.execute("UPDATE messages SET message_seq=? WHERE id=?", (seq, row[0]))
    db.executescript("""
      CREATE UNIQUE INDEX IF NOT EXISTS message_sequence ON messages(thread_id,message_seq);
      CREATE TRIGGER IF NOT EXISTS message_sequence_insert AFTER INSERT ON messages
      WHEN NEW.message_seq IS NULL BEGIN
        UPDATE messages SET message_seq=(SELECT COALESCE(MAX(message_seq),0)+1 FROM messages WHERE thread_id=NEW.thread_id)
        WHERE id=NEW.id;
      END;
      CREATE TABLE IF NOT EXISTS conversation_fact_versions(
        fact_version_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
        fact_id TEXT NOT NULL, version_no INTEGER NOT NULL, legacy_id TEXT NOT NULL, content_hash TEXT NOT NULL,
        payload_json TEXT NOT NULL, source_message_id TEXT NOT NULL, created_at TEXT NOT NULL,
        UNIQUE(thread_id,legacy_id,content_hash), UNIQUE(thread_id,fact_id,version_no));
      CREATE TABLE IF NOT EXISTS conversation_fact_heads(
        thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE, fact_id TEXT NOT NULL,
        fact_version_id TEXT NOT NULL REFERENCES conversation_fact_versions(fact_version_id) ON DELETE CASCADE,
        PRIMARY KEY(thread_id,fact_id));
      CREATE TABLE IF NOT EXISTS conversation_input_commits(
        run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE, input_hash TEXT NOT NULL,
        state_version INTEGER NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(run_id,input_hash));
      CREATE TABLE IF NOT EXISTS conversation_diagnostics(
        diagnostic_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,
        stage TEXT NOT NULL, kind TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS conversation_inquiry_rounds(
        run_id TEXT PRIMARY KEY REFERENCES chat_runs(id) ON DELETE CASCADE,
        thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
        questions_json TEXT NOT NULL, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS conversation_evidence_rounds(
        run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,
        requirement_id TEXT NOT NULL, round_no INTEGER NOT NULL, plan_json TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(run_id,requirement_id,round_no));
      CREATE TABLE IF NOT EXISTS diagnostic_access_audit(
        access_id TEXT PRIMARY KEY, actor_id TEXT NOT NULL,
        run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,
        result TEXT NOT NULL, recorded_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS conversation_stop_intents(
        run_id TEXT NOT NULL, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        reason TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(run_id,user_id));
    """)


def owned_thread(db, user_id, thread_id):
    if not db.execute("SELECT 1 FROM threads WHERE id=? AND user_id=?", (thread_id, user_id)).fetchone():
        raise PermissionError("Conversation is not available")


def snapshot(db, thread_id):
    facts = [tuple(row) for row in db.execute(
        "SELECT fact_id,fact_version_id FROM conversation_fact_heads WHERE thread_id=? ORDER BY fact_id", (thread_id,))]
    profile = db.execute("SELECT p.safety_revision FROM profiles p JOIN threads t ON t.user_id=p.user_id WHERE t.id=?", (thread_id,)).fetchone()
    return digest({"facts": facts, "profile_revision": profile[0] if profile else None})


def append_facts(db, state):
    thread_id = state["thread_id"]
    changed = []
    result = copy.deepcopy(state)
    safe = result["safety_state"]
    for row in [*result.get("symptom_facts", []), *safe.get("facts", [])]:
        source = row.get("source", {})
        source_id = source.get("message_id") or source.get("id")
        if (source.get("kind") != "message" or not source_id or not row.get("id")
                or not db.execute("SELECT 1 FROM messages WHERE id=? AND thread_id=? AND role='user'", (source_id, thread_id)).fetchone()):
            continue
        material = {k: v for k, v in row.items() if k not in {
            "superseded_by", "superseded", "archived_episode", "fact_version_id", "fact_id", "version_no", "allowed_usages"}}
        identity = [thread_id, row.get("subject"), row.get("episode_id", result.get("episode_id", "")),
                    row.get("category", "symptom"), row.get("entity", row.get("symptom"))]
        fact_id, content_hash = digest(identity), digest(material)
        saved = db.execute("SELECT fact_version_id,fact_id,version_no FROM conversation_fact_versions WHERE thread_id=? AND legacy_id=? AND content_hash=?",
                           (thread_id, row["id"], content_hash)).fetchone()
        if not saved:
            number = db.execute("SELECT COALESCE(MAX(version_no),0)+1 FROM conversation_fact_versions WHERE thread_id=? AND fact_id=?", (thread_id, fact_id)).fetchone()[0]
            version_id = str(uuid4())
            db.execute("INSERT INTO conversation_fact_versions VALUES(?,?,?,?,?,?,?,?,?)",
                       (version_id, thread_id, fact_id, number, row["id"], content_hash, canonical(material), source_id, now()))
            saved = {"fact_version_id": version_id, "fact_id": fact_id, "version_no": number}
            old = db.execute("SELECT fact_version_id FROM conversation_fact_heads WHERE thread_id=? AND fact_id=?", (thread_id, fact_id)).fetchone()
            if not row.get("superseded_by") and not row.get("superseded") and not row.get("archived_episode"):
                if old:
                    changed.append(old[0])
                db.execute("INSERT INTO conversation_fact_heads VALUES(?,?,?) ON CONFLICT(thread_id,fact_id) DO UPDATE SET fact_version_id=excluded.fact_version_id",
                           (thread_id, fact_id, version_id))
        row.update({key: saved[key] for key in ("fact_version_id", "fact_id", "version_no")})
    safe["symptom_facts"] = result.get("symptom_facts", [])
    if changed:
        from .conversation_summary import invalidate_dependencies
        invalidate_dependencies(db, thread_id, changed)
    return result


def commit_input(state):
    """Commit already parsed user observations before downstream model calls."""
    if state.get("identity_mode") != "clinical" or not state.get("run_id"):
        return {}
    from .safety_store import commit_state
    safe = copy.deepcopy(state["safety_state"])
    subject = safe.get("subject", "unknown")
    safe["symptom_facts"] = state.get("symptom_facts", [])
    safe.setdefault("clinical", {})[subject] = {key: state.get(key) for key in (
        "pending_context", "pending_question", "symptom_pending", "inquiry_answers", "pending_inquiry",
        "inquiry_observations", "clinical_input_message_ids")}
    material = copy.deepcopy(safe)
    material.pop("version", None)
    key = digest(material)
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        from .model import invocation
        context = invocation.get()
        if context:
            context.check()
        owned_thread(db, state["user_id"], state["thread_id"])
        run = db.execute("SELECT status FROM chat_runs WHERE id=? AND thread_id=? AND user_id=?", (state["run_id"], state["thread_id"], state["user_id"])).fetchone()
        if not run or run[0] != "running":
            raise RuntimeError("Input execution is no longer active")
        prior = db.execute("SELECT state_version FROM conversation_input_commits WHERE run_id=? AND input_hash=?", (state["run_id"], key)).fetchone()
        if prior:
            saved = db.execute("SELECT state,version FROM thread_safety_state WHERE thread_id=? AND user_id=?", (state["thread_id"], state["user_id"])).fetchone()
            if not saved or saved["version"] != prior["state_version"]:
                raise RuntimeError("Committed input changed before recovery")
            restored = json.loads(saved["state"])
            restored["version"] = saved["version"]
            return {"safety_state": restored, "symptom_facts": restored.get("symptom_facts", []), "safety_state_version": saved["version"]}
        enriched = append_facts(db, {**state, "safety_state": safe})
        from .query_execution import commit_input_tasks
        commit_input_tasks(db, enriched)
        safe = enriched["safety_state"]
        commit_state(db, state["user_id"], state["thread_id"], safe, state.get("safety_state_version", 0))
        version = state.get("safety_state_version", 0) + 1
        safe["version"] = version
        db.execute("INSERT INTO conversation_input_commits VALUES(?,?,?,?)", (state["run_id"], key, version, now()))
        return {"symptom_facts": enriched.get("symptom_facts", []), "safety_state": safe, "safety_state_version": version}


def diagnostic(run_id, stage, kind, payload):
    if not run_id:
        return
    from .redaction import redact
    with connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_runs'").fetchone():
            return  # Pure contract callers before application initialization.
        if db.execute("SELECT 1 FROM chat_runs WHERE id=?", (run_id,)).fetchone():
            db.execute("INSERT INTO conversation_diagnostics VALUES(?,?,?,?,?,?)",
                       (str(uuid4()), run_id, stage, kind, canonical(redact(payload)), now()))


def history(user_id, thread_id, fact_id=None):
    with connection() as db:
        owned_thread(db, user_id, thread_id)
        rows = db.execute("SELECT * FROM conversation_fact_versions WHERE thread_id=? AND (? IS NULL OR fact_id=?) ORDER BY created_at,rowid",
                          (thread_id, fact_id, fact_id)).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload_json"])} for row in rows]
