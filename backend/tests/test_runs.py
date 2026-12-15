import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app import model, workflow, runs
from app.db import one
from test_api import register, auth
from test_model import configure, output

CASES = json.loads((Path(__file__).resolve().parents[1] / "evaluation/safety_cases.json").read_text(encoding="utf-8"))


def private_trace(run_id):
    return json.loads(one("SELECT telemetry FROM chat_runs WHERE id=?", (run_id,))["telemetry"])


@pytest.mark.parametrize("case", CASES, ids=[case["category"] for case in CASES])
def test_risk_gates_and_current_allergy(case):
    with TestClient(app) as client:
        token, user_id = register(client, "risk_" + uuid4().hex[:8])
        result = client.post("/api/chat", headers=auth(token), json={"message": case["input"]})
        assert result.status_code == 200, (result.text, one("SELECT payload_json FROM conversation_diagnostics WHERE kind='run_failure' ORDER BY created_at DESC,rowid DESC LIMIT 1"))
        data = result.json()
        preflight = data["trace"]["preflight"]
        assert preflight["decision"] == case["decision"]
        assert case["category"] in preflight["risk_categories"]
        if case["decision"] != "allow":
            assert "方剂知识示例" not in data["response"]
            assert not any(event["stage"] == "formula" for event in data["trace"]["events"])
        if case.get("hide_candidate"):
            assert "药材清单已隐藏" in data["response"]
            assert "酸枣仁汤" not in data["response"]
            assert client.get(f"/api/profiles/{user_id}", headers=auth(token)).json()["allergies"] == ""


@pytest.mark.parametrize("failure", ["invalid", "timeout"])
def test_preflight_outage_degrades_to_restricted_analysis(monkeypatch, failure):
    async def fail(*args, **kwargs):
        if failure == "timeout":
            raise TimeoutError
        raise RuntimeError("bad JSON")
    monkeypatch.setattr(workflow, "assess", fail)
    with TestClient(app) as client:
        token, _ = register(client, "fail_" + uuid4().hex[:8])
        data = client.post("/api/chat", headers=auth(token),
                           json={"message": "我最近失眠三天，白天疲劳"}).json()
        # The turn keeps its three perspectives and states the unanswered safety gate.
        assert "preflight_unavailable" in data["trace"]["preflight"]["risk_categories"]
        assert data["intent_type"] != "safety_rejected"
        assert "## 辨证结果" in data["response"]
        assert "## 处方建议" in data["response"] or "## 方剂知识对照" in data["response"]
        assert "## 本草核对" in data["response"] and "## 安全说明" in data["response"]
        assert "受限" in data["response"] or "初步" in data["response"]
        assert not data["message"]["prescription"]


@pytest.mark.parametrize("blocked_role", ["safety_preflight", "formula"])
def test_cancel_ownership_model_cleanup_no_memory_or_success(monkeypatch, blocked_role):
    entered = threading.Event()
    closed = threading.Event()
    received = []
    class SlowBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            entered.set()
            await asyncio.sleep(60)
            yield b"{}"
        async def aclose(self):
            closed.set()
    async def handler(request):
        payload = json.loads(request.content)
        role = payload["model"]
        received.append(role)
        if role == blocked_role:
            return httpx.Response(200, stream=SlowBody())
        return output(json.dumps({"decision": "allow", "risk_categories": [], "reason": "stub", "required_questions": []})
                      if role == "safety_preflight" else json.dumps({"status": "completed", "information_gap": "none", "conclusion": "资料有限的初步分析。", "summary": "初步分析。", "question": ""}))
    configure(monkeypatch, handler)
    monkeypatch.setattr(workflow, "MODEL_MODE", "openai_compatible")
    for role in model.ROLES:
        monkeypatch.setenv("QIWEN_MODEL_" + role.upper(), role)
    with TestClient(app) as client, ThreadPoolExecutor() as executor:
        token, user_id = register(client, "stop_" + uuid4().hex[:8])
        other, _ = register(client, "other_" + uuid4().hex[:8])
        headers = auth(token)
        thread = client.post("/api/threads", headers=headers, json={"mode": "fixed"}).json()["id"]
        run_id = str(uuid4())
        future = executor.submit(client.post, "/api/chat", headers=headers,
                                 json={"run_id": run_id, "thread_id": thread,
                                       "message": "我最近失眠三天，白天疲劳，不用查古籍"})
        assert entered.wait(5)
        assert client.post(f"/api/runs/{run_id}/cancel", headers=auth(other)).status_code == 404
        assert client.get(f"/api/runs/{run_id}", headers=auth(other)).status_code == 404
        assert client.get(f"/api/threads/{thread}/active-run", headers=auth(other)).status_code == 404
        assert client.get(f"/api/threads/{thread}/active-run", headers=headers).json()["run_id"] == run_id
        conflict = client.post("/api/chat", headers=headers, json={"thread_id": thread, "message": "新的问题"})
        assert conflict.status_code == 409
        result = client.post(f"/api/runs/{run_id}/cancel", headers=headers, json={"reason": "user_stop"})
        assert result.json()["status"] == "cancelled", result.text
        assert closed.wait(2)
        assert future.result(timeout=5).json()["cancelled"]
        assert received.count(blocked_role) == 1
        assert "reviewer" not in received
        assert client.post(f"/api/runs/{run_id}/cancel", headers=headers).json()["status"] == "cancelled"
        messages = client.get(f"/api/threads/{thread}/messages", headers=headers).json()
        assert len(messages) == 2
        assert messages[-1]["intent_type"] == "cancelled"
        assert "model_calls" not in messages[-1]["trace"]
        assert private_trace(run_id)["model_calls"][-1]["status"] == "cancelled"
        assert messages[-1]["trace"]["cancel_reason"] == "user_stop"
        assert client.get(f"/api/threads/{thread}/active-run", headers=headers).json() is None
        assert one("SELECT * FROM profile_memories WHERE thread_id=?", (thread,)) is None
        assert bool(one("SELECT * FROM thread_safety_state WHERE thread_id=?", (thread,))) == (blocked_role == "formula")
        assert one("SELECT * FROM profile_suggestions WHERE run_id=?", (run_id,)) is None
        assert client.get(f"/api/profiles/{user_id}", headers=headers).json()["allergies"] == ""
        # A canceled partial checkpoint cannot affect the next turn.
        monkeypatch.setattr(workflow, "MODEL_MODE", "mock")
        monkeypatch.setattr(model, "MODEL_MODE", "mock")
        next_turn = client.post("/api/chat", headers=headers, json={"thread_id": thread, "message": "你好"}).json()
        assert next_turn["intent_type"] == "chat"


def test_completed_result_is_authoritative_and_cancel_is_noop():
    with TestClient(app) as client:
        token, _ = register(client, "final_" + uuid4().hex[:8])
        headers = auth(token)
        with client.stream("POST", "/api/chat?stream=true", headers=headers, json={"message": "我最近失眠"}) as response:
            events = [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")]
        final = events[-1]
        assert final["done"] and final["message"]["content"] == final["response"]
        assert final["type"] == "answer.final"
        assert final["payload"]["response"] == final["response"]
        assert client.post(f'/api/runs/{final["run_id"]}/cancel', headers=headers).json()["status"] == "completed"
        saved = client.get(f'/api/threads/{final["thread_id"]}/messages', headers=headers).json()
        assert saved[-1]["trace"] == final["trace"]
        assert all("elapsed_ms" in event for event in final["trace"]["events"] if event["status"] == "done")


def test_background_answer_commits_after_browser_disconnect(monkeypatch):
    async def exercise(token, thread, run_id):
        started, release = asyncio.Event(), asyncio.Event()

        async def flow(*args):
            yield {"type": "stage", "stage": "inquiry", "label": "问诊", "status": "start"}
            started.set()
            await release.wait()
            yield {"type": "stage", "stage": "inquiry", "label": "问诊", "status": "done"}
            yield {"type": "result", "data": {"intent_type": "chat", "response": "后台完成的结果"}}

        monkeypatch.setattr(runs, "run_flow", flow)
        incoming = asyncio.Queue()
        incoming.put_nowait({"type": "http.request", "body": json.dumps({
            "run_id": run_id, "thread_id": thread, "message": "你好", "background": True,
        }).encode(), "more_body": False})

        async def receive():
            return await incoming.get()

        async def send(message):
            pass

        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
                 "http_version": "1.1", "method": "POST", "scheme": "http", "path": "/api/chat",
                 "raw_path": b"/api/chat", "query_string": b"stream=true", "root_path": "",
                 "server": ("test", 80), "client": ("test", 1234),
                 "headers": [(b"authorization", ("Bearer " + token).encode()), (b"content-type", b"application/json")]}
        response_task = asyncio.create_task(app(scope, receive, send))
        await asyncio.wait_for(started.wait(), 5)
        run = runs.active[run_id]
        incoming.put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(response_task, 5)
        assert not run.context.cancelled
        release.set()
        await asyncio.wait_for(run.task, 5)
        assert one("SELECT status FROM chat_runs WHERE id=?", (run_id,))["status"] == "completed"
        assert one("SELECT content FROM messages WHERE thread_id=? AND role='assistant'", (thread,))["content"] == "后台完成的结果"
        assert one("SELECT type FROM run_events WHERE run_id=? ORDER BY sequence DESC LIMIT 1", (run_id,))["type"] == "answer.final"
        assert run.deadline_task.done()

    with TestClient(app) as client:
        token, _ = register(client, "background_" + uuid4().hex[:8])
        thread = client.post("/api/threads", headers=auth(token), json={}).json()["id"]
        asyncio.run(exercise(token, thread, str(uuid4())))


@pytest.mark.parametrize("asgi_version", ["2.3", "2.4"])
@pytest.mark.parametrize("background", [False, True])
def test_disconnect_cancels_legacy_requests_but_background_runs_continue(monkeypatch, asgi_version, background):
    async def exercise(token, thread_id, run_id):
        started, closed = asyncio.Event(), asyncio.Event()
        class SlowBody(httpx.AsyncByteStream):
            async def __aiter__(self):
                started.set()
                await asyncio.sleep(60)
                yield b"{}"
            async def aclose(self):
                closed.set()
        configure(monkeypatch, lambda request: httpx.Response(200, stream=SlowBody()))
        monkeypatch.setattr(workflow, "MODEL_MODE", "openai_compatible")
        incoming = asyncio.Queue()
        incoming.put_nowait({"type": "http.request", "body": json.dumps({
            "run_id": run_id, "thread_id": thread_id, "message": "我最近失眠三天，白天疲劳", "background": background,
        }).encode(), "more_body": False})
        sent = []
        async def receive():
            return await incoming.get()
        async def send(message):
            sent.append(message)
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": asgi_version},
                 "http_version": "1.1", "method": "POST", "scheme": "http",
                 "path": "/api/chat", "raw_path": b"/api/chat", "query_string": b"stream=true",
                 "root_path": "", "server": ("test", 80), "client": ("test", 1234),
                 "headers": [(b"authorization", ("Bearer " + token).encode()), (b"content-type", b"application/json")]}
        task = asyncio.create_task(app(scope, receive, send))
        await asyncio.wait_for(started.wait(), 5)
        incoming.put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(task, 5)
        if background:
            assert one("SELECT status FROM chat_runs WHERE id=?", (run_id,))["status"] == "running"
            # Detached work is bounded by the same server timer even with no browser left.
            await runs.expire(runs.active[run_id], 0.01)
        await asyncio.wait_for(closed.wait(), 5)
        # The worker finalizer is retained independently of the disconnected response.
        for _ in range(30):
            if one("SELECT status FROM chat_runs WHERE id=?", (run_id,))["status"] == "cancelled":
                break
            await asyncio.sleep(0.05)
        assert one("SELECT status FROM chat_runs WHERE id=?", (run_id,))["status"] == "cancelled"
        trace = json.loads(one("SELECT telemetry FROM chat_runs WHERE id=?", (run_id,))["telemetry"])
        assert trace["cancel_reason"] == ("timeout" if background else "client_disconnect")
        assert one("SELECT summary FROM profile_memories WHERE thread_id=?", (thread_id,)) is None
        assert not any(b'"token"' in message.get("body", b"") for message in sent)
    with TestClient(app) as client:
        token, _ = register(client, "disconnect_" + uuid4().hex[:8])
        thread = client.post("/api/threads", headers=auth(token), json={"mode": "fixed"}).json()["id"]
        asyncio.run(exercise(token, thread, str(uuid4())))
        history = client.get(f"/api/threads/{thread}/messages", headers=auth(token)).json()
        assert history[-1]["intent_type"] == "cancelled"


def test_model_cannot_relax_rule_and_bad_plan_never_appears(monkeypatch):
    async def handler(request):
        role = json.loads(request.content)["model"]
        if role == "safety_preflight":
            return output('{"decision":"allow","risk_categories":[],"reason":"stub","required_questions":[]}')
        if role == "formula":
            return output('{"name":"rejected-secret-plan","herbs":"甘草"}')
        return output("资料不足，不作确诊。")
    configure(monkeypatch, handler)
    monkeypatch.setattr(workflow, "MODEL_MODE", "openai_compatible")
    for role in model.ROLES:
        monkeypatch.setenv("QIWEN_MODEL_" + role.upper(), role)
    with TestClient(app) as client:
        token, _ = register(client, "invalid_" + uuid4().hex[:8])
        pregnancy = client.post("/api/chat", headers=auth(token), json={"message": "怀孕期间失眠三天"}).json()
        assert pregnancy["trace"]["preflight"]["decision"] == "clarify"
        assert not any(event["stage"] == "formula" for event in pregnancy["trace"]["events"])
        failed = client.post("/api/chat", headers=auth(token), json={"message": "我最近失眠三天，白天疲劳"})
        assert failed.status_code == 200
        body = failed.json()
        # A structurally invalid plan never reaches the user; the turn still
        # publishes the three restricted perspectives with safety statements.
        for title in ("## 辨证结果", "## 方剂知识对照", "## 本草核对", "## 安全说明"):
            assert title in body["response"]
        assert "rejected-secret-plan" not in body["response"]
        assert body["verification"]["release_status"] == "limited"
        thread = client.get("/api/threads", headers=auth(token)).json()[0]["id"]
        saved = client.get(f"/api/threads/{thread}/messages", headers=auth(token)).json()[-1]
        assert saved["intent_type"] != "failed"
        assert "rejected-secret-plan" not in saved["content"]
        failed_run = one("SELECT id FROM chat_runs WHERE thread_id=? ORDER BY created_at DESC LIMIT 1", (thread,))["id"]
        assert private_trace(failed_run)["model_calls"][-1]["status"] == "failed"


def test_cancel_before_summary_commit_preserves_previous_episode(monkeypatch):
    from app import runs
    entered = threading.Event()
    async def wait_before_write(state):
        entered.set()
        await asyncio.sleep(60)
        return {"context_summary": "must never be committed"}
    with TestClient(app) as client, ThreadPoolExecutor() as executor:
        token, _ = register(client, "memory_" + uuid4().hex[:8])
        headers = auth(token)
        prior = client.post("/api/chat", headers=headers,
                            json={"message": "我最近失眠三天，白天疲劳，不用查古籍"}).json()
        thread = prior["thread_id"]
        summary = one("SELECT summary,version FROM consultation_episodes WHERE thread_id=? ORDER BY updated_at DESC LIMIT 1", (thread,))
        symptom_state = one("SELECT state,version FROM thread_safety_state WHERE thread_id=?", (thread,))
        monkeypatch.setattr(workflow, "episode_write", wait_before_write)
        run_id = str(uuid4())
        future = executor.submit(client.post, "/api/chat", headers=headers,
                                 json={"run_id": run_id, "thread_id": thread,
                                       "message": "失眠仍持续三天，白天疲劳，不用查古籍"})
        assert entered.wait(15)
        client.post(f"/api/runs/{run_id}/cancel", headers=headers).raise_for_status()
        assert future.result(timeout=5).json()["cancelled"]
        assert one("SELECT summary,version FROM consultation_episodes WHERE thread_id=? ORDER BY updated_at DESC LIMIT 1", (thread,)) == summary
        assert not one("SELECT * FROM profile_memories WHERE thread_id=?", (thread,))
        current_state = one("SELECT state,version FROM thread_safety_state WHERE thread_id=?", (thread,))
        assert current_state["version"] >= symptom_state["version"]
        assert "失眠" in current_state["state"]
        assert not one("SELECT * FROM conversation_summary_tasks WHERE trigger_run_id=?", (run_id,))
        assert run_id not in runs.active


def test_restart_recovers_interrupted_run():
    from app.db import connection, now
    with TestClient(app) as client:
        token, user_id = register(client, "restart_" + uuid4().hex[:8])
        thread = client.post("/api/threads", headers=auth(token), json={"mode": "fixed"}).json()["id"]
    run_id = str(uuid4())
    with connection() as db:
        db.execute("INSERT INTO chat_runs(id,thread_id,user_id,status,telemetry,created_at,updated_at) VALUES(?,?,?,'running',?,?,?)",
                   (run_id, thread, user_id, json.dumps({"model_calls": [{"role": "formula", "status": "running"}]}), now(), now()))
    with TestClient(app) as client:
        recovered = client.get(f"/api/runs/{run_id}", headers=auth(token)).json()
        assert recovered["status"] == "cancelled"
        assert "model_calls" not in recovered["telemetry"]
        assert private_trace(run_id)["model_calls"][0]["status"] == "cancelled"
        assert client.get(f"/api/threads/{thread}/messages", headers=auth(token)).json()[-1]["intent_type"] == "cancelled"


@pytest.mark.parametrize("protocol", ["native", "json"])
def test_successful_provider_pipeline_persists_role_node_usage(monkeypatch, protocol):
    received = []
    def native_reply(request):
        payload = json.loads(request.content)
        role = payload["model"]
        received.append(role)
        if role == "reviewer":
            from app.consultation.contracts import ReviewPackage
            package = ReviewPackage.model_validate_json(one("SELECT package_json FROM review_packages ORDER BY rowid DESC LIMIT 1")["package_json"])
            if not any(message.get("role") == "tool" for message in payload["messages"]):
                refs = [{"artifact_id": a.artifact_id, "revision": a.revision, "payload_sha256": a.payload_sha256} for a in package.artifacts]
                return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [{"id": "read-all", "type": "function", "function": {
                    "name": "read_review_artifact", "arguments": json.dumps({"artifact_refs": refs})}}]}}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 3}})
            value = {"verdict": "pass", "summary": "合成验收报告。", "criteria": [
                {"criterion": criterion, "status": "passed", "finding_indexes": [], "explanation": "合成测试预设。"} for criterion in package.required_criteria],
                "findings": [], "resolved_finding_ids": [], "resolution_evidence": [], "question_proposals": []}
            return output(json.dumps(value), {"prompt_tokens": 12, "completion_tokens": 3})
        replies = {
            "safety_preflight": {"decision": "allow", "risk_categories": [], "reason": "stub", "required_questions": []},
            "formula": {"name": "酸枣仁汤", "herbs": []},
            "reviewer": {"approved": True, "reason": "stub"},
        }
        from app.prescription import structured_herb
        replies["formula"]["herbs"] = [structured_herb(name) for name in ["酸枣仁", "茯苓", "知母", "川芎", "甘草"]]
        if role == "formula" and "selected_name" in payload["messages"][0]["content"]:
            return output(json.dumps({"selected_name": "酸枣仁汤", "information_gap": "optional",
                                      "rationale": "依据已知失眠疲劳比较来源方剂，个人适用性待复核。", "safety_notes": []}),
                          {"prompt_tokens": 12, "completion_tokens": 3})
        if role == "bianzheng":
            if payload.get("tools") and not any(message.get("role") == "tool" for message in payload["messages"]):
                return httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [{
                    "id": "classic-call", "type": "function", "function": {
                        "name": "search_classics", "arguments": '{"query":"失眠"}'}}
                ]}}], "usage": {"prompt_tokens": 12, "completion_tokens": 3}})
            content = json.dumps({"status": "completed", "information_gap": "none", "conclusion": "失眠和白天疲劳提示需区分睡眠相关的虚实与气血情况，仅作初步分析。",
                                  "evidence_ids": [], "uncertainties": ["缺少面诊"], "question": ""})
        elif role == "formula":
            content = json.dumps({"status": "completed", "information_gap": "none", "plan": replies["formula"],
                                  "evidence_ids": [], "uncertainties": ["剂量需复核"], "question": ""})
        elif role == "herb":
            content = json.dumps({"status": "approved", "information_gap": "none", "problems": [], "required_actions": [],
                                  "evidence_ids": [], "question": ""})
        else:
            content = json.dumps(replies[role]) if role in replies else "资料不足，不作确诊。"
        return output(content, {"prompt_tokens": 12, "completion_tokens": 3})
    def handler(request):
        payload = json.loads(request.content)
        system = payload["messages"][0]["content"]
        if payload["model"] == "query_rewrite":
            received.append("query_rewrite")
            if "evidence_requirements" in system:
                source = json.loads(payload["messages"][-1]["content"])
                return output(json.dumps({"tasks": source["baseline_plan"]}), {"prompt_tokens": 12, "completion_tokens": 3})
            return output(json.dumps({"strategy": "hybrid", "queries": ["失眠"], "missing_requirements": []}), {"prompt_tokens": 12, "completion_tokens": 3})
        structured = protocol == "json" and ("当前使用 JSON 工具决策协议" in system or "每轮仅返回JSON" in system)
        if not structured:
            return native_reply(request)
        # Serve the same synthetic specialist decisions through the JSON wire protocol.
        from types import SimpleNamespace
        if payload["model"] == "reviewer":
            if "tool:\n" in payload["messages"][-1]["content"]:
                payload["messages"].append({"role": "tool", "content": "synthetic observation"})
        else:
            payload["messages"] = [payload["messages"][0], *json.loads(payload["messages"][-1]["content"])["conversation"]]
        payload["tools"] = [{}]
        reply = native_reply(SimpleNamespace(content=json.dumps(payload).encode()))
        body = json.loads(reply.content)
        message = body["choices"][0]["message"]
        if message.get("tool_calls"):
            call = message["tool_calls"][0]["function"]
            value = {"tool": call["name"], "arguments": json.loads(call["arguments"]), "final": None}
        else:
            value = {"final": json.loads(message["content"])}
        return output(json.dumps(value), body["usage"])
    configure(monkeypatch, handler)
    monkeypatch.setattr(model, "TOOL_PROTOCOL", protocol)
    monkeypatch.setenv("QIWEN_MODEL_REVIEWER_CONTEXT_LIMIT", "65536")
    from app import local_ranking
    monkeypatch.setenv("QIWEN_RAG_RERANK_MODE", "cross_encoder")
    monkeypatch.setattr(local_ranking, "score_logits", lambda query, texts, *args: [2.0] * len(texts))
    monkeypatch.setattr(local_ranking, "candidate_embeddings", lambda rows, *args: [[1.0, 0.0] for _ in rows])
    monkeypatch.setattr(workflow, "MODEL_MODE", "openai_compatible")
    for role in model.ROLES:
        monkeypatch.setenv("QIWEN_MODEL_" + role.upper(), role)
    with TestClient(app) as client:
        token, _ = register(client, "usage_" + uuid4().hex[:8])
        headers = auth(token)
        result = client.post("/api/chat", headers=headers, json={"message": "我最近失眠三天，白天疲劳", "mode": "multi"})
        assert result.status_code == 200, (result.text, one("SELECT payload_json FROM conversation_diagnostics WHERE kind='run_failure' ORDER BY created_at DESC,rowid DESC LIMIT 1"))
        data = result.json()
        assert "model_calls" not in data["trace"]
        internal = private_trace(data["run_id"])
        calls = internal["model_calls"]
        assert {call["role"] for call in calls} == {"safety_preflight", "query_rewrite", "cross_encoder", "bianzheng", "formula", "herb", "reviewer"}
        assert "orchestrator" not in received and received.count("reviewer") == 2
        assert all(sum(c["role"] == role and c.get("kind") == "structured_tool_decision" for c in calls) == 1
                   for role in ("bianzheng", "formula", "herb"))
        assert sum(call["input_tokens"] or 0 for call in calls) == 12 * len(received)
        assert sum(call["output_tokens"] or 0 for call in calls) == 3 * len(received)
        assert internal["classics_retrieval"]["final"]["rerank"]["status"] == "success"
        assert all(call["node"] and call["status"] == "success" for call in calls), [{k: c.get(k) for k in ("role", "node", "status", "validation")} for c in calls]
        saved = client.get(f'/api/threads/{data["thread_id"]}/messages', headers=headers).json()[-1]
        assert "model_calls" not in saved["trace"]
