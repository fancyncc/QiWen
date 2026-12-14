"""Conversation invariants with isolated data and synthetic inputs only."""
import asyncio
import copy
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import main
from app import conversation_summary as summaries
from app.conversation_store import append_facts, history, snapshot
from app.db import connection, one, all_rows, now


@pytest.fixture
def account(monkeypatch):
    async def idle(stop):
        await stop.wait()
    monkeypatch.setattr(summaries, "worker", idle)
    with TestClient(main.app) as client:
        user = client.post("/api/register", json={"username": "context_"+uuid4().hex[:10], "password": "synthetic-password"}).json()
        headers = {"Authorization": "Bearer "+user["access_token"]}
        yield client, headers, user["user"]["id"]


def chat(account, query="失眠三天，白天疲劳，不用查古籍", thread_id=None):
    client, headers, _ = account
    result = client.post("/api/chat", headers=headers, json={"message": query, **({"thread_id": thread_id} if thread_id else {})})
    assert result.status_code == 200, result.json().get("error")
    return result.json()


def summary_context(account, thread_id):
    return {"user_id": account[2], "thread_id": thread_id, "identity_mode": "clinical", "safety_state": {"subject": "self"}}


def test_default_self_and_immutable_sources(account):
    value = chat(account)
    saved = one("SELECT state FROM thread_safety_state WHERE thread_id=?", (value["thread_id"],))
    state = json.loads(saved["state"])
    assert state["subject"] == "self" and state["subject_confirmed"]
    versions = history(account[2], value["thread_id"])
    from app.context_recovery import recover_history
    first = recover_history(account[2], value["thread_id"], "self", "第一次怎么描述失眠")
    assert first and all(r["details"] in "失眠三天，白天疲劳，不用查古籍" for r in first)
    assert not recover_history(account[2], value["thread_id"], "other:父亲", "之前说过什么")
    with pytest.raises(PermissionError):
        recover_history("unauthorized", value["thread_id"], "self", "之前说过什么")
    from app.context_recovery import recent_messages
    active = {**summary_context(account, value["thread_id"]), "identity_previous": state,
              "episode_id": state["episodes"]["self"]["id"], "source_message_id": one(
                  "SELECT id FROM messages WHERE thread_id=? AND role='assistant'", (value["thread_id"],))["id"]}
    assert [row["role"] for row in recent_messages(active, 8)] == ["user"]
    assert not recent_messages({**active, "episode_id": "other"}, 8)
    assert not recent_messages({**active, "safety_state": {"subject": "other:母亲"}}, 8)
    assert versions and all(v["source_message_id"] for v in versions)
    assert len({v["fact_version_id"] for v in versions}) == len(versions)
    assert all_rows("SELECT message_seq FROM messages WHERE thread_id=? ORDER BY message_seq", (value["thread_id"],)) == [{"message_seq": 1}, {"message_seq": 2}]


def test_mixed_actions_and_knowledge_do_not_erase_clinical_input(account):
    value = chat(account, "本人失眠三天，白天疲劳。另外湿热质是什么意思？不用查古籍")
    row = one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='entry_plan'", (value["run_id"],))
    actions = json.loads(row["payload_json"])["understanding"]["dialogue_acts"]
    assert "ASK_KNOWLEDGE" in {a["type"] for a in actions}
    saved = json.loads(one("SELECT state FROM thread_safety_state WHERE thread_id=?", (value["thread_id"],))["state"])
    assert any(f["symptom"] == "失眠" for f in saved["symptom_facts"])
    assert not any(f["symptom"] == "湿热质" for f in saved["symptom_facts"])


def test_rejected_output_preserves_user_input_and_diagnostic(account, monkeypatch):
    from app.agents import multi
    async def invalid(_):
        return {"diagnosis": "synthetic", "agent_artifacts": {"bianzheng": {"conclusion": "synthetic", "information_gap": "none", "evidence_ids": ["not-a-source"]}}}
    monkeypatch.setattr(multi, "bianzheng_agent", invalid)
    client, headers, user = account
    run_id = str(uuid4())
    response = client.post("/api/chat", headers=headers, json={"run_id": run_id, "message": "本人失眠三天，白天疲劳，不用查古籍"})
    assert response.status_code == 503
    run = one("SELECT thread_id,status FROM chat_runs WHERE id=?", (run_id,))
    assert run["status"] == "failed"
    assert history(user, run["thread_id"])
    rejected = json.loads(one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='rejected_artifact'", (run_id,))["payload_json"])
    assert rejected["artifact"]["evidence_ids"] == ["not-a-source"]
    assert not all_rows("SELECT * FROM conversation_summary_tasks WHERE trigger_run_id=?", (run_id,))


def test_summary_publish_disabled_then_enabled(account, monkeypatch):
    value = chat(account)
    assert summaries.context_items(summary_context(account, value["thread_id"])) == []
    monkeypatch.setenv("QIWEN_SUMMARY_ENABLED", "true")
    with connection() as db:
        summaries.schedule(db, value["run_id"], value["thread_id"], account[2], force=True)
        summaries.schedule(db, value["run_id"], value["thread_id"], account[2], force=True)
    assert len(all_rows("SELECT task_id FROM conversation_summary_tasks WHERE thread_id=?", (value["thread_id"],))) == 1
    assert asyncio.run(summaries.process_one())
    task = one("SELECT status,error_code FROM conversation_summary_tasks WHERE thread_id=?", (value["thread_id"],))
    assert task["status"] == "completed", task
    items = summaries.context_items(summary_context(account, value["thread_id"]))
    assert items and items[0]["source_message_ids"]
    revision = one("SELECT covered_through_message_seq FROM conversation_summary_revisions WHERE thread_id=?", (value["thread_id"],))
    assert revision["covered_through_message_seq"] == 2


def test_fact_correction_invalidates_summary_synchronously(account, monkeypatch):
    value = chat(account)
    thread = value["thread_id"]
    monkeypatch.setenv("QIWEN_SUMMARY_ENABLED", "true")
    with connection() as db:
        summaries.schedule(db, value["run_id"], thread, account[2], force=True)
    asyncio.run(summaries.process_one())
    assert summaries.context_items(summary_context(account, thread))
    state = json.loads(one("SELECT state FROM thread_safety_state WHERE thread_id=?", (thread,))["state"])
    old = next(f for f in state["symptom_facts"] if f["symptom"] == "失眠")
    changed = copy.deepcopy(old)
    changed.update(id=str(uuid4()), duration_text="五天", correction=True)
    message_id = str(uuid4())
    changed["source"].update(message_id=message_id, quote="更正为五天")
    with connection() as db:
        db.execute("INSERT INTO messages(id,thread_id,role,content,created_at) VALUES(?,?,'user','更正为五天',?)", (message_id, thread, now()))
        append_facts(db, {"thread_id": thread, "episode_id": old.get("episode_id", ""), "symptom_facts": [changed], "safety_state": {"facts": []}})
    assert summaries.context_items(summary_context(account, thread)) == []
    assert len(history(account[2], thread, old["fact_id"])) == 2


def test_summary_stale_task_never_advances_watermark(account, monkeypatch):
    value = chat(account)
    monkeypatch.setenv("QIWEN_SUMMARY_ENABLED", "true")
    with connection() as db:
        summaries.schedule(db, value["run_id"], value["thread_id"], account[2], force=True)
    task = summaries.claim()
    data = summaries.load_input(task)
    changes = asyncio.run(summaries.generate(data))
    with connection() as db:
        db.execute("UPDATE conversation_summary_tasks SET owner='new-owner' WHERE task_id=?", (task["task_id"],))
    with pytest.raises(summaries.StaleSummary):
        summaries.publish(task, data, changes)
    assert not one("SELECT revision_id FROM conversation_summary_revisions WHERE thread_id=?", (value["thread_id"],))


def test_summary_and_history_are_thread_scoped_and_delete_cascades(account, monkeypatch):
    value = chat(account)
    monkeypatch.setenv("QIWEN_SUMMARY_ENABLED", "true")
    with connection() as db:
        summaries.schedule(db, value["run_id"], value["thread_id"], account[2], force=True)
    asyncio.run(summaries.process_one())
    other = account[0].post("/api/threads", headers=account[1], json={}).json()["id"]
    assert summaries.context_items({"user_id": account[2], "thread_id": other}) == []
    assert history(account[2], other) == []
    assert summaries.context_items({"user_id": "another-user", "thread_id": value["thread_id"]}) == []
    assert account[0].delete("/api/threads/"+value["thread_id"], headers=account[1]).status_code == 204
    assert not all_rows("SELECT * FROM conversation_summary_items WHERE thread_id=?", (value["thread_id"],))
    assert not all_rows("SELECT * FROM conversation_fact_versions WHERE thread_id=?", (value["thread_id"],))


def test_profile_versions_keep_manual_changes_without_chat_expansion(account):
    client, headers, user = account
    before = client.get(f"/api/profiles/{user}", headers=headers).json()
    assert before["profile_version_no"] == 1
    saved = client.patch(f"/api/profiles/{user}", headers=headers, json={"family_history": "合成家族史", "history": "合成疾病史", "revision": before["safety_revision"]})
    assert saved.status_code == 200
    versions = client.get(f"/api/profiles/{user}/versions", headers=headers).json()
    assert len(versions) == 2
    assert versions[0]["reported_profile"]["family_history"] == "合成家族史"
    assert versions[1]["reported_profile"]["family_history"] == ""
    assert all("source_message" not in json.dumps(v) for v in versions)
    stale = client.patch(f"/api/profiles/{user}", headers=headers, json={"history": "旧任务写入", "revision": before["safety_revision"]})
    assert stale.status_code == 409


def test_diagnostics_require_role_and_owner_scope(account):
    client, headers, user = account
    value = chat(account)
    endpoint = f"/api/ops/runs/{value['run_id']}/diagnostics"
    assert client.get(endpoint, headers=headers).status_code == 403
    public = client.get(f"/api/runs/{value['run_id']}", headers=headers).json()
    assert "agents" not in public["telemetry"] and "model_calls" not in public["telemetry"]
    with connection() as db:
        db.execute("INSERT INTO user_permissions VALUES(?,'runs:debug')", (user,))
    response = client.get(endpoint, headers=headers)
    assert response.status_code == 200
    kinds = {r["kind"] for r in response.json()["records"]}
    assert {"entry_plan", "tool_contract_snapshot", "submitted_artifact"} <= kinds
    assert {r["result"] for r in all_rows("SELECT result FROM diagnostic_access_audit WHERE run_id=?", (value["run_id"],))} == {"denied", "allowed"}
