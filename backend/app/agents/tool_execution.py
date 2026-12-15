"""Bounded, traceable physical attempts for one logical tool operation."""
from __future__ import annotations

import asyncio
import time
from uuid import uuid4

import httpx
from pydantic import ValidationError

from .. import model
from ..conversation_store import diagnostic, digest
from ..db import now
from ..run_budget import RunBudgetExceeded
from .results import failure_fields, success_fields


def retryable(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in {408, 429} or exc.response.status_code >= 500
    return isinstance(exc, (TimeoutError, ConnectionError, httpx.TransportError))


async def execute(spec, state, arguments, call_id, stage, executor):
    # Validate before spending an execution attempt. Permission checks remain
    # in the caller and the bound handler; model-written IDs grant no access.
    try:
        spec.args_schema.model_validate(arguments)
    except ValidationError as exc:
        return {"status": "failed", "error": type(exc).__name__, **failure_fields(exc), "retry_count": 0, "attempts": []}
    context = model.invocation.get()
    scope = state.get("workflow_state", {}).get("scope", {}).get("scope_sha256", state.get("thread_id", ""))
    snapshot = state.get("review_package_sha256") if stage == "reviewer" else None
    key = digest([state.get("run_id"), stage, spec.name, spec.version, arguments, scope]
                 + ([snapshot] if snapshot else []))
    operations = context.tool_operations if context else {}
    if key in operations:
        previous = operations[key]
        if previous.get("outcome") in {"retry_exhausted", "in_progress"}:
            return {**previous, "reused_operation": True}
    operations[key] = {"status": "failed", "outcome": "in_progress", "operation_key": key, "attempts": [], "retry_count": 0}
    attempts = []
    maximum = min(3, max(0, spec.max_retries)) if spec.read_only or spec.idempotent else 0
    spent = 0
    if state.get("run_id"):
        from ..db import connection
        with connection() as db:
            rows = db.execute("SELECT kind,payload_json FROM conversation_diagnostics WHERE run_id=? AND stage=? AND kind IN ('tool_attempt_started','tool_attempt_completed') AND json_extract(payload_json,'$.operation_key')=? ORDER BY created_at,rowid", (state["run_id"], stage, key)).fetchall()
        import json
        for row in rows:
            saved = json.loads(row["payload_json"])
            spent = max(spent, saved["attempt_no"])
            if row["kind"] == "tool_attempt_completed":
                attempts.append({k: v for k, v in saved.items() if k != "result"})
                if saved.get("status") == "success":
                    replayed = {**saved["result"], "operation_key": key, "attempts": attempts, "retry_count": spent-1, "reused_operation": True}
                    operations[key] = replayed
                    return replayed
        if spent > maximum:
            exhausted = {"status": "failed", "outcome": "retry_exhausted", "operation_key": key, "attempts": attempts, "retry_count": max(0, spent-1), "reused_operation": True}
            operations[key] = exhausted
            return exhausted
    for index in range(spent, maximum + 1):
        if context:
            context.check()
        attempt = {"attempt_id": str(uuid4()), "attempt_no": index + 1, "tool_call_id": call_id,
                   "operation_key": key, "tool": spec.name, "tool_version": spec.version, "started_at": now()}
        if snapshot:
            attempt["review_package_sha256"] = snapshot
        started = time.monotonic()
        diagnostic(state.get("run_id"), stage, "tool_attempt_started", {**attempt, "arguments": arguments})
        if context and context.emit:
            context.emit("tool.attempt", {"stage": stage, "tool": spec.name, "attempt_no": index+1, "retry_count": index, "status": "running"})
        try:
            result = await executor(spec, state, arguments)
            fields = success_fields(result)
            if fields["outcome"] in {"dependency_unavailable", "evidence_budget_exhausted"}:
                outcome = {"status": "failed", "result": result, **fields}
                can_retry = fields.get("retryable") is True
            else:
                outcome = {"status": "success", "result": result, **fields}
                can_retry = False
        except (asyncio.CancelledError, RunBudgetExceeded):
            attempt.update(status="cancelled", elapsed_ms=round((time.monotonic()-started)*1000))
            diagnostic(state.get("run_id"), stage, "tool_attempt_completed", attempt)
            raise
        except Exception as exc:
            outcome = {"status": "failed", "error": type(exc).__name__, **failure_fields(exc)}
            can_retry = retryable(exc)
        attempt.update(status=outcome["status"], outcome=outcome["outcome"], error_code=outcome.get("error_code"),
                       retryable=can_retry, elapsed_ms=round((time.monotonic()-started)*1000))
        attempts.append(attempt)
        diagnostic(state.get("run_id"), stage, "tool_attempt_completed", {**attempt, "result": outcome})
        if not can_retry or index == maximum:
            if can_retry:
                outcome.update(status="failed", outcome="retry_exhausted", retryable=False,
                               feedback="同一操作已达到重试上限。请判断其他授权查询或返回证据不足，不得仅更换调用ID重试。")
            outcome.update(operation_key=key, max_retries=maximum, retry_count=index, attempts=attempts)
            operations[key] = outcome
            return outcome
        delay = min(.25 * 2**index, context.budget.remaining() if context else 2)
        attempt["retry_delay_ms"] = round(delay * 1000)
        if context and context.emit:
            context.emit("tool.retry", {"stage": stage, "tool": spec.name, "retry_count": index+1, "error_code": outcome.get("error_code"), "status": "retrying"})
        await asyncio.sleep(delay)
