"""Public progress is a projection, never a dump of private execution state."""
from __future__ import annotations

import copy


def trace(value):
    allowed = {"status", "events", "phases_ms", "stop_reason", "budget", "stage_acceptances", "elapsedMs", "mode", "architecture_version",
               "workflow_cursor", "identity_scope", "identity_mode", "episode_id", "verification", "presentation", "safety", "inquiry", "answer_citations", "cancel_reason", "preflight"}
    result = {k: copy.deepcopy(v) for k, v in (value or {}).items() if k in allowed}
    # Ordinary users may inspect their own source facts and final citations;
    # prompts, rejected artifacts and tool payloads belong only to ops.
    return result


def result(value):
    value = copy.deepcopy(value)
    if isinstance(value.get("trace"), dict):
        value["trace"] = trace(value["trace"])
    if isinstance(value.get("message"), dict) and isinstance(value["message"].get("trace"), dict):
        value["message"]["trace"] = trace(value["message"]["trace"])
    if isinstance(value.get("payload"), dict):
        value["payload"] = result(value["payload"])
    return value


def event(value):
    value = result(value)
    kind, payload = value.get("type"), value.get("payload", {})
    if kind == "agent.action":
        value["payload"] = {k: payload[k] for k in ("agent", "step", "tool", "tool_call_id") if k in payload}
    elif kind == "agent.observation":
        observation = payload.get("observation", {})
        value["payload"] = {"agent": payload.get("agent"), "observation": {k: observation[k] for k in (
            "step", "tool", "tool_call_id", "status", "outcome", "error_code", "retry_count", "max_retries", "started_at", "elapsed_ms") if k in observation}}
    elif kind == "candidate.delta":
        value["payload"] = {"channel": "status", "text": ""}
    elif kind in {"candidate.started", "candidate.completed"}:
        value["payload"] = {"status": "awaiting_review"}
    elif kind in {"review.started", "review.approved", "review.rejected"}:
        value["payload"] = {"status": kind.split(".")[-1]}
    return value
