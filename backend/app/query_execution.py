"""Durable entry tasks; only workflow code updates their execution status."""
import json

from .conversation_store import canonical, owned_thread
from .db import connection, now


def init_schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS conversation_query_tasks(task_id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES chat_runs(id) ON DELETE CASCADE,thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,task_type TEXT NOT NULL,task_json TEXT NOT NULL,status TEXT NOT NULL,result_refs_json TEXT NOT NULL DEFAULT '[]',updated_at TEXT NOT NULL)")


def register(state, tasks):
    with connection() as db:
        owned_thread(db, state["user_id"], state["thread_id"])
        for task in tasks:
            db.execute("INSERT OR IGNORE INTO conversation_query_tasks(task_id,run_id,thread_id,task_type,task_json,status,updated_at) VALUES(?,?,?,?,?,'pending',?)",
                       (task["task_id"], state["run_id"], state["thread_id"], task["type"], canonical(task), now()))


def commit_input_tasks(db, state):
    refs = [row[0] for row in db.execute("SELECT fact_version_id FROM conversation_fact_versions WHERE thread_id=? AND source_message_id=?", (state["thread_id"], state["source_message_id"]))]
    for row in db.execute("SELECT task_id,task_type FROM conversation_query_tasks WHERE run_id=?", (state["run_id"],)).fetchall():
        if row["task_type"] in {"ANSWER_PENDING_QUESTION", "CORRECT_FACT", "REPORT_SYMPTOM"}:
            status = "completed" if refs or row["task_type"] == "ANSWER_PENDING_QUESTION" else "unresolved"
            db.execute("UPDATE conversation_query_tasks SET status=?,result_refs_json=?,updated_at=? WHERE task_id=?", (status, canonical(refs or [state["source_message_id"]]), now(), row["task_id"]))


def finish(db, state):
    answers = state.get("agent_artifacts", {}).get("bianzheng", {}).get("knowledge_answers", [])
    by_id = {a["query_id"]: a for a in answers}
    for row in db.execute("SELECT * FROM conversation_query_tasks WHERE run_id=? AND task_type IN ('ASK_KNOWLEDGE','ASK_HISTORY')", (state["run_id"],)).fetchall():
        item = by_id.get(row["task_id"])
        if row["task_type"] == "ASK_HISTORY":
            status = "completed" if state.get("thread_history_records") else "limited"
        elif state.get("identity_mode") == "knowledge":
            artifact = state.get("agent_artifacts", {}).get("bianzheng", {})
            status = "completed" if artifact.get("information_gap") == "none" else "limited"
        else:
            status = "completed" if item and item["status"] == "supported" else "limited"
        db.execute("UPDATE conversation_query_tasks SET status=?,result_refs_json=?,updated_at=? WHERE task_id=?",
                   (status, canonical([state.get("release_permit_id")]), now(), row["task_id"]))
