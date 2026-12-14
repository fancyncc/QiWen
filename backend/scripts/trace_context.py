"""Billable synthetic one-process diagnostic. Only structural evidence leaves the temp DB."""
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

from scripts.check_context_live import CASE


def emit(**row):
    print("TRACE " + json.dumps(row, ensure_ascii=True, separators=(",", ":")), file=sys.__stdout__, flush=True)


def probe(root, group):
    from fastapi.testclient import TestClient
    from app import model, context_recovery, retrieval, preflight
    from app.agents import runtime, tools
    from app.config import DB_PATH, MODEL_MODE
    from app.db import one, all_rows
    from app.failure_trace import fingerprint
    from app.main import app
    from app.run_replay import stop_summary, TOOLS, receipt_summary
    if DB_PATH.parent != Path(root).resolve() or MODEL_MODE != "openai_compatible":
        raise RuntimeError("Isolated live environment required")
    if group == "base":
        # Never remove authoritative facts, patient bindings or pending questions.
        context_recovery.recent_messages = lambda *args: []
    if group not in ("split", "full", "live"):
        runtime._review_selection = lambda task, fits: task
    elif group == "split":
        import app.context_compaction as cc
        old = cc.enabled
        cc.enabled = lambda level: level == 3 or old(level)
        # Preserve the regular reviewer-only L3 switch without clinical compression.
        cc.prepare_clinical = lambda messages, *args, **kwargs: (messages, {})
    wires = []
    observations = []
    findings = []
    from app.verification import engine
    apply_report = engine._apply_report

    def capture_report(state, data, package, attempt, report):
        import re
        for item in report.findings:
            path = item.field_path
            findings.append({"target": item.target_kind, "revision": item.target_revision,
                "ref": fingerprint(item.target_id), "code": item.code, "severity": item.severity,
                "path": path if re.fullmatch(r"(?:/(?:[a-z_]{1,40}|[0-9]{1,3}))*", path) else fingerprint(path)})
        return apply_report(state, data, package, attempt, report)

    engine._apply_report = capture_report
    complete_json = preflight.acomplete_json

    async def verify_fields(system, payload, **kwargs):
        result = await complete_json(system, payload, **kwargs)
        text = json.loads(payload)["current_input"]
        for i, item in enumerate(result.get("observations", [])):
            observations.append({"index": i, "category": item["category"],
                                 "quote_exact": item["quote"] in text, "entity_exact": item["entity"] in item["quote"],
                                 "digits": item["entity"].isdigit(), "years_suffix": item["entity"].endswith("岁")})
        return result
    preflight.acomplete_json = verify_fields
    original = model.observe_input

    def collect(kind, value):
        if kind == "model_request":
            messages = value["messages"]
            text = messages[1]["content"]
            wire = dict(role=value["role"], roles=[m["role"] for m in messages],
                        system=fingerprint(messages[0]["content"]), request=fingerprint(messages),
                        sizes=[len((m.get("content") or "").encode()) for m in messages],
                        markers=[term in text for term in ("入睡困难", "无过敏史", "未服药", "没有胸痛", "舌脉不清楚")])
            try:
                payload = json.loads(text)
                if isinstance(payload, dict):
                    for key in ("recent_messages", "conversation", "summary_background"):
                        if isinstance(payload.get(key), list):
                            wire[key] = len(payload[key])
                    safe = payload.get("safety_context") or {}
                    if safe:
                        wire.update(facts=len(safe.get("facts", [])), pending=bool(safe.get("pending")),
                                    answers=len(safe.get("answers") or {}), state=fingerprint(safe.get("status")))
            except (ValueError, TypeError, AttributeError):
                pass
            wires.append(wire)
        return original(kind, value)
    model.observe_input = collect
    with TestClient(app, raise_server_exceptions=False) as client:
        if group != "live":
            fixture = tools.search_formulas({"symptoms": ["失眠"]}, tools.SearchArgs(query="失眠"))
            object.__setattr__(tools.FORMULA_TOOL, "handler", lambda state, args: fixture)
            emit(group=group, fixture=fingerprint(fixture), rows=len(fixture["formulas"]))
        else:
            hits, info = retrieval.retrieve_candidates({"keyword_query": "失眠", "semantic_query": "失眠"})
            emit(group=group, corpus=len(retrieval.active_corpus()), hits=len(hits),
                 hybrid=info.get("active_mode") == "hybrid", empty_index=info.get("vector_status") == "empty_index")
        account = client.post("/api/register", json={"username": "trace_" + uuid4().hex[:9], "password": uuid4().hex}).json()
        client.headers.update({"Authorization": "Bearer " + account["access_token"]})
        thread = client.post("/api/threads", json={"mode": "multi"}).json()["id"]
        for turn, message in enumerate(CASE, 1):
            wires.clear()
            observations.clear()
            findings.clear()
            rid = str(uuid4())
            response = client.post("/api/chat", json={"thread_id": thread, "run_id": rid, "message": message})
            row = one("SELECT status,telemetry FROM chat_runs WHERE id=?", (rid,))
            trace = json.loads(row["telemetry"])
            calls = []
            for c in trace.get("model_calls", []):
                part = {k: c[k] for k in ("role", "node", "status", "kind", "schema", "schema_revision", "finish",
                         "reasoning_tokens", "response_chars", "json_offset", "json_structure", "validation", "artifact_contract", "input_tokens",
                         "output_tokens", "review_phase", "inventory_part", "masked_output") if k in c}
                part["model_fp"] = fingerprint(c.get("model"))
                part["budget"] = {k: v for k, v in c.get("budget", {}).items() if k in (
                    "estimated_input_tokens", "estimation", "pressure_level", "before", "clinical_before",
                    "clinical_after", "clinical_level", "review_blocks_deferred", "output_reserve", "input_bytes",
                    "decoded_latest_batch", "pre_inventory_estimate", "protocol_reserve", "available_input",
                    "context_limit", "wire_bytes", "wire_estimate", "wire_unit")}
                calls.append(part)
            errors = []
            for r in all_rows("SELECT stage,kind,payload_json FROM conversation_diagnostics WHERE run_id=? "
                              "AND kind IN ('run_failure','preflight_failure','schema_rejected_artifact') ORDER BY rowid", (rid,)):
                body = json.loads(r["payload_json"])
                if "capacity" in body:
                    body["capacity"] = {key: val for key, val in body["capacity"].items()
                                        if key in ("unit", "role", "required_input", "available_input", "message_bytes")}
                errors.append(dict(stage=r["stage"], kind=r["kind"], **{k: body[k] for k in (
                    "schema", "schema_revision", "validation", "origin", "artifact", "capacity") if k in body}))
            data = response.json() if response.status_code == 200 else {}
            reviewed = bool((data.get("verification") or {}).get("main_chain_completed"))
            roles = {c["role"] for c in calls if c["status"] == "success"}
            ok = bool(reviewed and data.get("response") and row["status"] == "completed" and
                      {"bianzheng", "formula", "herb", "reviewer"} <= roles)
            stop = stop_summary(trace.get("stop_reason"))
            actions = []
            for r in all_rows("SELECT payload FROM run_events WHERE run_id=? AND type='agent.observation' ORDER BY sequence", (rid,)):
                obs = json.loads(r["payload"]).get("observation", {})
                if obs.get("tool") in TOOLS:
                    result = obs.get("result") or {}
                    actions.append({"tool": obs["tool"], "ok": obs.get("status") == "success",
                                    "found": result.get("found") is True,
                                    "rows": sum(len(result.get(k) or []) for k in ("documents", "formulas", "evidence"))})
            permits = one("SELECT count(*) AS n FROM release_permits WHERE run_id=? AND status='consumed'", (rid,))["n"]
            final_events = one("SELECT count(*) AS n FROM run_events WHERE run_id=? AND type='answer.final'", (rid,))["n"]
            reviews = [json.loads(r["payload"]).get("verdict") for r in all_rows(
                "SELECT payload FROM run_events WHERE run_id=? AND type='verification.completed' ORDER BY sequence", (rid,))]
            reviews = [v for v in reviews if v in ("pass", "reject", "revise", "needs_input")]
            mappings = [json.loads(r["payload_json"]) for r in all_rows(
                "SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='review_target_mapping' ORDER BY rowid", (rid,))]
            accepted = ok and permits == final_events == 1 and reviews[-1:] == ["pass"] and stop["code"] == "completed" and any(
                a["ok"] and a["tool"] == "search_formulas" and a["rows"] for a in actions) and any(
                a["ok"] and a["tool"] == "lookup_herb" and a["found"] for a in actions)
            emit(group=group, turn=turn, run_id=rid, http=response.status_code, stop=stop["code"], reasons=stop["reasons"],
                 tools=actions, accepted=accepted, permits=permits, final_events=final_events, verdicts=reviews,
                 mappings=mappings, findings=findings, receipts=[receipt_summary(s) for s in trace.get("stage_acceptances", [])],
                 linked=response.headers.get("X-Run-ID") == rid, calls=calls, errors=errors, wires=wires,
                 reviewed=reviewed, complete=ok, elapsed_ms=trace.get("elapsedMs"), observations=observations)
            if ok:
                return turn > 1 and accepted
            if response.status_code != 200 or data.get("intent_type") not in {"consult", "safety_advisory"}:
                break
    return False


if __name__ == "__main__":
    group = sys.argv[1]
    assert group in ("base", "memory", "compact", "split", "full", "live")
    with tempfile.TemporaryDirectory() as root, open(os.devnull, "w") as sink:
        os.environ.update(QIWEN_DATA_DIR=root, QIWEN_SUMMARY_ENABLED="false")
        for level in (1, 2, 3):
            os.environ[f"QIWEN_COMPACTION_L{level}"] = str(int(group in ("compact", "full", "live")))
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            try:
                passed = probe(root, group)
            except Exception as exc:
                from app.failure_trace import origin
                emit(group=group, error=origin(exc))
                passed = False
    sys.exit(0 if passed else 1)
