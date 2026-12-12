"""Durable scope and publication invariants with synthetic data only."""
import asyncio
import copy
import json
from uuid import uuid4

import pytest

from app import model
from app.conversation_store import digest, history
from app.db import connection, one, all_rows, now
from app import profile_versions
from app.evidence_planning import requirement, reserve, coverage
from app.consultation_followup import convergence_reason
from test_conversation_context import account, chat


def test_attachment_binding_rejects_same_account_cross_chat_and_deletes_file(account):
    client, headers, _ = account
    uploaded = client.post("/api/upload", headers=headers, files={"file": ("synthetic.txt", "合成附件原文".encode(), "text/plain")})
    assert uploaded.status_code == 201
    file_id = uploaded.json()["id"]
    first = client.post("/api/chat", headers=headers, json={"message": "你好", "files": [file_id]})
    assert first.status_code == 200
    thread = first.json()["thread_id"]
    other = chat(account, "你好")["thread_id"]
    bound = client.post("/api/upload", headers=headers, data={"thread_id": thread}, files={"file": ("bound-before-use.txt", b"synthetic", "text/plain")}).json()["id"]
    assert client.post("/api/chat", headers=headers, json={"message": "解释附件", "thread_id": other, "files": [bound]}).status_code == 409
    denied = client.post("/api/chat", headers=headers, json={"message": "解释附件", "thread_id": other, "files": [file_id]})
    assert denied.status_code == 409
    assert client.get("/api/uploads", headers=headers, params={"thread_id": other}).json() == []
    assert client.delete(f"/api/threads/{thread}", headers=headers).status_code == 204
    assert not one("SELECT 1 FROM uploads WHERE id=?", (file_id,))
    assert not one("SELECT 1 FROM uploads WHERE id=?", (bound,))


def test_evidence_need_rounds_survive_new_invocation_and_query_ids(account):
    result = chat(account)
    state = {"run_id": result["run_id"], "message": "失眠", "identity_mode": "clinical"}
    need = requirement(state, "不同措辞")
    plan = {"evidence_requirement": need.model_dump()}
    for _ in range(3):
        assert reserve(model.InvocationContext(run_id=result["run_id"]), plan)
    assert not reserve(model.InvocationContext(run_id=result["run_id"]), plan)
    assert len(all_rows("SELECT * FROM conversation_evidence_rounds WHERE run_id=?", (result["run_id"],))) == 3


def test_compare_coverage_does_not_substitute_one_object_for_another():
    state = {"run_id": "synthetic", "message": "阴虚与阳虚的区别", "identity_mode": "knowledge"}
    need = requirement(state)
    assert need.required_objects == ["阴虚", "阳虚"]
    _, report = coverage([{"id": "one", "body": "阴虚的合成说明。", "chapter": "测试"}],
                         {"evidence_requirement": need.model_dump(), "lexical_terms": ["阴虚"]})
    assert report["missing_objects"] == ["阳虚"] and not report["covered"]


def test_safety_wording_cannot_bypass_shared_inquiry_budget(account):
    value = chat(account)
    with connection() as db:
        for index in range(2):
            run = str(uuid4())
            db.execute("INSERT INTO chat_runs(id,thread_id,user_id,status,created_at,updated_at) VALUES(?,?,?,'completed',?,?)",
                       (run, value["thread_id"], account[2], now(), now()))
            db.execute("INSERT INTO conversation_inquiry_rounds VALUES(?,?,?,?)", (run, value["thread_id"], '[]', now()))
    reason = convergence_reason({"thread_id": value["thread_id"], "safety_state": {"subject_confirmed": True}, "preflight": {"decision": "allow"}}, {"status": "need_user_input", "information_gap": "mandatory", "question": "请再次提供年龄和过敏史？"})
    assert "预算已用尽" in reason


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_profile_proposal_requires_review_hash_and_cas(account, decision):
    value = chat(account)
    versions = history(account[2], value["thread_id"])
    with connection() as db:
        base = profile_versions.current(db, account[2])
    proposal = {"proposal_id": uuid4().hex, "user_id": account[2], "base_profile_version_id": base["profile_version_id"],
        "constitution_assessments": [{"label": "气虚质", "assessment_method": "conversation_analysis", "assessment_status": "provisional",
                                      "basis_fact_ids": [versions[0]["legacy_id"]], "uncertainties": ["合成测试，未经临床验证"]}],
        "source_fact_version_ids": [versions[0]["fact_version_id"]]}
    proposal["proposal_hash"] = digest(proposal)
    state = {"run_id": value["run_id"], "user_id": account[2], "thread_id": value["thread_id"],
             "safety_state": {"subject": "self"}, "profile_update_proposal": proposal,
             "workflow_state": {"review_attempt": {"model_output": {"verdict": "pass", "profile_proposal_decision": decision,
                                                                    "profile_proposal_hash": proposal["proposal_hash"]}}}}
    bad = copy.deepcopy(state)
    bad["workflow_state"]["review_attempt"]["model_output"].update(profile_proposal_decision="approve", profile_proposal_hash="0"*64)
    with connection() as db, pytest.raises(ValueError, match="mismatch"):
        profile_versions.commit_reviewed(db, bad)
    with connection() as db:
        profile_versions.commit_reviewed(db, state)
        latest = profile_versions.current(db, account[2])
    assert latest["version_no"] == base["version_no"] + int(decision == "approve")
    if decision == "approve":
        with connection() as db, pytest.raises(ValueError, match="changed"):
            profile_versions.commit_reviewed(db, state)


def test_query_understanding_service_failure_keeps_verified_rule_actions(account, monkeypatch):
    from app import main, query_understanding
    body = main.ChatRequest(message="更正为三天。另外湿热质是什么意思？", run_id=uuid4().hex)
    thread, _, _ = main._prepare_chat(body, {"id": account[2]})
    async def unavailable(*args, **kwargs):
        raise model.ModelServiceError({"category": "unavailable"})
    monkeypatch.setattr(model, "MODEL_MODE", "live")
    monkeypatch.setattr(model, "acomplete_json", unavailable)
    result = asyncio.run(query_understanding.understand({"message": body.message, "run_id": body.run_id, "user_id": account[2], "thread_id": thread["id"]}))
    assert {task["type"] for task in result["query_plan"]} == {"CORRECT_FACT", "ASK_KNOWLEDGE"}


def test_stop_before_run_registration_prevents_late_execution(account, monkeypatch):
    from app import runs
    client, headers, _ = account
    run_id = uuid4().hex
    assert client.post(f"/api/runs/{run_id}/stop-intent", headers=headers, json={"reason": "user_stop"}).json()["status"] == "stop_requested"
    async def forbidden(*args):
        raise AssertionError("An explicitly stopped Run must never start its graph")
        yield
    monkeypatch.setattr(runs, "run_flow", forbidden)
    response = client.post("/api/chat", headers=headers, json={"run_id": run_id, "message": "失眠三天，白天疲劳"})
    assert response.status_code == 200 and response.json()["cancelled"]
    assert one("SELECT status FROM chat_runs WHERE id=?", (run_id,))["status"] == "cancelled"
    assert not all_rows("SELECT task_id FROM conversation_summary_tasks WHERE trigger_run_id=?", (run_id,))
    assert not all_rows("SELECT diagnostic_id FROM conversation_diagnostics WHERE run_id=? AND kind='model_input'", (run_id,))
    assert client.get(f"/api/threads/{response.json()['thread_id']}/messages", headers=headers).json()[0]["content"] == "失眠三天，白天疲劳"
