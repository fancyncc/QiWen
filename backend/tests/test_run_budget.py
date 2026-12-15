"""Synthetic fault regressions for the shared run harness; no provider network."""
import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app import model, runs, workflow
from app.agents.runtime import ToolSpec, run_agent_graph
from app.db import connection, now, one
from app.main import app
from app.run_budget import RunBudget, RunBudgetExceeded
from scripts.inspect_run import summarize
from test_api import auth, register
from test_model import configure, output


async def invoke(kind="text"):
    if kind == "native":
        return await model.achat_tools([{"role": "user", "content": "synthetic"}], [], role="formula")
    return await model.acomplete("synthetic", "synthetic", role="formula", stream_output=False)


@pytest.mark.parametrize("kind", ["text", "native"])
def test_provider_retries_share_request_and_token_budget(monkeypatch, kind):
    requests = []
    def handler(request):
        requests.append(True)
        return httpx.Response(503)
    configure(monkeypatch, handler)
    monkeypatch.setenv("QIWEN_RUN_MAX_MODEL_REQUESTS", "2")
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_RETRIES", "5")

    async def run():
        context = model.InvocationContext()
        token = model.invocation.set(context)
        try:
            with pytest.raises(RunBudgetExceeded, match="model_requests"):
                await invoke(kind)
            assert len(requests) == context.budget.used["model_requests"] == 2
            assert context.budget.used["tokens"] > 0
            assert context.budget.unknown_usage_requests == 2
            assert len(context.calls[0]["attempts"]) == 2
            assert context.calls[0]["failure"] == {"category": "budget_exhausted", "resource": "model_requests"}
        finally:
            model.invocation.reset(token)
    asyncio.run(run())


@pytest.mark.parametrize("kind", ["text", "native"])
@pytest.mark.parametrize("usage", [None, {"prompt_tokens": 12}, {"prompt_tokens": 12, "completion_tokens": 3}])
def test_usage_is_shared_between_roles_and_missing_usage_keeps_reservation(monkeypatch, kind, usage):
    configure(monkeypatch, lambda request: output(usage=usage))
    async def run():
        context = model.InvocationContext()
        token = model.invocation.set(context)
        try:
            await invoke(kind)
            await model.acomplete("s", "u", role="reviewer", stream_output=False)
            assert context.budget.used["model_requests"] == 2
            if usage and "completion_tokens" in usage:
                assert context.budget.used["tokens"] == context.budget.known_tokens == 30
                assert context.budget.unknown_usage_requests == 0
            else:
                assert context.budget.used["tokens"] > 8000
                assert context.budget.known_tokens == 0
                assert context.budget.unknown_usage_requests == 2
        finally:
            model.invocation.reset(token)
    asyncio.run(run())


def test_token_budget_blocks_before_network_and_overreported_usage_is_terminal(monkeypatch):
    requests = []
    configure(monkeypatch, lambda request: requests.append(True) or output())
    async def run():
        context = model.InvocationContext()
        context.budget.limits["tokens"] = 1
        token = model.invocation.set(context)
        try:
            with pytest.raises(RunBudgetExceeded, match="tokens"):
                await invoke()
            assert not requests and context.budget.used["model_requests"] == 0
        finally:
            model.invocation.reset(token)
    asyncio.run(run())
    budget = RunBudget()
    budget.limits["tokens"] = 10
    reserved = budget.start_model_request(2, 2)
    with pytest.raises(RunBudgetExceeded, match="tokens"):
        budget.settle_model_request(reserved, {"prompt_tokens": 8, "completion_tokens": 5})
    with pytest.raises(RunBudgetExceeded, match="tokens"):
        budget.consume("tool_calls")


class Args(BaseModel):
    value: int


class Result(BaseModel):
    total: int


@pytest.mark.parametrize("batched", [False, True])
def test_tool_budget_counts_batch_items_and_is_shared_between_agents(monkeypatch, batched):
    monkeypatch.setattr(model, "MODEL_MODE", "mock")
    executed, events = [], []
    def tool(_state, args):
        executed.append(args.value)
        return {"total": args.value}
    def planner(step, observations):
        if step == 1:
            return {"tool_calls": [{"id": str(i), "name": "lookup", "arguments": {"value": i}}
                                   for i in range(2 if batched else 1)]}
        return {"final": {"total": 1}}
    async def agent():
        return await run_agent_graph(name="test", role="formula", task="synthetic", state={},
                                     tools=[ToolSpec("lookup", "synthetic", Args, tool)],
                                     output_schema=Result, mock_planner=planner, max_steps=4)
    async def run():
        context = model.InvocationContext(emit=lambda kind, data: events.append(kind))
        context.budget.limits["tool_calls"] = 1
        token = model.invocation.set(context)
        try:
            if not batched:
                await agent()
                events.clear()
            with pytest.raises(RunBudgetExceeded, match="tool_calls"):
                await agent()
            assert executed == [0]
            assert context.budget.used["tool_calls"] == 1
            assert "agent.completed" not in events
        finally:
            model.invocation.reset(token)
    asyncio.run(run())


def test_json_format_repair_uses_remaining_model_budget(monkeypatch):
    requests = []
    configure(monkeypatch, lambda request: requests.append(True) or output("invalid-json"))
    monkeypatch.setenv("QIWEN_TOOL_PROTOCOL", "json")
    monkeypatch.setattr(model, "TOOL_PROTOCOL", "json")
    async def run():
        context = model.InvocationContext(tool_protocol="json")
        context.budget.limits["model_requests"] = 1
        token = model.invocation.set(context)
        try:
            with pytest.raises(RunBudgetExceeded, match="model_requests"):
                await run_agent_graph(name="test", role="formula", task="synthetic", state={}, tools=[],
                                      output_schema=Result, mock_planner=lambda *_: {}, max_steps=4)
            assert len(requests) == 1
            assert context.budget.used["format_repairs"] == 1
        finally:
            model.invocation.reset(token)
    asyncio.run(run())


def test_native_budget_failure_cannot_fall_back_to_json(monkeypatch):
    requests = []
    configure(monkeypatch, lambda request: requests.append(True) or output())
    async def run():
        context = model.InvocationContext(tool_protocol="native")
        context.budget.limits["tokens"] = 1
        token = model.invocation.set(context)
        try:
            with pytest.raises(RunBudgetExceeded, match="tokens"):
                await run_agent_graph(name="test", role="formula", task="synthetic", state={}, tools=[],
                                      output_schema=Result, mock_planner=lambda *_: {}, max_steps=4)
            assert context.tool_protocol == "native" and not requests
            assert len(context.calls) == 1
        finally:
            model.invocation.reset(token)
    asyncio.run(run())


def test_total_model_deadline_closes_stalled_stream_without_retry(monkeypatch):
    closed, requests = [], []
    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(60)
            yield b"{}"
        async def aclose(self):
            closed.append(True)
    configure(monkeypatch, lambda request: requests.append(True) or httpx.Response(200, stream=Body()))
    async def run():
        context = model.InvocationContext()
        context.budget.duration_seconds = .05
        token = model.invocation.set(context)
        try:
            with pytest.raises(RunBudgetExceeded, match="duration"):
                await invoke()
            assert len(requests) == 1 and closed
            assert context.budget.exhausted == "duration"
        finally:
            model.invocation.reset(token)
    asyncio.run(run())


@pytest.mark.parametrize("node,resource", [("search", "tool_calls"), ("knowledge_search", "tool_calls"),
                                         ("revise_formula", "candidate_revisions")])
def test_workflow_nodes_share_retrieval_and_revision_limits(node, resource):
    from langgraph.graph import StateGraph, START, END
    executed = []
    def operation(state):
        executed.append(True)
        return {}
    async def run():
        context = model.InvocationContext()
        context.budget.limits[resource] = 1
        token = model.invocation.set(context)
        try:
            graph = StateGraph(dict)
            graph.add_node("first", workflow.instrument(node, operation))
            graph.add_node("second", workflow.instrument(node, operation))
            graph.add_edge(START, "first")
            graph.add_edge("first", "second")
            graph.add_edge("second", END)
            with pytest.raises(RunBudgetExceeded, match=resource):
                await graph.compile().ainvoke({})
            assert len(executed) == context.budget.used[resource] == 1
        finally:
            model.invocation.reset(token)
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["fixed", "multi"])
def test_budget_failure_is_persisted_without_final_answer_or_new_facts(monkeypatch, mode):
    requests = []
    # The app can also process a prior run's queued summary. Its separate
    # InvocationContext must not be counted as this chat's provider retry.
    configure(monkeypatch, lambda request: requests.append(
        model.invocation.get().run_id if model.invocation.get() else None) or httpx.Response(503))
    monkeypatch.setattr(workflow, "MODEL_MODE", "openai_compatible")
    monkeypatch.setenv("QIWEN_RUN_MAX_MODEL_REQUESTS", "1")
    with TestClient(app) as client:
        access, _ = register(client, "budget_" + uuid4().hex[:8])
        headers = auth(access)
        thread = client.post("/api/threads", headers=headers, json={"mode": mode}).json()["id"]
        before = one("SELECT state,version FROM thread_safety_state WHERE thread_id=?", (thread,))
        run_id = str(uuid4())
        response = client.post("/api/chat", headers=headers, json={"thread_id": thread, "run_id": run_id,
                               "message": "我失眠三天，白天疲劳"})
        assert response.status_code == 503
        saved = client.get(f"/api/runs/{run_id}", headers=headers).json()
        assert saved["status"] == "failed"
        assert saved["telemetry"]["stop_reason"] == {"code": "budget_exhausted", "resource": "model_requests"}
        assert saved["telemetry"]["budget"]["used"]["model_requests"] == requests.count(run_id) == 1
        events = client.get(f"/api/runs/{run_id}/events", headers=headers).json()
        assert events[-1]["type"] == "run.failed"
        assert events[-1]["payload"]["stop_reason"] == saved["telemetry"]["stop_reason"]
        assert not any(event["type"] == "answer.final" for event in events)
        assert one("SELECT state,version FROM thread_safety_state WHERE thread_id=?", (thread,)) == before
        assert not one("SELECT id FROM consultation_episodes WHERE thread_id=?", (thread,))
        history = client.get(f"/api/threads/{thread}/messages", headers=headers).json()
        assert history[-1]["intent_type"] == "failed"
        assert "运行预算" in history[-1]["content"]


@pytest.mark.parametrize("background", [False, True])
def test_total_deadline_stops_stalled_flow_and_prevents_commit(monkeypatch, background):
    async def stalled(*args):
        yield {"type": "stage", "stage": "inquiry", "status": "start"}
        await asyncio.sleep(60)
        yield {"type": "result", "data": {"response": "late"}}
    monkeypatch.setattr(runs, "run_flow", stalled)
    with TestClient(app) as client:
        access, _ = register(client, "deadline_" + uuid4().hex[:8])
        monkeypatch.setenv("QIWEN_RUN_TIMEOUT", "0.15")
        run_id = str(uuid4())
        response = client.post("/api/chat", headers=auth(access), json={"run_id": run_id,
                               "message": "synthetic", "background": background})
        # Either the timer cancels the await or a dispatch/commit fence observes
        # the elapsed deadline first. Both paths must terminate without a final.
        assert response.status_code in {200, 503}
        if response.status_code == 200:
            assert response.json()["stop_reason"] == {"code": "budget_exhausted", "resource": "duration"}
        saved = client.get(f"/api/runs/{run_id}", headers=auth(access)).json()
        assert saved["status"] in {"cancelled", "failed"}
        assert saved["telemetry"]["stop_reason"] == {"code": "budget_exhausted", "resource": "duration"}
        assert saved["telemetry"]["budget"]["exhausted"] == "duration"
        assert not one("SELECT sequence FROM run_events WHERE run_id=? AND type='answer.final'", (run_id,))
        assert run_id not in runs.active


def test_restart_preserves_budget_and_reports_explicit_stop_reason():
    with TestClient(app) as client:
        access, user_id = register(client, "budget_restart_" + uuid4().hex[:8])
        thread = client.post("/api/threads", headers=auth(access), json={"mode": "multi"}).json()["id"]
    run_id = str(uuid4())
    budget = RunBudget()
    budget.consume("tool_calls")
    budget.start_model_request(10, 20)
    telemetry = {"mode": "multi", "budget": budget.snapshot()}
    with connection() as db:
        db.execute("INSERT INTO chat_runs(id,thread_id,user_id,status,telemetry,created_at,updated_at) VALUES(?,?,?,'running',?,?,?)",
                   (run_id, thread, user_id, json.dumps(telemetry), now(), now()))
    with TestClient(app) as client:
        saved = client.get(f"/api/runs/{run_id}", headers=auth(access)).json()
        assert {k: v for k, v in saved["telemetry"]["budget"].items() if k != "elapsed_seconds"} == {k: v for k, v in budget.snapshot().items() if k != "elapsed_seconds"}
        assert saved["telemetry"]["budget"]["elapsed_seconds"] >= telemetry["budget"]["elapsed_seconds"]
        assert saved["telemetry"]["mode"] == "multi"
        assert saved["telemetry"]["stop_reason"] == {"code": "service_restart"}


def test_diagnostics_allowlist_new_fields_and_success_reasons():
    secret = "private-credential"
    report = summarize({"id": "r", "thread_id": "t", "status": "failed", "telemetry": json.dumps({
        "stop_reason": {"code": secret, "resource": secret, "detail": secret},
        "budget": {"limits": {"tokens": secret}, "used": {"tokens": secret}, "exhausted": secret,
                   "known_tokens": secret, "unknown_usage_requests": secret, "private": secret}})})
    assert secret not in json.dumps(report)
    assert runs.result_reason({"intent_type": "consult"}) == {"code": "needs_input"}
    assert runs.result_reason({"intent_type": "safety_rejected"}) == {"code": "safety_restricted"}
    assert runs.result_reason({"intent_type": "knowledge"}) == {"code": "completed"}
    assert runs.result_reason({"agent_artifacts": {"formula": {"information_gap": "evidence"}}}) == {"code": "insufficient_evidence"}


def test_evaluation_manifest_tracks_harness_configuration_without_credentials(monkeypatch):
    from evaluation.runtime import manifest
    monkeypatch.setenv("QIWEN_RUN_MAX_MODEL_REQUESTS", "7")
    monkeypatch.setenv("QIWEN_MODEL_API_KEY", "synthetic-private-marker")
    report = manifest("mock_contract")
    assert report["public_settings"]["QIWEN_RUN_MAX_MODEL_REQUESTS"] == "7"
    from evaluation.runtime import BEHAVIOR_VERSION
    assert report["behavior_version"] == BEHAVIOR_VERSION
    assert "orchestrator" not in report["roles"] and "synthesis" not in report["roles"]
    assert "synthetic-private-marker" not in json.dumps(report)
