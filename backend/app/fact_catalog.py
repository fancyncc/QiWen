"""One source-scoped catalogue for model input and deterministic acceptance."""
from __future__ import annotations

from .safety_context import applicable_facts


def catalog(state: dict) -> dict[str, dict]:
    safe = {"facts": [], "subject": "unknown", **state.get("safety_state", {})}
    subject = safe.get("subject")
    result = {}
    for raw in [*state.get("symptom_facts", []), *applicable_facts(safe)]:
        source = raw.get("source", {})
        if (not raw.get("id") or raw.get("subject") != subject or raw.get("superseded_by")
                or raw.get("superseded") or raw.get("archived_episode")
                or source.get("kind") == "summary"
                or source.get("thread_id") not in {None, "", state.get("thread_id")}
                or raw.get("episode_id") not in {None, "", state.get("episode_id")}):
            continue
        temporal = raw.get("temporal_scope", raw.get("time_scope", "unknown"))
        usages = ["background"]
        if temporal in {"current", "ongoing", "long_term", "lifetime"}:
            usages.append("opposition")
            # A risk/history fact can contextualize a conclusion, but is not
            # positive syndrome evidence simply because its ID was supplied.
            if raw.get("category", "symptom") == "symptom" and raw.get("assertion") == "present":
                usages.append("support")
        result[raw["id"]] = {**raw, "allowed_usages": usages}
    for raw in state.get("thread_history_records", []):
        if raw.get("source", {}).get("thread_id") == state.get("thread_id"):
            result[raw["id"]] = {**raw, "allowed_usages": ["history"]}
    return result


def visible_catalog(state: dict) -> list[dict]:
    return [{"fact_id": key, "fact_version_id": row.get("fact_version_id"),
             "category": row.get("category", "symptom"), "entity": row.get("entity", row.get("symptom")),
             "assertion": row.get("assertion"), "temporal_scope": row.get("temporal_scope", row.get("time_scope")),
             "allowed_usages": row["allowed_usages"]} for key, row in catalog(state).items()]
