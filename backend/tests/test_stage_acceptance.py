import asyncio
import copy
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import model, workflow
from app.agents import multi
from app.db import one
from app.main import app
from app.prescription import fingerprint, structured_herb
from app.stage_acceptance import accept_stage, evaluate_stage, verify_commit, scope_signature, StageRejected
from test_api import auth, register


def state():
    return {"identity_mode": "clinical", "workflow_mode": "fixed", "intent_type": "diagnose",
            "user_id": "user", "thread_id": "thread", "run_id": "run", "episode_id": "episode",
            "profile": {}, "safety_state": {"subject": "self", "subject_confirmed": True},
            "symptom_facts": [{"id": "f", "subject": "self", "assertion": "present", "time_scope": "current",
                "source": {"kind": "message", "thread_id": "thread"}}]}


def assessment(**kwargs):
    return {"status": "completed", "information_gap": "none", "conclusion": "合成初步判断。", **kwargs}


@pytest.mark.parametrize("artifact,status", [(assessment(), "passed"),
    (assessment(information_gap="patient", questions=["合成问题？"]), "needs_input"),
    (assessment(information_gap="evidence"), "insufficient_evidence"),
    (assessment(evidence_ids=["fabricated"]), "rejected")])
def test_four_stage_outcomes_are_structured(artifact, status):
    receipt = evaluate_stage("bianzheng", state(), artifact)
    assert receipt["status"] == status
    assert receipt["blocking"] == (status == "rejected")
    assert receipt["scope_sha256"] == scope_signature(state())


@pytest.mark.parametrize("change", ["other", "past", "archived", "superseded", "other_thread", "summary", "denied", "unknown", "other_episode"])
def test_supporting_facts_must_keep_subject_episode_and_assertion(change):
    current = state()
    fact = current["symptom_facts"][0]
    if change == "other": fact["subject"] = "other:synthetic"
    elif change == "past": fact["time_scope"] = "past"
    elif change == "archived": fact["archived_episode"] = True
    elif change == "superseded": fact["superseded_by"] = "new"
    elif change == "other_thread": fact["source"]["thread_id"] = "elsewhere"
    elif change == "summary": fact["source"]["kind"] = "summary"
    elif change == "other_episode": fact["episode_id"] = "old"
    else: fact["assertion"] = "absent" if change == "denied" else "uncertain"
    receipt = evaluate_stage("bianzheng", current, assessment(supporting_fact_ids=["f"]))
    assert receipt["status"] == "rejected" and "invalid_supporting_fact" in receipt["reasons"]


def test_valid_negative_references_are_preserved_and_unknown_ids_rejected():
    current = state()
    current["symptom_facts"][0]["assertion"] = "absent"
    assert evaluate_stage("bianzheng", current, assessment(opposing_fact_ids=["f"]))["status"] == "passed"
    assert evaluate_stage("bianzheng", current, assessment(opposing_fact_ids=["invented"]))["blocking"]
    # A current denial is a valid opposing fact, never a historical record.
    assert evaluate_stage("bianzheng", current, assessment(historical_fact_ids=["f"]))["blocking"]


def test_patient_pause_requires_a_concrete_question():
    receipt = evaluate_stage("bianzheng", state(), assessment(information_gap="patient"))
    assert receipt["blocking"] and "missing_question" in receipt["reasons"]


def test_blocking_receipt_cannot_be_ignored_at_commit():
    current = state()
    current["intent_type"] = "consult"
    context = model.InvocationContext()
    with pytest.raises(StageRejected):
        accept_stage("bianzheng", current, assessment(evidence_ids=["fabricated"]), context=context)
    with pytest.raises(StageRejected):
        verify_commit(current, context)


@pytest.mark.parametrize("failed,omitted", [(False, False), (True, False), (False, True)])
def test_citations_require_actual_successful_visible_evidence(failed, omitted):
    observation = {"status": "failed" if failed else "success", "result": {"documents": [{"id": "actual"}]}}
    result = evaluate_stage("bianzheng", state(), assessment(evidence_ids=["actual"]),
                            observations=[observation], visible_observations=[] if omitted else [observation], visible_docs=[])
    assert result["blocking"] == (failed or omitted)
    # A document accumulated into workflow state cannot revive a dropped tool result.
    current = {**state(), "docs": [{"id": "actual"}]}
    assert evaluate_stage("bianzheng", current, assessment(evidence_ids=["actual"]),
                          observations=[observation], visible_observations=[], visible_docs=[])["blocking"]


def test_candidate_must_match_actual_composition_and_source_ids():
    plan = {"name": "合成方", "herbs": [structured_herb("茯苓", source_ids=["actual-dose"])]}
    observation = {"status": "success", "result": {"formulas": [plan]}}
    receipt = evaluate_stage("formula", state(), {"plan": plan}, observations=[observation])
    assert receipt["status"] == "passed"
    fabricated = copy.deepcopy(plan)
    fabricated["herbs"][0]["source_ids"] = ["fabricated-dose"]
    receipt = evaluate_stage("formula", state(), {"plan": fabricated}, observations=[observation])
    assert receipt["blocking"] and "unknown_plan_source" in receipt["reasons"]
    wrong = {**plan, "name": "另一合成方"}
    receipt = evaluate_stage("formula", state(), {"plan": wrong}, observations=[observation])
    assert receipt["status"] == "insufficient_evidence" and not receipt["blocking"]


@pytest.mark.parametrize("key", ["violations", "allergy_risks", "special_risks"])
def test_herb_approval_cannot_ignore_actual_tool_risk(key):
    observation = {"status": "success", "result": {key: ["synthetic-risk"]}}
    receipt = evaluate_stage("herb", state(), {"status": "approved"}, observations=[observation])
    assert receipt["blocking"] and receipt["reasons"] == ["tool_risk_ignored"]
    receipt = evaluate_stage("herb", state(), {"status": "revise"}, observations=[observation])
    assert receipt["status"] == "rejected" and not receipt["blocking"]


def test_review_receipt_is_bound_to_candidate():
    current = {**state(), "treatment_plan": {"name": "合成方", "herbs": []}}
    receipt = evaluate_stage("reviewer", current, {"reviewer_approved": True, "reviewer_hash": "stale"})
    assert receipt["blocking"] and "review_fingerprint_mismatch" in receipt["reasons"]
    assert evaluate_stage("reviewer", current, {"reviewer_approved": True,
        "reviewer_hash": fingerprint(current["treatment_plan"])})["status"] == "passed"


@pytest.mark.parametrize("changed", ["missing", "profile", "scope", "candidate"])
def test_commit_rejects_missing_or_stale_receipts(changed):
    current = {**state(), "treatment_plan": {"name": "合成方", "herbs": []}}
    context = model.InvocationContext()
    accept_stage("bianzheng", current, assessment(), context=context)
    accept_stage("formula", current, {"plan": current["treatment_plan"]}, context=context)
    if changed != "missing":
        accept_stage("safety", current, {"reviewer_hash": fingerprint(current["treatment_plan"])}, context=context)
        verify_commit(current, context)
    if changed == "profile": current["profile"]["history"] = "changed"
    if changed == "scope": current["safety_state"]["subject"] = "other:synthetic"
    if changed == "candidate": current["treatment_plan"]["name"] = "changed"
    with pytest.raises(StageRejected):
        verify_commit(current, context)
    assert context.acceptances[-1]["blocking"]


@pytest.mark.parametrize("mode", ["fixed", "multi"])
def test_fabricated_reference_stops_downstream_but_keeps_user_facts(monkeypatch, mode):
    async def fabricated(_state):
        return {"diagnosis": "synthetic", "agent_artifacts": {"bianzheng": assessment(evidence_ids=["invented-source"])}}
    monkeypatch.setattr(multi, "bianzheng_agent", fabricated)
    with TestClient(app) as client:
        access, _ = register(client, "stage_" + uuid4().hex[:8])
        headers = auth(access)
        thread = client.post("/api/threads", headers=headers, json={"mode": mode}).json()["id"]
        before = one("SELECT state,version FROM thread_safety_state WHERE thread_id=?", (thread,))
        run_id = str(uuid4())
        response = client.post("/api/chat", headers=headers, json={"thread_id": thread, "run_id": run_id,
            "message": "本人失眠三天，白天疲劳，不用查古籍"})
        assert response.status_code == 503
        saved = client.get(f"/api/runs/{run_id}", headers=headers).json()
        assert saved["telemetry"]["stop_reason"]["code"] == "stage_rejected"
        assert saved["telemetry"]["stage_acceptances"][-1]["reasons"] == ["unknown_evidence_reference"]
        assert not any(item["stage"] == "formula" for item in saved["telemetry"]["events"])
        persisted = one("SELECT state,version FROM thread_safety_state WHERE thread_id=?", (thread,))
        assert persisted != before
        assert json.loads(persisted["state"])["symptom_facts"]
        assert not one("SELECT id FROM messages WHERE thread_id=? AND release_permit_id IS NOT NULL", (thread,))
        assert not one("SELECT task_id FROM conversation_summary_tasks WHERE trigger_run_id=?", (run_id,))
        assert not one("SELECT id FROM consultation_episodes WHERE thread_id=?", (thread,))
        replay = client.get(f"/api/runs/{run_id}/replay", headers=headers).json()
        assert not replay["integrity_issues"]
        assert replay["timeline"][-1]["type"] == "run.failed"


def test_scope_change_between_precheck_and_transaction_rolls_back(monkeypatch):
    import app.main as main
    original = main.build_presentation
    def changed(current, trace):
        result = original(current, trace)
        current["profile"] = {"history": "synthetic-change"}
        return result
    monkeypatch.setattr(main, "build_presentation", changed)
    with TestClient(app) as client:
        access, _ = register(client, "stage_commit_" + uuid4().hex[:8])
        headers = auth(access)
        run_id = str(uuid4())
        response = client.post("/api/chat", headers=headers, json={"mode": "fixed", "run_id": run_id,
            "message": "本人失眠三天，白天疲劳，不用查古籍"})
        assert response.status_code == 503
        saved = client.get(f"/api/runs/{run_id}", headers=headers).json()
        assert saved["telemetry"]["stop_reason"]["reasons"] == ["scope_changed"]
        assert not one("SELECT sequence FROM run_events WHERE run_id=? AND type='answer.final'", (run_id,))
        assert not one("SELECT id FROM consultation_episodes WHERE thread_id=?", (saved["thread_id"],))


def test_stage_cannot_replace_patient_scope_through_its_output():
    from langgraph.graph import StateGraph, START, END
    original = state()
    async def changed(_state):
        return {"profile": {"history": "synthetic-change"}, "diagnosis": "合成判断。"}
    async def run():
        context = model.InvocationContext()
        token = model.invocation.set(context)
        try:
            graph = StateGraph(dict)
            graph.add_node("assessment", workflow.instrument("bianzheng", changed))
            graph.add_edge(START, "assessment")
            graph.add_edge("assessment", END)
            with pytest.raises(StageRejected):
                await graph.compile().ainvoke(original)
            assert context.acceptances[-1]["reasons"] == ["scope_changed"]
            assert original["profile"] == {}
        finally:
            model.invocation.reset(token)
    asyncio.run(run())
