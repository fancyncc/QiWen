import asyncio
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.db import connection, now, one
from app.main import app
from app.run_replay import replay
from evaluation.replay import Fixture, execute_fixture
from test_api import auth, register


FIXTURES = Path(__file__).resolve().parents[1] / "evaluation/datasets/replay"


@pytest.fixture(autouse=True)
def initialize_isolated_replay_schema():
    # conftest selects a temporary database. Permission checks must not depend
    # on another test having started the application before this module runs.
    from app.db import init_db
    init_db()


@pytest.mark.parametrize("path", sorted(FIXTURES.glob("*.json")), ids=lambda value: value.stem)
def test_versioned_failure_fixtures_execute_real_loop_and_gate(path):
    fixture = Fixture.model_validate_json(path.read_bytes())
    first = asyncio.run(execute_fixture(fixture))
    second = asyncio.run(execute_fixture(fixture))
    assert first["gate"] == second["gate"] == "passed"
    assert first["actual"] == second["actual"]
    assert first["acceptances"] == second["acceptances"]


def test_fixture_replay_detects_behavior_or_tool_argument_regression():
    value = json.loads((FIXTURES / "tool_timeout.json").read_text(encoding="utf-8"))
    value["expected"]["model_requests"] = 1
    report = asyncio.run(execute_fixture(Fixture.model_validate(value)))
    assert report["gate"] == "failed" and "model_requests" in report["differences"]
    value["expected"]["model_requests"] = 2
    value["tool_steps"][0]["arguments"]["query"] = "different"
    report = asyncio.run(execute_fixture(Fixture.model_validate(value)))
    assert report["gate"] == "failed" and report["protocol_issues"] == ["tool_arguments_mismatch"]


def test_fixture_cli_runs_in_isolated_process_without_modifying_business_data(tmp_path):
    root = Path(__file__).resolve().parents[2]
    output = tmp_path / "replay.json"
    env = {**os.environ, "PYTHONPATH": str(root / "backend"), "PYTHONIOENCODING": "utf-8"}
    command = [sys.executable, "-m", "evaluation.replay", "--output", str(output)]
    for path in sorted(FIXTURES.glob("*.json")):
        command += ["--fixture", str(path)]
    result = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=60)
    assert result.returncode == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["gate"] == "passed" and len(report["results"]) == 6
    assert all(row["fixture_sha256"] and row["scope"] == "synthetic_agent_runtime_and_stage_acceptance" for row in report["results"])


def test_invalid_fixture_cli_never_prints_validation_input(tmp_path):
    root = Path(__file__).resolve().parents[2]
    fixture = tmp_path / "invalid.json"
    secret = "synthetic-private-value"
    fixture.write_text(json.dumps({"version": secret, "headers": {"Authorization": secret}}), encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(root / "backend"), "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run([sys.executable, "-m", "evaluation.replay", "--fixture", str(fixture)],
                            cwd=root, env=env, capture_output=True, timeout=30)
    assert result.returncode == 1
    assert secret.encode() not in result.stdout + result.stderr


def test_replay_api_is_owned_paginated_read_only_and_redacts_payloads():
    secret = "synthetic-private-patient-or-token"
    with TestClient(app) as client:
        access, user_id = register(client, "replay_" + uuid4().hex[:8])
        outsider, _ = register(client, "replay_other_" + uuid4().hex[:8])
        headers = auth(access)
        thread = client.post("/api/threads", headers=headers, json={"mode": "fixed"}).json()["id"]
        run_id = str(uuid4())
        trace = {"stop_reason": {"code": "stage_rejected", "stage": "formula", "reasons": ["unknown_plan_source"]},
                 "stage_acceptances": [{"stage": "formula", "status": "rejected", "blocking": True,
                    "reasons": ["unknown_plan_source", secret], "artifact_sha256": secret}],
                 "profile": secret, "prompt": secret, "headers": {"Authorization": secret}}
        events = [
            ("stage", {"stage": "formula", "status": "start", "label": secret}),
            ("candidate.delta", {"text": secret}),
            ("agent.observation", {"observation": {"tool": "search_formulas", "status": "success", "result": {"formulas": [{"name": secret}]}}}),
            ("stage.acceptance", trace["stage_acceptances"][0]),
            ("run.failed", {"error": secret, "stop_reason": trace["stop_reason"]})]
        with connection() as db:
            db.execute("INSERT INTO chat_runs(id,thread_id,user_id,status,telemetry,created_at,updated_at) VALUES(?,?,?,'failed',?,?,?)",
                       (run_id, thread, user_id, json.dumps(trace), now(), now()))
            for sequence, (kind, payload) in enumerate(events, 1):
                db.execute("INSERT INTO run_events(run_id,sequence,type,payload) VALUES(?,?,?,?)", (run_id, sequence, kind, json.dumps(payload)))
        before = one("SELECT * FROM chat_runs WHERE id=?", (run_id,))
        assert client.get(f"/api/runs/{run_id}/replay").status_code == 401
        assert client.get(f"/api/runs/{run_id}/replay", headers=auth(outsider)).status_code == 404
        first = client.get(f"/api/runs/{run_id}/replay?limit=2", headers=headers).json()
        assert first["has_more"] and first["next_after_sequence"] == 2
        second = client.get(f"/api/runs/{run_id}/replay?after_sequence=2", headers=headers).json()
        assert [event["sequence"] for event in second["timeline"]] == [3, 4, 5]
        full = client.get(f"/api/runs/{run_id}/replay", headers=headers).json()
        assert full["read_only"] and not full["executable"] and not full["integrity_issues"]
        assert secret not in json.dumps(full)
        assert full == client.get(f"/api/runs/{run_id}/replay", headers=headers).json()
        assert one("SELECT * FROM chat_runs WHERE id=?", (run_id,)) == before
        assert client.get(f"/api/runs/{run_id}/replay?limit=1001", headers=headers).status_code == 422


@pytest.mark.parametrize("events,status,issue", [
    ([], "failed", "missing_terminal_event"),
    ([{"sequence": 2, "type": "run.failed", "payload": {}}], "failed", "event_sequence_gap"),
    ([{"sequence": 1, "type": "run.failed", "payload": {}}, {"sequence": 2, "type": "answer.final", "payload": {}}], "failed", "multiple_terminal_events"),
    ([{"sequence": 1, "type": "answer.final", "payload": {}}], "failed", "terminal_status_mismatch"),
])
def test_replay_reports_event_integrity_issues(events, status, issue):
    before = copy.deepcopy(events)
    result = replay({"id": "r", "status": status, "telemetry": "{}"}, events)
    assert issue in result["integrity_issues"]
    assert events == before


def test_model_faults_are_replayable_without_provider_bodies_or_prompts():
    secret = "synthetic-private-upstream-body"
    trace = {"model_calls": [{"node": "formula", "role": "formula", "status": "failed", "model": secret,
        "prompt": secret, "failure": {"category": "timeout", "url": secret},
        "attempts": [{"status": "failed", "failure": {"category": "upstream_unavailable", "http_status": 503, "body": secret}}]}]}
    result = replay({"id": "r", "status": "running", "telemetry": json.dumps(trace)}, [])
    assert secret not in json.dumps(result)
    assert result["model_calls"][0]["failure"]["category"] == "timeout"
    assert result["model_calls"][0]["attempts"][0]["failure"]["http_status"] == 503
