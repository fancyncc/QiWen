"""Explicit, billable acceptance test. Run inside the configured backend with -m scripts.check_context_live."""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
from uuid import uuid4


CASE = (
    "我本人男，35岁，最近入睡困难，白天疲劳，没有基础病、无过敏史、未服药，无其他不适。请做中医辨证分析，不用查古籍。",
    "已经持续三天，每晚睡五小时，食欲正常，大便正常，白天容易累，没有胸痛和呼吸困难，舌脉不清楚，情绪平稳。",
    "本人35岁男性，入睡困难三天，其他情况均不清楚，最近未用药，没有已知过敏史。",
)


def run(root):
    from fastapi.testclient import TestClient
    from app.config import DB_PATH, MODEL_MODE
    if DB_PATH.parent != Path(root).resolve() or MODEL_MODE != "openai_compatible":
        raise RuntimeError("Isolated live environment required")
    from app.main import app
    from app.db import one
    from app.run_replay import model_summary, stop_summary

    with TestClient(app, raise_server_exceptions=False) as client:
        account = client.post("/api/register", json={"username": "probe_" + uuid4().hex[:9],
                                                     "password": uuid4().hex}).json()
        client.headers.update({"Authorization": "Bearer " + account["access_token"]})
        thread = client.post("/api/threads", json={"mode": "multi"}).json()["id"]
        for turn, message in enumerate(CASE, 1):
            rid = str(uuid4())
            response = client.post("/api/chat", json={"thread_id": thread, "run_id": rid, "message": message})
            data = response.json() if response.status_code == 200 else {}
            row = one("SELECT status,telemetry FROM chat_runs WHERE id=?", (rid,))
            trace = json.loads(row["telemetry"] or "{}")
            calls = model_summary(trace.get("model_calls", []))
            roles = {c["role"] for c in calls if c["status"] == "success"}
            reviewed = bool((data.get("verification") or {}).get("main_chain_completed"))
            complete = bool(row["status"] == "completed" and data.get("response") and reviewed and
                            {"bianzheng", "formula", "herb", "reviewer"} <= roles)
            report = {"turn": turn, "http": response.status_code, "reviewed": reviewed,
                      "elapsed_ms": trace.get("elapsedMs"), "stop": stop_summary(trace.get("stop_reason")),
                      "successful_roles": sorted(roles), "calls": len(calls),
                      "compacted": sum(bool(c.get("context", {}).get("repacked")) for c in calls),
                      "max_bytes": max((c.get("context", {}).get("bytes") or 0 for c in calls), default=0)}
            report["measured_requests"] = sum((c.get("budget") or {}).get("estimation") == "provider_usage_plus_delta"
                                              for c in trace.get("model_calls", []))
            if report["stop"]["code"] == "context_capacity":
                failure = one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='run_failure'", (rid,))
                details = json.loads(failure["payload_json"]).get("capacity", {}) if failure else {}
                report["capacity_stage"] = details.get("role") if details.get("role") in roles else "other"
                report["required"] = details.get("required_input")
            print(json.dumps(report), file=sys.__stdout__, flush=True)
            if complete:
                return turn > 1
            if response.status_code != 200 or data.get("intent_type") not in {"consult", "safety_advisory"}:
                break
    return False


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="qiwen-context-") as root, open(os.devnull, "w") as sink:
        os.environ.update(QIWEN_DATA_DIR=root, QIWEN_RAG_MODE="mock", QIWEN_RAG_RERANK_MODE="none",
                          QIWEN_SUMMARY_ENABLED="false")
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            try:
                passed = run(root)
            except Exception as exc:
                print(json.dumps({"failed": type(exc).__name__}), file=sys.__stdout__)
                passed = False
    sys.exit(0 if passed else 1)
