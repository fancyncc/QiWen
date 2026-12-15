"""Regression for split examples, blocked replies and stale questionnaire publication."""
import asyncio
import copy
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import main, preflight, safety_store, symptoms, workflow
from app.agents import multi
from app.agents.runtime import AgentRun
from app.consultation_followup import (answer_readings, inquiry_progress, observation_ledger,
    question_items, repeated_questions, validate_followup)
from app.db import connection, now, one

QUESTIONS = ["平时是否容易怕冷或怕热？", "有无口干、口苦，偏好温热还是凉性饮食？", "近期睡眠质量如何？"]
REPLY = "平时怕冷，有口干口苦、喜欢吃凉性食物，最近睡眠不太好、容易做梦、睡眠质量也不好"
STOOL = "您的大便情况如何？（例如：是否稀溏、不成形，或是正常、便秘？）"


@pytest.mark.parametrize("left,right", [("（", "）"), ("(", ")")])
def test_question_examples_preserve_all_three_logical_questions(left, right):
    first = STOOL.replace("（", left).replace("）", right)
    raw = f"1. {first}\n2. 有无恶心、胸闷或痰多？\n3. 是否怕冷或怕热？"
    expected = [first, "有无恶心、胸闷或痰多？", "是否怕冷或怕热？"]
    assert question_items(raw) == expected
    async def unexpected(_):
        pytest.fail("Well-formed questions must not require model repair")
    artifact = asyncio.run(validate_followup({"safety_state": {"subject": "self"}},
        {"question": raw, "information_gap": "patient", "status": "need_user_input"}, unexpected))
    assert question_items(artifact["question"]) == expected
    assert question_items("）\n。") == []


def scoped_state():
    return {"thread_id": "thread", "episode_id": "episode", "identity_mode": "clinical",
        "safety_state": {"subject": "self", "subject_confirmed": True, "facts": []},
        "inquiry_answers": [{"thread_id": "thread", "episode_id": "episode", "subject": "self",
            "question": "\n".join(QUESTIONS), "answer": REPLY, "answer_message_id": "answer", "stage": "bianzheng"}]}


def test_cold_reply_is_bound_without_inventing_heat_denial_or_diet_conclusion():
    state = scoped_state()
    readings = answer_readings(state)
    cold = next(r for r in readings if r["question"] == QUESTIONS[0])
    assert cold["topics"] == ["cold_intolerance"]
    assert cold["interpretation"] == "用户自述：平时怕冷"
    assert cold["status"] == "reported"
    assert repeated_questions(state, {"questions": QUESTIONS, "information_gap": "patient"}) == ([], QUESTIONS)
    assert repeated_questions(state, {"questions": ["有没有畏寒？"], "information_gap": "patient"})[1]
    other = {**state, "episode_id": "other"}
    assert not answer_readings(other)
    ambiguous = copy.deepcopy(state)
    ambiguous["inquiry_answers"][0]["answer"] = "没有"
    assert not answer_readings(ambiguous)


def test_input_ingestion_is_idempotent_and_keeps_unknown_answers_as_unknown(monkeypatch):
    monkeypatch.setattr(workflow, "attachment_text", lambda _: "")
    state = {**scoped_state(), "message": "不清楚", "source_message_id": "new-answer", "inquiry_answers": [],
             "pending_context": "本人失眠三天", "pending_question": "\n".join(QUESTIONS)}
    update = workflow.ingest_clinical_input(state)
    assert len(update["inquiry_answers"]) == 1
    assert all(r["status"] == "unknown" for r in answer_readings({**state, **update}))
    assert workflow.ingest_clinical_input({**state, **update}) == {}
    assert "乏力" in [f["symptom"] for f in symptoms.extract("浑身无力，头晕，没有胃口")]


@pytest.fixture
def account():
    with TestClient(main.app) as client:
        result = client.post("/api/register", json={"username": "integrity_" + uuid4().hex[:10],
                                                   "password": "synthetic-regression-password"}).json()
        yield client, {"Authorization": "Bearer " + result["access_token"]}, result["user"]["id"]


def post(account, message, thread_id=None):
    client, headers, _ = account
    result = client.post("/api/chat", headers=headers, json={"message": message, **({"thread_id": thread_id} if thread_id else {})})
    assert result.status_code == 200, result.text
    return result.json()


def ask(state):
    artifact = {"status": "need_user_input", "information_gap": "patient", "question": "\n".join(QUESTIONS),
        "conclusion": "合成测试依据已知失眠与疲劳，补充尚未明确的观察。", "uncertainties": [], "evidence_ids": [],
        "followup_reason": "合成测试的必要观察。"}
    return multi.pause_for_answer(state, "bianzheng", artifact, AgentRun(artifact, [], []))


@pytest.mark.parametrize("exit_kind", ["urgent", "clarify"])
def test_gate_preserves_current_answer_and_never_republishes_old_questions(account, monkeypatch, exit_kind):
    async def specialist(state):
        return ask(state)
    monkeypatch.setattr(multi, "bianzheng_agent", specialist)
    first = post(account, "本人失眠三天，白天疲劳")
    tid = first["thread_id"]
    if exit_kind == "urgent":
        reply = "我现在胸痛并且呼吸困难，" + REPLY
        expected = "不要等待在线问答"
    else:
        reply = REPLY
        async def gate(*args, **kwargs):
            return {"decision": "clarify", "risk_categories": ["medication"], "question_keys": ["model_details"],
                    "required_questions": [], "reason": "synthetic required safety detail"}
        monkeypatch.setattr(workflow, "assess", gate)
        expected = "需要先确认安全资料"
    stopped = post(account, reply, tid)
    assert expected in stopped["response"]
    assert QUESTIONS[0] not in stopped["response"]
    assert stopped["intent_type"] == ("safety_advisory" if exit_kind == "clarify" else "safety_rejected")
    assert not any(e["stage"] == "inquiry" for e in stopped["trace"]["events"])
    saved = safety_store.load_state(account[2], tid)["clinical"]["self"]
    assert saved["inquiry_answers"][-1]["answer"] == reply
    assert saved["pending_question"] == ""
    assert reply in saved["pending_context"]
    assert len({r["answer_message_id"] for r in saved["inquiry_answers"]}) == len(saved["inquiry_answers"])
    assert any("cold_intolerance" in r["topics"] for r in saved["inquiry_observations"])
    assert stopped["verification"]["main_chain_completed"] is False


def test_preflight_outage_keeps_the_consultation_and_its_answer(account, monkeypatch):
    async def specialist(state):
        return ask(state)
    monkeypatch.setattr(multi, "bianzheng_agent", specialist)
    first = post(account, "本人失眠三天，白天疲劳")
    tid = first["thread_id"]
    async def gate(*args, **kwargs):
        raise RuntimeError("synthetic upstream failure")
    monkeypatch.setattr(workflow, "assess", gate)
    stopped = post(account, REPLY, tid)
    # A preflight outage no longer ends the turn with an empty notice.
    assert "preflight_unavailable" in stopped["trace"]["preflight"]["risk_categories"]
    assert "安全预审暂时未能完成" not in stopped["response"]
    assert stopped["intent_type"] != "safety_rejected"
    assert stopped["response"]
    saved = safety_store.load_state(account[2], tid)["clinical"]["self"]
    assert saved["inquiry_answers"][-1]["answer"] == REPLY


def test_screenshot_three_turn_chain_consumes_answers_and_reaches_review(account, monkeypatch):
    client, headers, uid = account
    client.patch(f"/api/profiles/{uid}", headers=headers, json={"allergies": "花粉"}).raise_for_status()
    async def gate(payload):
        return {"decision": "clarify", "risk_categories": ["allergy", "missing_age", "missing_pregnancy_lactation", "missing_medication"],
                "reason": "synthetic unknown fields", "required_questions": [], "observations": []}
    monkeypatch.setattr(workflow, "MODEL_MODE", "openai_compatible")
    monkeypatch.setattr(preflight, "model_preflight", gate)
    actual = multi.run_agent_graph
    captured = []
    async def specialist(**kwargs):
        run = await actual(**kwargs)
        if kwargs["role"] == "bianzheng":
            captured.append(copy.deepcopy(kwargs["state"]))
            rounds = inquiry_progress(kwargs["state"])["answered_rounds"]
            if rounds < 2:
                run.output.update(status="need_user_input", information_gap="patient", question=STOOL if rounds == 0 else "\n".join(QUESTIONS),
                                  followup_reason="合成测试：新资料影响鉴别，需要当前未回答的观察。")
        return run
    monkeypatch.setattr(multi, "run_agent_graph", specialist)
    first = post(account, "本人浑身无力，头晕，没有胃口，持续三天")
    assert first["response"].endswith(STOOL)
    assert "2. （" not in first["response"]
    tid = first["thread_id"]
    second = post(account, "大便情况正常", tid)
    assert QUESTIONS[0] in second["response"]
    third = post(account, REPLY, tid)
    assert third["trace"]["preflight"]["analysis_allowed"]
    assert third["verification"]["main_chain_completed"]
    assert "missing_age" not in third["trace"]["preflight"]["risk_categories"]
    last = captured[-1]
    assert inquiry_progress(last)["answered_rounds"] == 2
    assert [r["answer"] for r in last["inquiry_answers"]] == ["大便情况正常", REPLY]
    assert any("cold_intolerance" in r["topics"] for r in observation_ledger(last))
    assert "乏力" in last["symptoms"]
    package = json.loads(one("SELECT package_json FROM review_packages WHERE run_id=? ORDER BY created_at DESC LIMIT 1", (third["run_id"],))["package_json"])
    assert not package["pending_questions"]


def test_existing_session_recovers_a_reply_skipped_by_old_gate_once(account, monkeypatch):
    actual = multi.bianzheng_agent
    captured = []
    async def specialist(state):
        if not state.get("inquiry_answers"):
            return ask(state)
        captured.append(copy.deepcopy(state))
        return await actual(state)
    monkeypatch.setattr(multi, "bianzheng_agent", specialist)
    first = post(account, "本人失眠三天，白天疲劳")
    tid, uid = first["thread_id"], account[2]
    old_run, source_id = str(uuid4()), str(uuid4())
    # Recreate the old committed state: raw reply exists, but no inquiry node ran.
    trace = {"run_id": old_run, "identity_mode": "clinical", "identity_scope": first["trace"]["identity_scope"],
        "episode_id": first["trace"]["episode_id"], "events": [{"stage": "pre_safety", "status": "done"}],
        "preflight": {"decision": "clarify"}}
    collected_at = now()
    with connection() as db:
        db.execute("INSERT INTO messages(id,thread_id,role,content,created_at) VALUES(?,?,'user',?,?)", (source_id, tid, REPLY, collected_at))
        db.execute("INSERT INTO chat_runs(id,thread_id,user_id,status,telemetry,source_message_id,source_files,created_at,updated_at) "
                   "VALUES(?,?,?,'completed',?,?,'[]',?,?)", (old_run, tid, uid, json.dumps(trace), source_id, collected_at, now()))
        db.execute("INSERT INTO messages(id,thread_id,role,content,trace,created_at) VALUES(?,?,'assistant',?,?,?)",
                   (str(uuid4()), tid, first["response"], json.dumps(trace), now()))
    continued = post(account, "继续分析", tid)
    assert captured
    last = captured[-1]
    assert last["inquiry_answers"][-1]["answer_message_id"] == source_id
    assert last["inquiry_answers"][-1]["answer"] == REPLY
    assert any(f["source"]["message_id"] == source_id and f["source"]["collected_at"] == collected_at for f in last["symptom_facts"])
    assert continued["verification"]["main_chain_completed"]
    post(account, "继续分析", tid)
    saved = safety_store.load_state(uid, tid)["clinical"]["self"]
    assert sum(r["answer_message_id"] == source_id for r in saved["inquiry_answers"]) == 1


def test_requirements_query_keeps_pending_question_without_counting_as_answer(account, monkeypatch):
    async def specialist(state):
        return ask(state)
    monkeypatch.setattr(multi, "bianzheng_agent", specialist)
    first = post(account, "本人失眠三天，白天疲劳")
    result = post(account, "还需要补充哪些资料", first["thread_id"])
    assert result["intent_type"] == "requirements"
    assert "已有资料" in result["response"]
    saved = safety_store.load_state(account[2], first["thread_id"])["clinical"]["self"]
    assert not saved["inquiry_answers"]
    assert saved["pending_question"] == "\n".join(QUESTIONS)


@pytest.mark.parametrize("change", ["episode", "subject", "knowledge", "inquiry_ran", "attachment", "consumed"])
def test_history_recovery_rejects_unrelated_or_already_consumed_inputs(monkeypatch, change):
    from app import inquiry_recovery
    state = {**scoped_state(), "identity_scope": "thread:self:1", "pending_question": "\n".join(QUESTIONS),
             "user_id": "owner", "source_message_id": "current", "inquiry_answers": []}
    metadata = {"identity_mode": "clinical", "identity_scope": "thread:self:1", "episode_id": "episode", "events": []}
    row = {"id": "old", "content": REPLY, "created_at": "2026-12-11T01:01:00", "run_id": "old-run", "source_files": "[]"}
    if change == "episode": metadata["episode_id"] = "different"
    if change == "subject": metadata["identity_scope"] = "thread:other:2"
    if change == "knowledge": metadata["identity_mode"] = "knowledge"
    if change == "inquiry_ran": metadata["events"] = [{"stage": "inquiry"}]
    if change == "attachment": row["source_files"] = '["not-replayed"]'
    if change == "consumed": state["clinical_input_message_ids"] = ["old"]
    row["telemetry"] = json.dumps(metadata)
    def rows(sql, params):
        if "JOIN chat_runs" in sql:
            return [row]
        return [{"content": "为了继续整理信息，请补充：\n\n" + "\n".join(QUESTIONS),
                 "trace": json.dumps({**metadata, "identity_mode": "clinical", "identity_scope": state["identity_scope"], "episode_id": "episode"}),
                 "created_at": "2026-12-11T01:00:00", "message_seq": 1}]
    monkeypatch.setattr(inquiry_recovery, "one", lambda *args: {"created_at": "2026-12-11T01:02:00", "message_seq": 3})
    monkeypatch.setattr(inquiry_recovery, "all_rows", rows)
    assert inquiry_recovery.recover_pending_answers(state) == {}


@pytest.mark.parametrize("category", ["missing_medication", "unrecognized_risk"])
def test_category_normalization_never_waives_affirmative_or_unknown_risks(monkeypatch, category):
    from app.safety_context import make_context
    text = "本人正在服用某种药物"
    safe, _ = make_context({}, text, "")
    async def response(_):
        return {"decision": "clarify", "risk_categories": [category], "reason": "synthetic risk",
                "required_questions": [], "observations": []}
    monkeypatch.setattr(preflight, "model_preflight", response)
    value = asyncio.run(preflight.assess(text, {}, mock=False, context=safe))
    assert value["decision"] != "allow"
    assert not value["analysis_allowed"]
