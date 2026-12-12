"""Recover replies skipped by older preflight exits, within an exact active scope."""
from __future__ import annotations

import json
import re

from .db import all_rows, one
from .consultation_followup import question_items


def recover_pending_answers(state):
    """Read committed raw replies; never rewrite messages, packages or old permits."""
    if (state.get("identity_mode") != "clinical" or not state.get("identity_scope")
            or not state.get("episode_id") or state.get("episode_pending")
            or not state.get("safety_state", {}).get("subject_confirmed")
            or not state.get("pending_question") or state.get("symptom_pending")):
        return {}
    current = one("SELECT created_at,message_seq FROM messages WHERE id=? AND thread_id=? AND role='user'",
                  (state.get("source_message_id"), state["thread_id"]))
    if not current:
        return {}
    def normalized(text):
        # Older rendering numbered fragments, including the closing parenthesis.
        text = re.sub(r"(?m)^\s*[一二三四五六七八九十\d]+[).、．]\s*", "", text)
        return [re.sub(r"\s+", "", item) for item in question_items(text)]
    expected = normalized(state["pending_question"])
    prefix = "为了继续整理信息，请补充："
    boundary = None
    rows = all_rows("SELECT content,trace,created_at,message_seq FROM messages WHERE thread_id=? AND role='assistant' AND message_seq<? "
                    "ORDER BY message_seq DESC LIMIT 50", (state["thread_id"], current["message_seq"]))
    for row in rows:
        trace = json.loads(row["trace"] or "{}")
        if trace.get("identity_mode") == "knowledge" or trace.get("preflight", {}).get("scope") == "requirements_only":
            continue
        if trace.get("identity_scope") != state["identity_scope"] or trace.get("episode_id") != state["episode_id"]:
            break
        if not row["content"].startswith(prefix):
            if trace.get("preflight", {}).get("decision") in {"block", "clarify"} and not any(
                    e.get("stage") == "inquiry" for e in trace.get("events", [])):
                continue
            break
        if normalized(row["content"][len(prefix):]) != expected:
            break
        boundary = row["message_seq"]
    if boundary is None:
        return {}
    consumed = set(state.get("clinical_input_message_ids", [])) | {r.get("answer_message_id") for r in state.get("inquiry_answers", [])}
    rows = all_rows("SELECT m.id,m.content,m.created_at,r.id AS run_id,r.telemetry,r.source_files FROM messages m "
        "JOIN chat_runs r ON r.source_message_id=m.id AND r.thread_id=m.thread_id "
        "WHERE m.thread_id=? AND r.user_id=? AND m.role='user' AND r.status='completed' "
        "AND m.message_seq>? AND m.message_seq<? ORDER BY m.message_seq LIMIT 50",
        (state["thread_id"], state["user_id"], boundary, current["message_seq"]))
    from .workflow import ingest_clinical_input
    recovered = {}
    for row in rows:
        trace = json.loads(row["telemetry"] or "{}")
        if (row["id"] in consumed or json.loads(row["source_files"] or "[]")
                or trace.get("identity_mode") != "clinical" or trace.get("identity_scope") != state["identity_scope"]
                or trace.get("episode_id") != state["episode_id"]
                or any(event.get("stage") == "inquiry" for event in trace.get("events", []))):
            continue
        replay = {**state, **recovered, "message": row["content"], "clinical_message": row["content"], "source_message_id": row["id"],
            "run_id": row["run_id"], "file_text": "", "identity_current": [], "clinical_input_ingested": False,
            "identity_resolved_now": False, "pending_question": state["pending_question"],
            "pending_inquiry": state.get("pending_inquiry", {})}
        update = ingest_clinical_input(replay, collected_at=row["created_at"])
        if update:
            recovered.update(update)
            recovered.update(pending_context=update["episode_text"], clinical_input_ingested=False, clinical_input_has_new_facts=False)
            consumed.add(row["id"])
    return recovered
