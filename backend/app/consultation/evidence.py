"""Program-owned scope and evidence snapshots; no model-created provenance."""
from __future__ import annotations

import json
from uuid import uuid4

from ..db import one, now
from .. import model
from ..stage_acceptance import scope_signature
from ..prescription import patient_fingerprint
from ..safety_context import applicable_facts
from .contracts import ScopeSnapshot, FactRecord, FactSource, EvidenceRecord, EvidenceLocator, digest, canonical
from . import store


def scope_snapshot(state):
    safe = state.get("safety_state", {})
    episode = one("SELECT version FROM consultation_episodes WHERE id=? AND thread_id=?", (state.get("episode_id"), state["thread_id"]))
    profile = state.get("profile", {})
    inputs = one("SELECT source_files FROM chat_runs WHERE id=? AND user_id=?", (state["run_id"], state["user_id"]))
    uploads = []
    for upload_id in json.loads(inputs["source_files"] or "[]") if inputs else []:
        row = one("SELECT id,extracted_text FROM uploads WHERE id=? AND user_id=? AND thread_id=?", (upload_id, state["user_id"], state["thread_id"]))
        if row is None:
            raise ValueError("Selected attachment is no longer available")
        uploads.append({"id": row["id"], "sha256": digest(row["extracted_text"])})
    data = dict(identity_mode=state.get("identity_mode", "unresolved"), subject=safe.get("subject", "unknown"),
        subject_confirmed=bool(safe.get("subject_confirmed")), subject_epoch=safe.get("subject_epoch", 0),
        episode_id=state.get("episode_id") or None, episode_version=episode["version"] if episode else None,
        safety_state_version=state.get("safety_state_version", 0),
        profile_revision=profile.get("_safety_revision", 0) if profile else None,
        profile_sha256=patient_fingerprint(profile) if profile else None,
        facts_sha256=digest([state.get("symptom_facts", []), applicable_facts(safe)]),
        inquiry_sha256=digest([state.get("input_pending_inquiry", state.get("pending_inquiry", {})), state.get("inquiry_answers", []), state.get("inquiry_observations", [])]))
    return ScopeSnapshot(**data, scope_sha256=digest({"binding": scope_signature(state), "snapshot": data,
        "uploads": uploads, "query": state["message"]}))


def fact_records(state):
    if state.get("identity_mode") != "clinical" and not state.get("thread_history_records"):
        return []
    safe = state.get("safety_state", {})
    records = {}
    from ..fact_catalog import catalog
    raw_facts = list(catalog(state).values())
    for item in raw_facts:
        if (item.get("subject") != safe.get("subject") and "history" not in item.get("allowed_usages", [])) or item.get("superseded_by") or item.get("archived_episode"):
            continue
        src = item.get("source", {})
        if src.get("kind") == "summary" or src.get("thread_id") not in {None, "", state["thread_id"]}:
            continue
        kind = "attachment" if src.get("kind") == "attachment" else "confirmed_profile" if src.get("kind") in {"manual_profile", "confirmed_profile"} else "message"
        fact_id = item.get("id") or digest(item)[:32]
        source_id = src.get("message_id") or src.get("id") or state.get("source_message_id") or fact_id
        source = FactSource(kind=kind, source_id=source_id, source_revision=None,
            quote=src.get("quote", ""), start_char=src.get("start"), end_char=src.get("end"), collected_at=src.get("collected_at") or now())
        sources = [source]
        if kind == "attachment":
            sources = []
            quote = src.get("quote", "")
            for upload_id in src.get("upload_ids", []):
                upload = one("SELECT original_name,extracted_text FROM uploads WHERE id=? AND user_id=? AND thread_id=?", (upload_id, state["user_id"], state["thread_id"]))
                text = upload["extracted_text"] if upload else ""
                local_quote = quote
                prefix = upload["original_name"] + ": " if upload else ""
                if prefix and local_quote.startswith(prefix):
                    local_quote = local_quote[len(prefix):]
                if local_quote and local_quote in text:
                    start = text.index(local_quote)
                    sources.append(FactSource(kind="attachment", source_id=upload_id, source_revision=digest(text),
                        quote=local_quote, start_char=start, end_char=start + len(local_quote), collected_at=source.collected_at))
            if not sources:
                raise model.InvalidModelOutput("Attachment fact lacks a verifiable upload quote")
        value = item.get("details") or item.get("symptom") or item.get("entity", "")
        if item.get("category", "symptom") == "symptom":
            parts = [value]
            for key, label in (("duration_text", "时长"), ("timing_text", "时段"), ("degree_text", "程度"), ("trend_text", "变化")):
                if item.get(key) and item[key] not in value:
                    parts.append(label + item[key])
            value = "；".join(parts)
        records[fact_id] = FactRecord(fact_id=fact_id, fact_version_id=item.get("fact_version_id"), logical_fact_id=item.get("fact_id"), version_no=item.get("version_no"), category=item.get("category", "symptom"),
            entity=item.get("entity") or item.get("symptom", ""), subject=item["subject"],
            assertion=item.get("assertion", "uncertain"), temporal_scope=item.get("temporal_scope") or item.get("time_scope", "unknown"),
            confirmation="user_confirmed" if kind == "confirmed_profile" else "pending" if item.get("confirmation") == "unconfirmed" else "explicit",
            value_text=value, sources=sources)
    if len(records) > 256:
        raise ValueError("Fact snapshot exceeds contract capacity")
    return list(records.values())


def structured_source(kind, source_id, db=None):
    def fetch(sql, args):
        if db is None:
            return one(sql, args)
        row = db.execute(sql, args).fetchone()
        return dict(row) if row else None
    if kind == "formula":
        row = fetch("SELECT name,indication,source,contraindications,structured_herbs FROM formulas WHERE name=?", (source_id,))
        if row:
            row["herbs"] = json.loads(row.pop("structured_herbs") or "[]")
    elif kind == "herb":
        row = fetch("SELECT name,herb_id,properties,effects,indications,dosage,processing,contraindications,source,structured_dosage,source_ids,verification_status FROM herbs WHERE name=?", (source_id,))
        if row:
            for key, default in (("structured_dosage", "{}"), ("source_ids", "[]")):
                row[key] = json.loads(row[key] or default)
    elif kind == "dosage":
        row = fetch("SELECT * FROM dosage_evidence WHERE id=?", (source_id,))
    else:
        raise ValueError("Unknown structured evidence kind")
    return row


def register_evidence(state, role, observations):
    context = model.invocation.get()
    seen = {}
    for observation in observations:
        data = (observation.get("result", {}) if observation.get("status") == "success" else
                {key: observation[key] for key in ("error_code", "feedback", "retryable") if key in observation})
        if not isinstance(data, dict):
            continue
        observation_id = observation.setdefault("observation_id", str(uuid4()))
        candidates = []
        for doc in data.get("documents", []):
            if doc.get("source_type") == "attachment" or str(doc.get("id", "")).startswith("attachment:"):
                candidates.append(("attachment", doc["id"], doc.get("source_id", doc["id"]), doc))
            else:
                candidates.append(("classics", doc["id"], doc["id"], doc))
        for source in data.get("formulas", []):
            actual = structured_source("formula", source["name"])
            if actual:
                candidates.append(("formula", "formula:" + digest(actual), source["name"], actual))
        if observation.get("tool") == "lookup_herb" and data.get("found"):
            actual = structured_source("herb", data["name"])
            if actual:
                candidates.append(("herb", "herb-source:" + digest(actual), data["name"], actual))
        if observation.get("tool") == "get_dosage_evidence":
            for source in data.get("evidence", []):
                actual = structured_source("dosage", source["id"])
                if actual:
                    candidates.append(("dosage", source["id"], source["id"], actual))
        observation_evidence_ids = []
        for kind, evidence_id, source_id, source in candidates:
            if kind == "attachment":
                excerpt = source.get("quote") or source.get("excerpt", "")
                content_hash = digest({"upload": source_id, "revision": source["revision_id"], "excerpt": excerpt})
                version = source["revision_id"]
                locator = source.get("locator", {})
            elif kind == "classics":
                excerpt = source.get("excerpt") or source.get("body", "")
                actual = one("SELECT title,chapter,body FROM corpus WHERE id=?", (source_id,))
                if actual is None:
                    from ..evidence_sources import source_lookup
                    actual = source_lookup([]).get(source_id)
                if not actual or excerpt not in actual["body"]:
                    raise model.InvalidModelOutput("Unverifiable public source excerpt")
                content_hash = digest({k: actual[k] for k in ("title", "chapter", "body")})
                version = digest(source.get("retrieval", {}).get("source_revisions", []))
                locator = {}
            else:
                # Risk fields come first in the bounded model excerpt. The
                # complete source fingerprint is checked again at commit.
                ordered = {key: source[key] for key in ("name", "contraindications", "preparation", "population", "source") if key in source}
                ordered.update(source)
                excerpt = canonical(ordered)
                content_hash, version, locator = digest(source), digest(source), {}
            if len(excerpt) > 4000:
                excerpt = excerpt[:3900] + "\n[当前片段到此；完整来源由程序按内容指纹核对，不能推定未展示部分。]"
            record = EvidenceRecord(evidence_id=evidence_id, kind=kind, source_id=source_id,
                source_version=version, source_sha256=content_hash, excerpt=excerpt, excerpt_sha256=digest(excerpt),
                locator=EvidenceLocator(title=source.get("title") or source.get("name") or str(source_id),
                    chapter=source.get("chapter"), paragraph=locator.get("paragraph"), start_char=locator.get("start"), end_char=locator.get("end")),
                provenance_refs=[], observation_id=observation_id, visibility="current_run_private" if kind == "attachment" else "public",
                verification_status="unverified" if kind == "attachment" else "source_verified")
            record = store.save_evidence(state["run_id"], record)
            seen[record.evidence_id] = record
            observation_evidence_ids.append(record.evidence_id)
        if context:
            task_id = state.get("stage_task", {}).get("task_id")
            review_id = state.get("review_attempt_id")
            if task_id or review_id:
                from .contracts import ToolObservation
                outcome = observation.get("outcome", "success")
                if observation.get("status") != "success":
                    outcome = observation.get("error_code", "dependency_unavailable")
                    if outcome == "access_denied":
                        outcome = "denied"
                if outcome not in {"success", "no_match", "denied", "timeout", "invalid_arguments", "dependency_unavailable", "repeat_limit"}:
                    outcome = "dependency_unavailable"
                record = ToolObservation(observation_id=observation_id, run_id=state["run_id"], task_id=task_id if not review_id else None,
                    review_attempt_id=review_id, actor=role, tool_name=observation.get("tool", "unknown"),
                    arguments_sha256=digest(observation.get("arguments", {})), outcome=outcome,
                    evidence_ids=observation_evidence_ids,
                    result_sha256=digest(data), started_at=observation.get("started_at") or now(), duration_ms=observation.get("elapsed_ms", 0))
                store.save_observation(record, data)
    return list(seen.values())


def verify_structured_sources(db, evidence):
    for raw in evidence:
        record = EvidenceRecord.model_validate(raw) if isinstance(raw, dict) else raw
        if record.kind in {"formula", "herb", "dosage"}:
            actual = structured_source(record.kind, record.source_id, db)
            if actual is None or digest(actual) != record.source_sha256:
                raise ValueError("Structured evidence changed before commit")
        elif record.kind == "classics":
            row = db.execute("SELECT title,chapter,body FROM corpus WHERE id=?", (record.source_id,)).fetchone()
            if row is None:
                from ..evidence_sources import source_lookup
                row = source_lookup([]).get(record.source_id)
            if not row or digest({key: row[key] for key in ("title", "chapter", "body")}) != record.source_sha256:
                raise ValueError("Public evidence changed before commit")
