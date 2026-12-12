"""Actual checkpoint restart and epoch-fence regression, no model network."""
import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import main, model, runs
from app.agents import multi
from app.db import one, all_rows
from test_api import register, auth


def test_interrupted_read_only_stage_resumes_once_and_fences_old_owner(monkeypatch):
    entered = threading.Event()
    original = multi.formula_agent
    async def wait_at_formula(state):
        entered.set()
        await asyncio.sleep(60)
        return await original(state)
    monkeypatch.setattr(multi, "formula_agent", wait_at_formula)
    with TestClient(main.app) as client, ThreadPoolExecutor() as pool:
        token, _ = register(client, "restart_"+uuid4().hex[:8])
        headers = auth(token)
        run_id = uuid4().hex
        future = pool.submit(client.post, "/api/chat", headers=headers, json={"run_id": run_id, "message": "失眠三天，白天疲劳，不用查古籍"})
        assert entered.wait(20)
        old_context = runs.active[run_id].context
        async def interrupt():
            await runs.cancel(run_id, reason="service_shutdown")
        client.portal.call(interrupt)
        future.result(timeout=10)
        row = one("SELECT thread_id,status,execution_epoch FROM chat_runs WHERE id=?", (run_id,))
        assert row["status"] == "interrupted"
    monkeypatch.setattr(multi, "formula_agent", original)
    with TestClient(main.app) as client:
        end = time.monotonic()+30
        while time.monotonic() < end:
            restored = client.get(f"/api/runs/{run_id}", headers=headers).json()
            if restored["status"] not in {"running", "interrupted", "cancelling"}:
                break
            time.sleep(.05)
        assert restored["status"] == "completed", one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='run_failure'", (run_id,))
        assert one("SELECT recovery_count FROM chat_runs WHERE id=?", (run_id,))["recovery_count"] == 1
        messages = all_rows("SELECT role FROM messages WHERE thread_id=?", (row["thread_id"],))
        assert messages.count({"role": "user"}) == messages.count({"role": "assistant"}) == 1
        assert len(all_rows("SELECT task_id FROM consultation_tasks WHERE run_id=? AND expert='bianzheng'", (run_id,))) == 1
        old_context.cancelled = False
        with pytest.raises(asyncio.CancelledError):
            old_context.check()


def test_explicit_cancellation_is_never_auto_resumed(monkeypatch):
    entered = threading.Event()
    async def wait_at_formula(state):
        entered.set()
        await asyncio.sleep(60)
    monkeypatch.setattr(multi, "formula_agent", wait_at_formula)
    with TestClient(main.app) as client, ThreadPoolExecutor() as pool:
        token, _ = register(client, "cancel_"+uuid4().hex[:8])
        headers = auth(token)
        run_id = uuid4().hex
        future = pool.submit(client.post, "/api/chat", headers=headers, json={"run_id": run_id, "message": "失眠三天，白天疲劳，不用查古籍"})
        assert entered.wait(20)
        assert client.post(f"/api/runs/{run_id}/cancel", headers=headers).json()["status"] == "cancelled"
        future.result(timeout=10)
    with TestClient(main.app) as client:
        assert client.get(f"/api/runs/{run_id}", headers=headers).json()["status"] == "cancelled"
        assert one("SELECT recovery_count FROM chat_runs WHERE id=?", (run_id,))["recovery_count"] == 0


@pytest.mark.parametrize("phase", ["pre_safety", "inquiry"])
def test_restart_reconciles_input_commit_before_checkpoint(monkeypatch, phase):
    from app import conversation_store
    original = conversation_store.commit_input
    interrupted = False
    def commit_then_interrupt(state):
        nonlocal interrupted
        result = original(state)
        if not interrupted and model.current_node.get() == phase:
            interrupted = True
            run = runs.active[state["run_id"]]
            run.cancel_reason = "service_shutdown"
            run.context.cancelled = True
            run.task.cancel()
            raise asyncio.CancelledError
        return result
    monkeypatch.setattr(conversation_store, "commit_input", commit_then_interrupt)
    with TestClient(main.app) as client:
        token, _ = register(client, "commit_restart_"+uuid4().hex[:8])
        headers = auth(token)
        run_id = uuid4().hex
        client.post("/api/chat", headers=headers, json={"run_id": run_id, "message": "失眠三天，白天疲劳，不用查古籍"})
        assert interrupted and one("SELECT status FROM chat_runs WHERE id=?", (run_id,))["status"] == "interrupted", one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='run_failure'", (run_id,))
    monkeypatch.setattr(conversation_store, "commit_input", original)
    with TestClient(main.app) as client:
        end = time.monotonic()+30
        while time.monotonic() < end:
            status = client.get(f"/api/runs/{run_id}", headers=headers).json()["status"]
            if status not in {"running", "interrupted"}:
                break
            time.sleep(.05)
        assert status == "completed", one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='run_failure'", (run_id,))
        thread_id = one("SELECT thread_id FROM chat_runs WHERE id=?", (run_id,))["thread_id"]
        assert len(all_rows("SELECT id FROM messages WHERE thread_id=? AND role='user'", (thread_id,))) == 1
        assert len(all_rows("SELECT id FROM messages WHERE thread_id=? AND role='assistant'", (thread_id,))) == 1
