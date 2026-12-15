from __future__ import annotations

import asyncio
import json
import os
import time
from uuid import uuid4
from .prescription import render_plan
from dataclasses import dataclass, field
import anyio

from .db import connection, now, one
from .model import InvocationContext, invocation
from .workflow import run_flow
from .run_budget import RunBudgetExceeded
from .context import ContextBudgetError


@dataclass
class Run:
    id: str
    thread_id: str
    user_id: str
    mode: str
    context: InvocationContext = field(default_factory=InvocationContext)
    turn: int | None = field(default=None, init=False)
    events: list[dict] = field(default_factory=list)
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    task: asyncio.Task | None = None
    deadline_task: asyncio.Task | None = None
    cancel_reason: str = ""
    stop_reason: dict = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)
    terminal: dict | None = None
    phase: str = "preparation"
    phase_started: float = field(default_factory=time.monotonic)
    phases_ms: dict = field(default_factory=dict)
    node_started: dict = field(default_factory=dict)


    candidate_id: str | None = None
    candidate_status: str = ""
    candidate_content: str = ""
    sequence: int = 0

    def __post_init__(self):
        self.context.emit = self.emit
        self.context.run_id = self.id
        self.context.fence_run = True
        from .agents.tool_registry import pin
        pin(self.context)

    def final_event(self, result, answer, trace):
        payload = {"done": True, "run_id": self.id, "thread_id": self.thread_id,
                   "elapsed_ms": trace["elapsedMs"], "response": result["response"],
                   "intent_type": result.get("intent_type"), "symptoms": result.get("symptoms", []),
                   "notes": result.get("consultation_notes", []), "message": answer, "trace": trace,
                   "flow": trace.get("presentation")}
        payload.update(stop_reason=trace.get("stop_reason", {}), budget=trace.get("budget", {}))
        payload.update({key: result.get(key) for key in ("architecture_version", "policy_version", "verification", "plan_candidate_id") if key in result})
        return {**payload, "candidate_id": self.candidate_id, "sequence": self.sequence + 1,
                "type": "answer.final", "payload": payload}

    def emit(self, event_type, payload=None, *, force=False):
        if force and self.context.fence_run:
            row = one("SELECT execution_epoch FROM chat_runs WHERE id=?", (self.id,))
            if not row or row["execution_epoch"] != self.context.execution_epoch:
                return None
        if not force:
            self.context.check()
        payload = payload or {}
        if event_type == "candidate.started":
            self.candidate_id = str(uuid4())
            self.context.answer_candidate_id = self.candidate_id
            self.candidate_status = "generating"
            self.candidate_content = payload.get("text", "")
            with connection() as db:
                db.execute("INSERT INTO candidates(id,run_id,status,content,kind,created_at,updated_at) VALUES(?,?,?,?, 'answer',?,?)",
                           (self.candidate_id, self.id, "generating", self.candidate_content, now(), now()))
        elif event_type == "candidate.delta":
            if self.candidate_status != "generating":
                return None
            if payload.get("channel") == "body":
                self.candidate_content += payload.get("text", "")
        elif event_type == "candidate.completed":
            self.candidate_status = "generated"
            self.candidate_content = payload.get("text", self.candidate_content)
        elif event_type == "review.started":
            self.candidate_status = "reviewing"
        elif event_type in {"review.rejected", "review.approved"}:
            self.candidate_status = "rejected" if event_type.endswith("rejected") else "approved"
        elif event_type in {"run.cancelled", "run.failed"}:
            self.candidate_status = "cancelled" if event_type.endswith("cancelled") else "failed"
        elif event_type == "answer.final":
            self.candidate_status = "final"
            self.candidate_content = payload["response"]
        if self.candidate_id:
            with connection() as db:
                db.execute("UPDATE candidates SET status=?,content=?,updated_at=? WHERE id=?",
                           (self.candidate_status, self.candidate_content, now(), self.candidate_id))
                if "plan" in payload:
                    db.execute("UPDATE candidates SET plan=? WHERE id=?",
                               (json.dumps(payload["plan"], ensure_ascii=False), self.candidate_id))
                if "review" in payload:
                    db.execute("UPDATE candidates SET review=? WHERE id=?",
                               (json.dumps(payload["review"], ensure_ascii=False), self.candidate_id))
        self.sequence += 1
        event = {"run_id": self.id, "candidate_id": self.candidate_id, "sequence": self.sequence,
                 "type": event_type, "payload": payload}
        # Existing REST completion fields and stage fields remain compatible during the protocol migration.
        if event_type in {"stage", "answer.final", "run.cancelled", "run.failed"}:
            event.update({key: value for key, value in payload.items() if key != "type"})
        with connection() as db:
            db.execute("INSERT INTO run_events(run_id,sequence,candidate_id,type,payload) VALUES(?,?,?,?,?)",
                       (self.id, self.sequence, self.candidate_id, event_type, json.dumps(payload, ensure_ascii=False)))
        self.queue.put_nowait(event)
        return event

    def close_nodes(self, status):
        for event in list(self.events):
            key = (event["stage"], event.get("attempt", 1))
            if event["status"] == "start" and not any(
                (item["stage"], item.get("attempt", 1)) == key and item["status"] != "start"
                for item in self.events
            ):
                self.events.append({**event, "status": status,
                                    "elapsed_ms": round((time.monotonic() - self.node_started.get(key, self.started)) * 1000)})

    def set_phase(self, phase: str):
        stamp = time.monotonic()
        if phase != self.phase:
            self.phases_ms[self.phase] = self.phases_ms.get(self.phase, 0) + round((stamp - self.phase_started) * 1000)
            self.phase, self.phase_started = phase, stamp

    def telemetry(self):
        return {"run_id": self.id, "turn": self.turn, "events": self.events, "model_calls": self.context.calls,
                "architecture_version": self.context.architecture_version, "workflow_cursor": self.context.workflow_cursor,
                "context_usage": self.context.contexts,
                "budget": self.context.budget.snapshot(), "stop_reason": self.stop_reason,
                "stage_acceptances": self.context.acceptances,
                "agent_decisions": self.context.agent_decisions,
                "elapsedMs": round((time.monotonic() - self.started) * 1000), "mode": self.mode,
                "phases_ms": self.phases_ms, "cancel_reason": self.cancel_reason}


active: dict[str, Run] = {}


def cancellation_reason(reason: str) -> dict:
    return {"code": {"timeout": "budget_exhausted", "service_restart": "service_restart",
                     "service_shutdown": "service_shutdown", "client_disconnect": "client_disconnect"}.get(reason, "user_cancelled"),
            **({"resource": "duration"} if reason == "timeout" else {})}


def result_reason(result: dict) -> dict:
    if result.get("limited_reason"):
        return {"code": "insufficient_evidence", "reason": result["limited_reason"]}
    preflight = result.get("preflight", {})
    if "preflight_unavailable" in preflight.get("risk_categories", []):
        return {"code": "model_unavailable"}
    if result.get("intent_type") in {"safety_rejected", "safety_advisory"} or result.get("safety_errors"):
        return {"code": "safety_restricted"}
    if result.get("intent_type") == "consult" or result.get("episode_pending") or result.get("agent_stop"):
        return {"code": "needs_input"}
    if (result.get("treatment_plan", {}).get("information_gap") == "evidence"
            or any(a.get("information_gap") == "evidence" for a in result.get("agent_artifacts", {}).values())):
        return {"code": "insufficient_evidence"}
    return {"code": "completed"}


def error_reason(run: Run, exc: Exception) -> dict:
    from .model import failure_details
    from .stage_acceptance import StageRejected
    if isinstance(exc, StageRejected):
        return {"code": "stage_rejected", "stage": exc.receipt["stage"], "reasons": exc.receipt["reasons"]}
    if run.context.budget.exhausted or isinstance(exc, RunBudgetExceeded):
        return {"code": "budget_exhausted", "resource": run.context.budget.exhausted or exc.resource}
    if isinstance(exc, ContextBudgetError):
        return {"code": "context_capacity"}
    if getattr(exc, "stop_code", None) in {"step_limit", "invalid_output"}:
        return {"code": exc.stop_code}
    details = failure_details(exc)
    return {"code": "invalid_output" if details["category"] == "invalid_output" else "service_failure",
            "failure": details}


def persist_stop(run: Run, status: str):
    trace = {**run.telemetry(), "status": status}
    # A completed run is immutable: a disconnect while sending cannot erase its authoritative result.
    with connection() as db:
        changed = db.execute("UPDATE chat_runs SET status=?,telemetry=?,updated_at=? WHERE id=? AND execution_epoch=? AND status IN ('running','cancelling')",
                             (status, json.dumps(trace, ensure_ascii=False), now(), run.id, run.context.execution_epoch)).rowcount
        if changed:
            from .consultation.store import invalidate_permits
            invalidate_permits(db, run.id)
            from uuid import uuid4
            db.execute("INSERT INTO messages(id,thread_id,role,content,intent_type,trace,created_at) VALUES(?,?,?,?,?,?,?)",
                       (str(uuid4()), run.thread_id, "assistant",
                        ("本轮已达到运行时限，已停止，请稍后重试。" if run.cancel_reason == "timeout"
                         else "服务更新中断了本轮问答，请重新发送。" if run.cancel_reason in {"service_shutdown", "service_restart"}
                         else "已停止，本轮没有生成最终答复。") if status == "cancelled" else (
                             RunBudgetExceeded.public_message if run.stop_reason.get("code") == "budget_exhausted"
                             else ContextBudgetError.public_message if run.stop_reason.get("code") == "context_capacity"
                             else "本轮阶段验收未通过，已停止，未提交最终答复，请稍后重试。" if run.stop_reason.get("code") == "stage_rejected"
                             else "问答暂不可用，本轮未提供治疗建议，请稍后重试。"),
                        status, json.dumps(trace, ensure_ascii=False), now()))


async def execute(run: Run, message: str, profile: dict, file_text: str, save):
    from .blocking import deadline
    token = invocation.set(run.context)
    deadline_token = deadline.set(run.context.budget.started + run.context.budget.duration_seconds)
    try:
        run.turn = one("SELECT count(*) AS n FROM chat_runs WHERE thread_id=? AND rowid <= "
                       "(SELECT rowid FROM chat_runs WHERE id=?)", (run.thread_id, run.id))["n"]
        if run.candidate_id is None:
            run.emit("candidate.started", {})

        async for event in run_flow(run.thread_id, run.mode, message, profile, file_text, run.user_id, run.id):
            run.context.check()
            if event["type"] == "stage":
                if event["status"] == "start":
                    run.node_started[(event["stage"], event.get("attempt", 1))] = time.monotonic()
                    phase = ("generation" if event["stage"] in {"bianzheng", "formula", "herb", "synthesis", "revise_formula"}
                             else "review" if event["stage"] in {"reviewer", "safety"} else None)
                    if phase and phase != run.phase:
                        run.set_phase(phase)
                        run.emit("phase", {"phase": phase})
                run.events.append(event)
                with connection() as db:
                    db.execute("UPDATE chat_runs SET telemetry=?,updated_at=? WHERE id=?",
                               (json.dumps(run.telemetry(), ensure_ascii=False), now(), run.id))
                run.emit("stage", event)
            elif event["type"] == "result":
                from .consultation_followup import inquiry_progress
                # No await between the cancellation fence and atomic result + episode commit.
                run.set_phase("ready")
                run.stop_reason = result_reason(event["data"])
                trace = {**run.telemetry(), "status": "completed", "preflight": event["data"].get("preflight", {}),
                         "classics_retrieval": {"attempts": event["data"].get("retrieval_history", []),
                                                "final": event["data"].get("retrieval_trace", {})},
                         "inquiry": {"facts": event["data"].get("symptom_facts", []),
                                     "pending": event["data"].get("symptom_pending"),
                                     "progress": inquiry_progress(event["data"])},
                         "agents": {"traces": event["data"].get("agent_traces", {}),
                                    "artifacts": event["data"].get("agent_artifacts", {})},
                         "identity_scope": event["data"].get("identity_scope", ""),
                         "episode_id": event["data"].get("episode_id", ""),
                         "identity_mode": event["data"].get("identity_mode", ""),
                         "answer_citations": (event["data"].get("knowledge_citations", [])
                                              if event["data"].get("identity_mode") == "knowledge" else None),
                         "safety": {key: event["data"].get("safety_state", {}).get(key)
                                    for key in ("subject", "subject_confirmed", "subject_epoch", "subject_evidence", "status", "pending", "version")}}

                if not event["data"].get("architecture_version") and run.candidate_status != "approved":
                    if run.candidate_status == "rejected":
                        run.emit("candidate.started", {"restricted": True})
                    run.emit("candidate.completed", {"text": event["data"]["response"]})
                    run.emit("review.started", {"restricted": True})
                    run.emit("review.approved", {"review": {"approved": True, "restricted": True}, "plan": None})
                # The final event, candidate, answer and episode commit together.
                run.context.check()
                run.terminal = save(run, event["data"], trace)
                run.sequence = run.terminal["sequence"]
                run.candidate_status = "final"
                run.candidate_content = run.terminal["response"]
                run.queue.put_nowait(run.terminal)
    except asyncio.CancelledError:
        run.context.cancelled = True
        if run.cancel_reason == "service_shutdown":
            run.close_nodes("interrupted")
            with connection() as db:
                db.execute("UPDATE chat_runs SET status='interrupted',telemetry=?,updated_at=? WHERE id=? AND execution_epoch=? AND status IN ('running','cancelling')",
                           (json.dumps(run.telemetry(), ensure_ascii=False), now(), run.id, run.context.execution_epoch))
            return
        run.stop_reason = cancellation_reason(run.cancel_reason)
        run.set_phase("cancelled")
        # Custom stream events may be interrupted before delivery; close all unfinished nodes explicitly.
        run.close_nodes("cancelled")
        persist_stop(run, "cancelled")
        run.terminal = {"cancelled": True, "run_id": run.id, "thread_id": run.thread_id, "cancel_reason": run.cancel_reason,
                        "stop_reason": run.stop_reason, "budget": run.context.budget.snapshot()}
        run.terminal = run.emit("run.cancelled", run.terminal, force=True)
        raise
    except Exception as exc:
        from .conversation_store import diagnostic
        from .failure_trace import origin
        from .model import InvalidModelOutput
        diagnostic(run.id, "workflow", "run_failure", {"error_type": type(exc).__name__, "origin": origin(exc),
            "call_count": len(run.context.calls),
            **({"validation": exc.validation} if isinstance(exc, InvalidModelOutput) and exc.validation else {}),
            **({"capacity": exc.details} if isinstance(exc, ContextBudgetError) else {})})
        run.stop_reason = error_reason(run, exc)
        run.set_phase("failed")
        run.close_nodes("failed")
        persist_stop(run, "failed")
        from .stage_acceptance import StageRejected
        message = (RunBudgetExceeded.public_message if run.stop_reason["code"] == "budget_exhausted" else
                   exc.public_message if isinstance(exc, (ContextBudgetError, StageRejected)) else "问答暂不可用，本轮未提供治疗建议，请稍后重试。")
        run.terminal = {"error": message, "run_id": run.id, "stop_reason": run.stop_reason,
                        "budget": run.context.budget.snapshot()}
        run.terminal = run.emit("run.failed", run.terminal, force=True)
    finally:
        if run.deadline_task and run.deadline_task is not asyncio.current_task():
            run.deadline_task.cancel()
        invocation.reset(token)
        deadline.reset(deadline_token)
        from .checkpoint_retention import prune
        try:
            await asyncio.to_thread(prune)
        except Exception:
            # Maintenance never changes a committed answer; retry next completed run.
            pass
        finally:
            if active.get(run.id) is run:
                active.pop(run.id, None)


async def expire(run: Run, seconds: float):
    await asyncio.sleep(max(0, min(seconds, run.context.budget.started + run.context.budget.duration_seconds - time.monotonic())))
    await cancel(run.id, reason="timeout")


async def cancel(run_id: str, *, reason: str = "requested"):
    run = active.get(run_id)
    if not run:
        return
    row = one("SELECT status FROM chat_runs WHERE id=?", (run_id,))
    if not row or row["status"] not in {"running", "cancelling"}:
        return
    first_cancellation = not run.context.cancelled
    if first_cancellation:
        run.cancel_reason = reason
        run.stop_reason = cancellation_reason(reason)
        if reason == "timeout":
            run.context.budget.exhausted = run.context.budget.exhausted or "duration"
    run.context.cancelled = True
    with connection() as db:
        db.execute("UPDATE chat_runs SET status='cancelling',updated_at=? WHERE id=? AND status='running'", (now(), run_id))
    if run.task:
        if first_cancellation:
            run.task.cancel()
        # Starlette's ASGI 2.3 disconnect listener cancels an AnyIO scope.
        # Protect finalizers from repeated cancellation while HTTP streams close.
        with anyio.CancelScope(shield=True):
            try:
                await asyncio.shield(run.task)
            except asyncio.CancelledError:
                pass
    # Handles cancellation before the task got its first execution opportunity.
    if run.terminal is None and reason != "service_shutdown":
        persist_stop(run, "cancelled")
        run.terminal = {"cancelled": True, "run_id": run.id, "thread_id": run.thread_id, "cancel_reason": run.cancel_reason,
                        "stop_reason": run.stop_reason, "budget": run.context.budget.snapshot()}
        run.terminal = run.emit("run.cancelled", run.terminal, force=True)
        if active.get(run.id) is run:
            active.pop(run.id, None)


def recover_interrupted(save=None):
    rows = []
    with connection() as db:
        rows = [dict(row) for row in db.execute("SELECT * FROM chat_runs WHERE status IN ('running','cancelling','interrupted')")]
    for row in rows:
        run = Run(row["id"], row["thread_id"], row["user_id"], "fixed")
        run.context.execution_epoch = row.get("execution_epoch", 0)
        should_resume = save is not None and row["status"] != "cancelling" and row.get("recovery_count", 0) < max(0, int(os.getenv("QIWEN_MAX_AUTO_RECOVERIES", "3")))
        run.cancel_reason = "service_restart"
        run.stop_reason = cancellation_reason("service_restart")
        candidate = one("SELECT id FROM candidates WHERE run_id=? ORDER BY created_at DESC LIMIT 1", (run.id,))
        run.candidate_id = candidate["id"] if candidate else None
        run.context.answer_candidate_id = run.candidate_id
        run.sequence = one("SELECT COALESCE(MAX(sequence),0) AS value FROM run_events WHERE run_id=?", (run.id,))["value"]
        old = json.loads(row["telemetry"])
        run.context.acceptances = old.get("stage_acceptances", [])
        run.mode = old.get("mode", "fixed")
        budget = old.get("budget", {})
        elapsed = budget.get("elapsed_seconds", 0)
        if type(elapsed) in (int, float) and elapsed >= 0:
            run.context.budget.started -= elapsed
        run.context.agent_decisions = old.get("agent_decisions", {})
        if type(budget.get("limits", {}).get("duration_seconds")) in (int, float):
            run.context.budget.duration_seconds = budget["limits"]["duration_seconds"]
        if budget.get("exhausted") in {*run.context.budget.limits, "duration"}:
            run.context.budget.exhausted = budget["exhausted"]
        for key in run.context.budget.limits:
            if type(budget.get("limits", {}).get(key)) is int:
                run.context.budget.limits[key] = budget["limits"][key]
            if type(budget.get("used", {}).get(key)) is int:
                run.context.budget.used[key] = budget["used"][key]
        for key in ("known_tokens", "unknown_usage_requests"):
            if type(budget.get(key)) is int:
                setattr(run.context.budget, key, budget[key])
        run.events = old.get("events", [])
        run.context.calls = old.get("model_calls", [])
        run.context.contexts = old.get("context_usage", [])
        from .conversation_store import digest
        with connection() as db:
            for saved in db.execute("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='tool_contract_snapshot'", (run.id,)):
                for contract in json.loads(saved[0]):
                    run.context.tool_contracts[contract["name"]+":"+contract["version"]] = digest(contract)
        for call in run.context.calls:
            if call.get("status") == "running":
                call["status"] = "cancelled"
        try:
            run.context.budget.check()
        except RunBudgetExceeded:
            should_resume = False
        if should_resume and not run.context.budget.exhausted:
            source = one("SELECT content FROM messages WHERE id=? AND thread_id=? AND role='user'", (row["source_message_id"], row["thread_id"]))
            if source:
                with connection() as db:
                    changed = db.execute("UPDATE chat_runs SET status='running',execution_epoch=execution_epoch+1,recovery_count=recovery_count+1 WHERE id=? AND execution_epoch=? AND status IN ('running','interrupted')",
                                         (run.id, run.context.execution_epoch)).rowcount
                if changed:
                    run.context.execution_epoch += 1
                    run.context.recovering = True
                    run.cancel_reason, run.stop_reason = "", {}
                    run.candidate_status = "generating"
                    active[run.id] = run
                    run.emit("run.recovering", {"status": "recovering", "recovery_count": row.get("recovery_count", 0)+1})
                    run.task = asyncio.create_task(execute(run, source["content"], {}, "", save))
                    run.deadline_task = asyncio.create_task(expire(run, run.context.budget.remaining()))
                    continue
        if row["status"] == "interrupted":
            with connection() as db:
                db.execute("UPDATE chat_runs SET status='cancelling' WHERE id=? AND status='interrupted' AND execution_epoch=?", (run.id, run.context.execution_epoch))
        run.close_nodes("cancelled")
        persist_stop(run, "cancelled")
        run.emit("run.cancelled", {"cancelled": True, "recovered": True, "stop_reason": run.stop_reason,
                                   "budget": run.context.budget.snapshot()}, force=True)
