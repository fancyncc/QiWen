"""Recover only original user text bound to owned historical fact versions."""
from __future__ import annotations

import json
import re

from .conversation_store import owned_thread
from .db import connection


def recent_messages(state, limit):
    """Only completed turns in the active identity scope, in chronological order."""
    prior = state["identity_previous"]
    subject = state["safety_state"]["subject"]
    clinical = state["identity_mode"] == "clinical"
    if clinical and (not state.get("episode_id") or subject != prior.get("subject")
                     or not prior.get("subject_confirmed") or subject in {"unknown", "other:未明确"}):
        return []
    scope = f'{state["thread_id"]}:{subject}:{prior.get("subject_epoch", 0)}'
    with connection() as db:
        owned_thread(db, state["user_id"], state["thread_id"])
        rows = db.execute("""
            WITH recent AS (
                SELECT m.id,m.role,m.content,m.message_seq,
                  CASE WHEN m.role='user' THEN
                    (SELECT r.telemetry FROM chat_runs r WHERE r.thread_id=m.thread_id AND r.user_id=?
                     AND r.source_message_id=m.id AND r.status='completed' ORDER BY r.created_at DESC LIMIT 1)
                  ELSE m.trace END AS metadata
                FROM messages m WHERE m.thread_id=? AND m.message_seq <
                  (SELECT message_seq FROM messages WHERE thread_id=m.thread_id AND id=?)
                ORDER BY m.message_seq DESC LIMIT ?
            )
            SELECT id,role,content FROM recent WHERE json_valid(metadata) AND json_extract(metadata,'$.identity_mode')=?
              AND (?=0 OR (json_extract(metadata,'$.identity_scope')=? AND json_extract(metadata,'$.episode_id')=?))
            ORDER BY message_seq
        """, (state["user_id"], state["thread_id"], state["source_message_id"], limit,
              state["identity_mode"], int(clinical), scope, state.get("episode_id", "")))
        return [dict(row) for row in rows]


def recover_history(user_id, thread_id, subject, query):
    if not subject or subject == "unknown":
        return []
    first = bool(re.search(r"最初|最早|第一次|一开始", query))
    with connection() as db:
        owned_thread(db, user_id, thread_id)
        rows = db.execute("""
            SELECT f.fact_version_id,f.fact_id,f.version_no,f.source_message_id,f.created_at,
                   f.payload_json,m.content
            FROM conversation_fact_versions f JOIN messages m
              ON m.id=f.source_message_id AND m.thread_id=f.thread_id AND m.role='user'
            WHERE f.thread_id=? ORDER BY m.message_seq, f.rowid
        """, (thread_id,))
        eligible = []
        for row in rows:
            raw = json.loads(row["payload_json"])
            source = raw.get("source", {})
            if raw.get("subject") != subject or source.get("kind") != "message":
                continue
            if source.get("thread_id", thread_id) != thread_id or source.get("message_id", row["source_message_id"]) != row["source_message_id"]:
                continue
            quote = source.get("quote", "")
            if not quote or quote not in row["content"]:
                continue
            start = row["content"].index(quote)
            eligible.append({"id": row["fact_version_id"], "fact_version_id": row["fact_version_id"],
                "fact_id": row["fact_id"], "version_no": row["version_no"], "subject": subject,
                "category": raw.get("category", "symptom"), "symptom": raw.get("symptom", raw.get("entity", "")),
                "assertion": raw.get("assertion", "uncertain"), "time_scope": "past", "details": quote,
                "source": {"kind": "message", "message_id": row["source_message_id"], "thread_id": thread_id,
                           "quote": quote, "start": start, "end": start + len(quote), "collected_at": row["created_at"]}})
    matched = [r for r in eligible if r["symptom"] and r["symptom"] in query]
    selected = matched or eligible
    if first and selected:
        selected = [r for r in selected if r["source"]["message_id"] == selected[0]["source"]["message_id"]]
    return selected[-12:]
