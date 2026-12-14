import asyncio
from dataclasses import replace
import json

import pytest

from app import model
from app.agents import multi
from app.agents.runtime import AgentRun
from app.db import one
from app.verification import agent, engine, partial
from test_sequential_workflow import account, chat, report


@pytest.mark.parametrize("role", ["formula", "herb"])
@pytest.mark.parametrize("category", ["timeout", "connection", "upstream_unavailable", "rate_limited"])
@pytest.mark.parametrize("review_status", ["pass", "reject"])
def test_specialist_outage_hands_actual_results_to_answer_model(account, monkeypatch, role, category, review_status):
    original_graph, original_compose = multi.run_agent_graph, partial.compose
    runs, inputs, reviews = [], [], []

    async def graph(**kwargs):
        if kwargs["role"] == role:
            planner = kwargs["mock_planner"]
            def fail_after_tools(step, observations):
                if len(observations) >= (2 if role == "formula" else 1):
                    raise model.ModelServiceError({"category": category})
                return planner(step, observations)
            kwargs["mock_planner"] = fail_after_tools
        result = await original_graph(**kwargs)
        if kwargs["role"] == role:
            runs.append(result)
        return result

    async def compose(state, data):
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model, "acomplete_json", generate)
            return await original_compose(state, data)

    async def generate(system, payload, **kwargs):
        assert kwargs["role"] == "synthesis" and not kwargs["stream_output"]
        value = json.loads(payload)
        inputs.append(value)
        assert value["assessment"] and value["formula_result"] and value["herb_result"]
        assert value["sources"] and value["tool_herb_entries"]
        assert all(row["name"] and row["source"] for row in value["tool_herb_entries"].values())
        return dict(answer="您提到睡不好，目前还不能确定具体证型。请勿自行用药。",
                    basis_ids=list(value["basis"])[:1], formula_id=next(iter(value["sources"])))

    async def review(package, state, *args):
        reviews.append(package)
        assert len(package.required_criteria) == 10
        assert package.draft.candidate_id is None
        if review_status == "reject":
            finding = dict(criterion="answer_fidelity", code="assessment_conflict", severity="error",
                target_kind="draft", target_id="D1", target_revision=package.draft.revision, field_path="",
                description="合成测试拒绝发布", fact_ids=[], evidence_ids=[], responsible_stage="workflow",
                repairability="nonrepairable", required_change="禁止发布")
            return AgentRun(report(package, findings=[finding], verdict="reject").model_dump(), [], [])
        return AgentRun(report(package).model_dump(), [], [])

    monkeypatch.setattr(multi, "run_agent_graph", graph)
    monkeypatch.setattr(partial, "compose", compose)
    monkeypatch.setattr(agent, "review", review)
    result = chat(account)
    assert result.status_code == 200
    body = result.json()
    assert inputs and len(reviews) == 1
    assert runs[0].limitation == "provider_" + category
    assert runs[0].observations and runs[0].output["information_gap"] == "evidence"
    assert not body["message"]["prescription"] and not body["flow"].get("prescription_reference")
    if review_status == "pass":
        assert "您提到睡不好" in body["response"] and "请勿自行用药" in body["response"]
        assert body["verification"]["main_chain_completed"] and body["verification"]["release_status"] == "limited"
    else:
        assert body["response"] == engine.RESTRICTED
        assert not body["verification"]["main_chain_completed"]


def test_specialist_does_not_start_a_call_using_the_reserved_answer_time(account, monkeypatch):
    original = multi.run_agent_graph
    interrupted = []
    async def graph(**kwargs):
        if kwargs["role"] != "formula":
            return await original(**kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model.invocation.get().budget, "remaining", lambda: 180)
            async def forbidden(*a, **k):
                raise AssertionError("Reserved final-answer time cannot fund another specialist request")
            patch.setattr(model, "acomplete_json", forbidden)
            result = await original(**kwargs)
        interrupted.append(result)
        return result
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    response = chat(account)
    assert response.status_code == 200
    assert interrupted[0].limitation == "review_time_reserved" and not interrupted[0].observations
    body = response.json()
    assert body["verification"]["main_chain_completed"]
    assert body["verification"]["release_status"] == "limited" and "辨证结果" in body["response"]
    assert not body["message"]["prescription"]


def test_inflight_specialist_retry_cannot_consume_final_answer_reserve(account, monkeypatch):
    original, config = multi.run_agent_graph, model.role_config
    interrupted, calls = [], []
    async def graph(**kwargs):
        if kwargs["role"] != "formula":
            return await original(**kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model, "role_config", lambda role: replace(config(role), timeout=.01))
            patch.setattr(model.invocation.get().budget, "remaining", lambda: .1)
            async def slow(*args, **kw):
                calls.append(1)
                await asyncio.sleep(10)
                raise AssertionError("A specialist crossed the protected final-answer time")
            patch.setattr(model, "acomplete_json", slow)
            result = await original(**kwargs)
        interrupted.append(result)
        return result
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    response = chat(account)
    assert calls == [1]
    assert interrupted[0].limitation == "review_time_reserved"
    assert response.status_code == 200 and response.json()["verification"]["main_chain_completed"]
    assert not response.json()["message"]["prescription"]


@pytest.mark.parametrize("role", ["formula", "herb"])
def test_authentication_failure_cannot_be_relabelled_as_a_valid_specialist(account, monkeypatch, role):
    original = multi.run_agent_graph
    async def graph(**kwargs):
        if kwargs["role"] == role:
            def fail(*args):
                raise model.ModelServiceError({"category": "authentication", "http_status": 401})
            kwargs["mock_planner"] = fail
        return await original(**kwargs)
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    response = chat(account)
    assert response.status_code == 503
    run_id = response.headers["X-Run-ID"]
    assert one("SELECT COUNT(*) AS n FROM release_permits WHERE run_id=? AND status='consumed'", (run_id,))["n"] == 0


def test_partial_answer_is_regenerated_after_a_specialist_repair(account, monkeypatch):
    original_graph, original_compose = multi.run_agent_graph, partial.compose
    inputs, reviews = [], []
    async def graph(**kwargs):
        if kwargs["role"] == "herb" and not inputs:
            kwargs["mock_planner"] = lambda *_: {"final": dict(status="rejected", information_gap="evidence",
                clinical_review="资料未核全", problems=[], uncertainties=[])}
        return await original_graph(**kwargs)
    async def compose(state, data):
        if inputs:
            assert state["partial_answer"] and state["partial_source"] is None
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model, "acomplete_json", generate)
            return await original_compose(state, data)
    async def generate(system, payload, **kwargs):
        data = json.loads(payload)
        inputs.append(data)
        return dict(answer="当前证型尚不能确定，请勿自行用药。" if len(inputs) == 1 else
                    "已按现有资料重新整理，目前不能确定具体证型，请勿自行用药。",
                    basis_ids=[], formula_id=next(iter(data["sources"]), ""))
    async def review(package, state, *args):
        reviews.append(package)
        if len(reviews) == 1:
            finding = dict(criterion="answer_fidelity", code="summary_distortion", severity="error",
                target_kind="draft", target_id="D1", target_revision=package.draft.revision, field_path="",
                description="必须重新整理本轮解释", fact_ids=[], evidence_ids=[], responsible_stage="formula",
                repairability="repairable", required_change="保留原有信息局限，重新整理解释")
            return AgentRun(report(package, findings=[finding], verdict="revise").model_dump(), [], [])
        assert "重新整理" in package.draft.body_markdown
        assert package.draft.candidate_id is None and not package.draft.presentation_payload.prescription_reference
        return AgentRun(report(package).model_dump(), [], [])
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    monkeypatch.setattr(partial, "compose", compose)
    monkeypatch.setattr(agent, "review", review)
    response = chat(account)
    assert response.status_code == 200
    assert len(inputs) == len(reviews) == 2 and inputs[1]["correction"]
    assert response.json()["verification"]["main_chain_completed"]
    assert "重新整理" in response.json()["response"] and response.json()["verification"]["release_status"] == "limited"


@pytest.mark.parametrize("role", ["formula", "herb"])
def test_specialist_capacity_after_real_tool_preserves_observations(account, monkeypatch, role):
    original = multi.run_agent_graph
    limited = []

    async def graph(**kwargs):
        if kwargs["role"] == role:
            planner = kwargs["mock_planner"]

            def overflow(step, observations):
                if observations:
                    raise partial.ContextBudgetError()
                return planner(step, observations)

            kwargs["mock_planner"] = overflow
        run = await original(**kwargs)
        if kwargs["role"] == role:
            limited.append(run)
        return run

    monkeypatch.setattr(multi, "run_agent_graph", graph)
    response = chat(account)
    assert response.status_code == 200
    assert limited and limited[0].limitation == "context_capacity"
    assert limited[0].observations[0]["status"] == "success"
    assert limited[0].output["information_gap"] == "evidence"
    body = response.json()
    assert body["verification"]["main_chain_completed"]
    assert not body["message"]["prescription"] and not body["flow"].get("prescription_reference")
    assert "辨证结果" in body["response"]
    assert body["verification"]["release_status"] == "limited"


@pytest.mark.parametrize("mode", ["pass", "recovers", "reject", "unsafe", "invalid", "unknown", "invalid_review", "review_outage", "late_repair"])
def test_partial_answer_requires_independent_review(account, monkeypatch, mode):
    original = multi.run_agent_graph
    async def graph(**kwargs):
        if kwargs["role"] == "herb":
            kwargs["mock_planner"] = lambda *_: {"final": dict(
                status="rejected", information_gap="evidence", clinical_review="不得外发的本草原稿",
                uncertainties=["缺少本草核验"], problems=[])}
        return await original(**kwargs)
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    compose = partial.compose
    async def run_composer(state, data):
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model, "acomplete_json", generate)
            return await compose(state, data)
    monkeypatch.setattr(partial, "compose", run_composer)
    inputs, packages = [], []
    async def generate(system, payload, **kwargs):
        assert kwargs["role"] == "synthesis" and kwargs["stream_output"] is False
        data = json.loads(payload)
        inputs.append(data)
        if mode == "invalid":
            raise model.InvalidModelOutput("synthetic")
        return dict(answer="自行服用十克" if mode == "unsafe" or (mode == "recovers" and len(inputs) == 1)
                    else "您提到睡不好，目前还不能确定具体证型。",
                    basis_ids=list(data["basis"])[:1],
                    formula_id="E999" if mode == "unknown" else next(iter(data["sources"]), ""))
    async def review(package, state, maximum_steps, maximum_tools):
        packages.append(package)
        if mode == "invalid_review":
            raise model.InvalidModelOutput("invalid review", {"kind": "review_pointer"})
        if mode == "review_outage":
            raise model.ModelServiceError({"category": "timeout"})
        problems = []
        if mode == "reject":
            problems.append(dict(criterion="answer_fidelity", code="assessment_conflict", severity="error",
                target_kind="draft", target_id="D1", target_revision=package.draft.revision, field_path="",
                description="拒绝发布", fact_ids=[], evidence_ids=[], responsible_stage="workflow",
                repairability="nonrepairable", required_change="禁止发布"))
        if mode == "late_repair":
            from types import SimpleNamespace
            monkeypatch.setattr(model, "role_config", lambda role: SimpleNamespace(timeout=300))
            problems.append(dict(criterion="answer_fidelity", code="assessment_conflict", severity="error",
                target_kind="draft", target_id="D1", target_revision=package.draft.revision, field_path="",
                description="需要退修", fact_ids=[], evidence_ids=[], responsible_stage="formula",
                repairability="repairable", required_change="复核对照依据"))
            return AgentRun(report(package, findings=problems, verdict="revise").model_dump(), [], [])
        return AgentRun(report(package, findings=problems, verdict="reject" if problems else "pass").model_dump(), [], [])
    monkeypatch.setattr(agent, "review", review)
    response = chat(account)
    assert response.status_code == 200
    body = response.json()
    assert inputs
    assert inputs[0]["assessment"]
    assert inputs[0]["sources"]
    assert len(packages) == 1 and len(packages[0].required_criteria) == 10
    draft = packages[0].draft
    assert draft.result_kind == "clinical_analysis" and draft.candidate_id is None
    assert not draft.presentation_payload.prescription_reference
    assert [n.expert for n in draft.presentation_payload.notes] == ["辨证", "方剂", "本草"]
    for note in draft.presentation_payload.notes:
        assert "不得外发" not in note.model_dump_json() and "十克" not in note.model_dump_json()
        assert not note.recommended_formulas
    assert not body["message"]["prescription"] and not body["flow"].get("prescription_reference")
    assert "不得外发" not in body["response"] and "十克" not in body["response"]
    if mode in {"reject", "invalid_review", "review_outage", "late_repair"}:
        assert body["response"] == engine.RESTRICTED
        assert not body["verification"]["main_chain_completed"]
        if mode == "late_repair":
            assert one("SELECT COUNT(*) AS n FROM conversation_diagnostics WHERE run_id=? AND kind='partial_repair_unavailable'",
                       (body["run_id"],))["n"] == 1
        if mode == "invalid_review":
            assert one("SELECT COUNT(*) AS n FROM review_attempts WHERE run_id=? AND execution_status='invalid_output'",
                       (body["run_id"],))["n"] == 1
        if mode == "review_outage":
            assert one("SELECT COUNT(*) AS n FROM review_attempts WHERE run_id=? AND execution_status='unavailable'",
                       (body["run_id"],))["n"] == 1
        return
    assert body["response"] == draft.body_markdown
    assert "初步辨证" in body["response"] and "安全说明" in body["response"]
    assert body["verification"]["release_status"] == "limited"
    assert body["verification"]["main_chain_completed"]
    assert ("您提到睡不好" in body["response"]) == (mode in {"pass", "recovers"})
    if mode == "recovers":
        assert len(inputs) == 2 and "dosage" in inputs[1]["draft_correction"]["errors"]
        accepted = one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='partial_draft_accepted'",
                       (body["run_id"],))
        assert json.loads(accepted["payload_json"])["attempt"] == 2
    if mode == "pass":
        assert "条目主治" in body["response"]
        assert any(c.evidence_ids for c in draft.claims if c.kind == "formula_composition")
    permit = one("SELECT payload_json FROM release_permits WHERE run_id=? AND status='consumed'", (body["run_id"],))
    capabilities = json.loads(permit["payload_json"])["capabilities"]
    assert not any(capabilities[k] for k in ("show_personal_plan", "show_formula_reference", "show_verified_dosage"))
