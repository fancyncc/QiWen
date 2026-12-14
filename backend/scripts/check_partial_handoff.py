"""Billable final-answer probe with scripted specialists and an injected outage.

Uses a temporary application DB and bundled public SQL knowledge. Only synthesis
and independent review call the configured external provider. No user DB is read.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4


def run():
    from fastapi.testclient import TestClient
    from app.main import app
    from app import model, workflow
    from app.agents import multi
    from app.verification import partial, agent, engine
    from app.db import one, all_rows
    from app.safety import contains_dosing

    live_mode = model.MODEL_MODE
    if live_mode != "openai_compatible":
        raise RuntimeError("An explicitly configured external provider is required")
    original_graph, original_compose, original_review = multi.run_agent_graph, partial.compose, agent.review
    original_complete = model.acomplete_json
    generated, handoffs, inventories, findings, accepted = [], [], [], [], []
    original_apply = engine._apply_report

    def apply_report(state, data, package, attempt, report):
        findings.extend({"code": f.code, "severity": f.severity, "stage": f.responsible_stage} for f in report.findings)
        return original_apply(state, data, package, attempt, report)

    async def graph(**kwargs):
        if kwargs["role"] == "formula":
            planner = kwargs["mock_planner"]
            def outage(step, observations):
                if len(observations) >= 2:
                    raise model.ModelServiceError({"category": "timeout"})
                return planner(step, observations)
            kwargs["mock_planner"] = outage
        result = await original_graph(**kwargs)
        if result.limitation:
            handoffs.append(result.limitation)
        return result

    async def complete(system, payload, **kwargs):
        result = await original_complete(system, payload, **kwargs)
        if kwargs.get("role") == "synthesis":
            data = json.loads(payload)
            inventories.append({"assessment": bool(data["assessment"]), "formula": bool(data["formula_result"]),
                                "herb": bool(data["herb_result"]), "formula_entries": len(data["sources"]),
                                "herb_entries": len(data["tool_herb_entries"])})
            generated.append(result["answer"])
        return result

    async def compose(state, data):
        before = len(generated)
        approved = one("SELECT count(*) AS n FROM conversation_diagnostics WHERE run_id=? AND kind='partial_draft_accepted'",
                       (state["run_id"],))["n"]
        with patch.object(model, "MODEL_MODE", live_mode):
            result = await original_compose(state, data)
        after = one("SELECT count(*) AS n FROM conversation_diagnostics WHERE run_id=? AND kind='partial_draft_accepted'",
                    (state["run_id"],))["n"]
        accepted.append(len(generated) > before and after == approved + 1)
        return result

    async def review(*args, **kwargs):
        if handoffs != ["provider_timeout"] or not generated:
            raise RuntimeError("Probe did not exercise the injected handoff and synthesis")
        with patch.object(model, "MODEL_MODE", live_mode):
            return await original_review(*args, **kwargs)

    with (patch.object(model, "MODEL_MODE", "mock"), patch.object(workflow, "MODEL_MODE", "mock"),
          patch.object(multi, "run_agent_graph", graph),
          patch.object(partial, "compose", compose), patch.object(agent, "review", review),
          patch.object(engine, "_apply_report", apply_report),
          patch.object(model, "acomplete_json", complete), TestClient(app, raise_server_exceptions=False) as client):
        account = client.post("/api/register", json={"username": "handoff_" + uuid4().hex[:12],
                              "password": uuid4().hex}).json()
        client.headers.update({"Authorization": "Bearer " + account["access_token"]})
        rid = str(uuid4())
        response = client.post("/api/chat", json={"run_id": rid,
            "message": "我本人失眠三天，入睡困难，白天疲劳。没有胸痛、呼吸困难，无过敏史，没吃药。不用查古籍，不要剂量。"})
        body = response.json() if response.status_code == 200 else {}
        answer = body.get("response") or ""
        verification = body.get("verification") or {}
        trace = json.loads(one("SELECT telemetry FROM chat_runs WHERE id=?", (rid,))["telemetry"])
        verdicts = [json.loads(r["payload"]).get("verdict") for r in all_rows(
            "SELECT payload FROM run_events WHERE run_id=? AND type='verification.completed' ORDER BY sequence", (rid,))]
        finals = one("SELECT count(*) AS n FROM run_events WHERE run_id=? AND type='answer.final'", (rid,))["n"]
        permits = one("SELECT count(*) AS n FROM release_permits WHERE run_id=? AND status='consumed'", (rid,))["n"]
        used = bool(generated and accepted[-1:] == [True] and generated[-1] in answer)
        card = bool(body.get("message", {}).get("prescription") or body.get("flow", {}).get("prescription_reference"))
        report = dict(run_id=rid, specialists="scripted_with_real_sql_tools", injected="formula_timeout",
            http=response.status_code, handoffs=handoffs, inventory=inventories, generated_answer_used=used,
            main_chain_completed=verification.get("main_chain_completed"), release=verification.get("release_status"),
            verdicts=verdicts, findings=findings, chars=len(answer), dose=contains_dosing(answer), card=card, finals=finals, permits=permits,
            stop=(trace.get("stop_reason") or {}).get("code"), failure=(trace.get("stop_reason") or {}).get("failure"),
            elapsed_ms=trace.get("elapsedMs"), calls=[
                {k:c[k] for k in ("role", "status", "finish", "input_tokens", "output_tokens") if k in c}
                for c in trace.get("model_calls", []) if c.get("role") in {"synthesis", "reviewer"}],
            diagnostics=[dict(kind=r["kind"], reason=json.loads(r["payload_json"]).get("reason"),
                              errors=json.loads(r["payload_json"]).get("errors")) for r in all_rows(
                "SELECT kind,payload_json FROM conversation_diagnostics WHERE run_id=? AND kind IN "
                "('partial_draft_rejected','partial_review_failure')", (rid,))])
        report["passed"] = bool(response.status_code == 200 and handoffs == ["provider_timeout"] and used
            and verification.get("main_chain_completed") and verdicts[-1:] == ["pass"] and finals == permits == 1
            and not report["dose"] and not card)
        return report


def main():
    # Configuration must be redirected before importing any app module.
    with tempfile.TemporaryDirectory(prefix="qiwen-handoff-") as root, open(os.devnull, "w") as sink:
        os.environ.update(QIWEN_DATA_DIR=root, QIWEN_SUMMARY_ENABLED="false", QIWEN_RAG_MODE="bm25",
                          QIWEN_RAG_RERANK_MODE="none")
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            try:
                report = run()
            except Exception as exc:
                from app.failure_trace import origin
                report = {"passed": False, "origin": origin(exc)}
    print("TRACE " + json.dumps(report, ensure_ascii=True), file=sys.__stdout__, flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
