"""Owner-visible event replay with an explicit metadata-only projection."""
from __future__ import annotations

import json
import re

from .run_budget import DEFAULT_LIMITS
from .stage_acceptance import STAGES, STATUSES, REASONS


NODES = STAGES | {"prepare", "document_parse", "profile_load", "subject_resolve", "episode_resolve",
    "query_understanding",
    "workflow_start", "orchestrator", "orchestrator_start", "execute_stage", "auxiliary",
    "pre_safety", "inquiry", "main_route", "rag_decision", "search", "evaluate_retrieval", "rewrite_query",
    "evidence_ready", "revise_formula", "synthesis", "context_budget", "episode_write", "knowledge_search", "knowledge_answer"}
TOOLS = {"get_patient_profile", "search_classics", "search_formulas", "lookup_herb", "get_dosage_evidence",
         "check_herb_compatibility", "check_user_risks", "read_review_evidence", "read_review_artifact", "verify_review_candidate", "verify_review_citations"}
TYPES = {"candidate.started", "candidate.delta", "candidate.completed", "review.started", "review.approved",
         "tool.attempt", "tool.retry", "run.recovering",
         "orchestrator.decision", "workflow.stage_changed", "task.started", "task.completed", "artifact.invalidated",
         "verification.started", "verification.completed", "acceptance.decided", "repair.started",
         "review.rejected", "stage", "phase", "agent.action", "agent.observation", "agent.completed",
         "stage.acceptance", "answer.final", "run.failed", "run.cancelled"}
STOP_CODES = {"completed", "needs_input", "insufficient_evidence", "safety_restricted", "model_unavailable",
    "budget_exhausted", "context_capacity", "step_limit", "invalid_output", "service_failure", "user_cancelled",
    "client_disconnect", "service_restart", "service_shutdown", "stage_rejected"}


def number(value):
    return value if type(value) in (int, float) and 0 <= value < 1e15 else None


def mapping(value):
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value) if isinstance(value, str) else None
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def enum(value, values):
    return value if isinstance(value, str) and value in values else "unknown"


def receipt_summary(value):
    value = value if isinstance(value, dict) else {}
    return {"stage": enum(value.get("stage"), STAGES), "status": enum(value.get("status"), STATUSES),
            "blocking": value.get("blocking") is True,
            "reasons": [reason for reason in value.get("reasons", []) if isinstance(reason, str) and reason in REASONS],
            "evidence_count": number(value.get("evidence_count")),
            "fact_reference_count": number(value.get("fact_reference_count")),
            **{key: value.get(key) if isinstance(value.get(key), str) and re.fullmatch(r"[a-f0-9]{64}", value[key]) else None
               for key in ("artifact_sha256", "scope_sha256", "candidate_sha256")}}


def stop_summary(value):
    value = value if isinstance(value, dict) else {}
    return {"code": enum(value.get("code"), STOP_CODES), "resource": enum(value.get("resource"), {*DEFAULT_LIMITS, "duration"}),
            "stage": enum(value.get("stage"), STAGES),
            "reasons": [reason for reason in value.get("reasons", []) if isinstance(reason, str) and reason in REASONS]}


def budget_summary(value):
    value = value if isinstance(value, dict) else {}
    return {"used": {key: number(value.get("used", {}).get(key)) for key in DEFAULT_LIMITS},
            "exhausted": enum(value.get("exhausted"), {*DEFAULT_LIMITS, "duration"}),
            "known_tokens": number(value.get("known_tokens")),
            "unknown_usage_requests": number(value.get("unknown_usage_requests"))}


def failure_summary(value):
    value = mapping(value)
    return {"category": enum(value.get("category"), {"upstream_unavailable", "rate_limited", "authentication",
                "timeout", "connection", "invalid_output", "http_error", "unavailable", "budget_exhausted"}),
            "http_status": value.get("http_status") if type(value.get("http_status")) is int and 400 <= value["http_status"] <= 599 else None,
            "resource": enum(value.get("resource"), {*DEFAULT_LIMITS, "duration"})}


def compression_summary(call):
    budget = mapping(call.get("budget"))
    if not budget or not number(budget.get("input_bytes")):
        return {}
    coverage = mapping(budget.get("coverage"))
    changed = any(coverage.get(k) for k in ("hidden_tools", "partial_tools", "reference_only"))
    level = max(number(budget.get("clinical_level")) or 0, int(changed))
    return {"context": {"bytes": number(budget.get("input_bytes")),
                        "actual_tokens": number(call.get("input_tokens")),
                        "level": level, "split": budget.get("capacity_tool_selection") is True,
                        "repacked": bool(level or (number(budget.get("before")) or 0) >
                                         (number(budget.get("estimated_input_tokens")) or 0))}}


def model_summary(calls):
    roles = {"inquiry", "knowledge", "safety_preflight", "summary", "profile_extraction", "retrieval_evaluation",
             "query_rewrite", "bianzheng", "formula", "herb", "synthesis", "reviewer", "cross_encoder"}
    statuses = {"running", "success", "failed", "cancelled", "invalid_output", "budget_exhausted"}
    return [{"node": enum(call.get("node"), NODES), "role": enum(call.get("role"), roles),
             "status": enum(call.get("status"), statuses), "elapsed_ms": number(call.get("elapsed_ms")),
             "failure": failure_summary(call.get("failure")), **compression_summary(call),
             "attempts": [{"status": enum(attempt.get("status"), statuses), "failure": failure_summary(attempt.get("failure"))}
                          for attempt in call.get("attempts", [])]}
            for call in calls]


def replay(row: dict, events: list[dict], *, after_sequence=0, limit=1000) -> dict:
    trace = mapping(row.get("telemetry"))
    timeline, issues, previous = [], [], after_sequence
    page = events[:limit]
    for event in page:
        sequence = event["sequence"]
        if type(sequence) is not int or sequence != previous + 1:
            issues.append("event_sequence_gap")
        previous = sequence
        kind = enum(event.get("type"), TYPES)
        payload = mapping(event.get("payload"))
        item = {"sequence": sequence, "type": kind}
        if kind == "stage":
            item.update(stage=enum(payload.get("stage"), NODES),
                        status=enum(payload.get("status"), {"start", "done", "failed", "cancelled"}),
                        elapsed_ms=number(payload.get("elapsed_ms")))
        elif kind == "stage.acceptance":
            item["acceptance"] = receipt_summary(payload)
        elif kind in {"agent.action", "agent.observation"}:
            observation = payload.get("observation", payload)
            item.update(tool=enum(observation.get("tool"), TOOLS),
                        status=enum(observation.get("status"), {"success", "failed"}),
                        outcome=enum(observation.get("outcome"), {"success", "no_match", "dependency_unavailable", "evidence_budget_exhausted", "failed", "retry_exhausted", "in_progress"}),
                        retry_count=number(observation.get("retry_count")))
        elif kind in {"tool.attempt", "tool.retry"}:
            item.update(tool=enum(payload.get("tool"), TOOLS), retry_count=number(payload.get("retry_count")),
                        status=enum(payload.get("status"), {"running", "retrying"}))
        elif kind in {"run.failed", "run.cancelled", "answer.final"}:
            item["stop_reason"] = stop_summary(payload.get("stop_reason", trace.get("stop_reason")))
        elif kind == "workflow.stage_changed":
            item.update(from_stage=enum(payload.get("from_stage"), STAGES), to_stage=enum(payload.get("to_stage"), STAGES | {"finished"}),
                        trigger=enum(payload.get("trigger"), {"normal_advance", "review_repair", "final_release"}))
        elif kind == "orchestrator.decision":
            item.update(stage=enum(payload.get("current_stage"), STAGES),
                        action=enum(payload.get("action"), {"dispatch_current", "advance", "pause", "retry_current", "apply_review_repair", "finalize"}))
        elif kind in {"task.started", "task.completed", "repair.started"}:
            item.update(stage=enum(payload.get("expert", payload.get("target_stage")), STAGES | {"synthesis"}),
                        repair_round=number(payload.get("repair_round")))
        elif kind in {"verification.started", "verification.completed"}:
            item.update(review_mode=enum(payload.get("review_mode", "agent"), {"agent", "deterministic_template"}),
                        verdict=enum(payload.get("verdict"), {"pass", "revise", "needs_input", "reject"}),
                        execution_status=enum(payload.get("execution_status", "running"), {"running", "completed", "unavailable", "invalid_output", "cancelled"}))
        elif kind == "acceptance.decided":
            item.update(action=enum(payload.get("action"), {"release", "repair", "ask_user", "restrict", "abort"}),
                        repair_round=number(payload.get("repair_round")))
        timeline.append(item)
    has_more = len(events) > limit
    if not after_sequence and not has_more:
        terminal = [item for item in timeline if item["type"] in {"run.failed", "run.cancelled", "answer.final"}]
        if len(terminal) > 1:
            issues.append("multiple_terminal_events")
        if terminal and terminal[-1]["sequence"] != timeline[-1]["sequence"]:
            issues.append("events_after_terminal")
        if row["status"] in {"completed", "failed", "cancelled"} and not terminal:
            issues.append("missing_terminal_event")
        expected = {"completed": "answer.final", "failed": "run.failed", "cancelled": "run.cancelled"}.get(row["status"])
        if terminal and expected and terminal[-1]["type"] != expected:
            issues.append("terminal_status_mismatch")
    return {"version": 1, "run_id": row["id"], "status": enum(row["status"], {"running", "cancelling", "completed", "failed", "cancelled"}),
            "read_only": True, "executable": False, "timeline": timeline,
            "stop_reason": stop_summary(trace.get("stop_reason")), "budget": budget_summary(trace.get("budget")),
            "model_calls": model_summary(trace.get("model_calls", [])),
            "stage_acceptances": [receipt_summary(value) for value in trace.get("stage_acceptances", [])],
            "integrity_issues": list(dict.fromkeys(issues)), "has_more": has_more,
            "next_after_sequence": page[-1]["sequence"] if has_more and page else None}
