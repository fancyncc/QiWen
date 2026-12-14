import json

import pytest

from app import model
from app.agents import multi
from app.agents.runtime import AgentRun
from app.db import one
from app.verification import agent, engine, partial
from test_sequential_workflow import account, chat, report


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


@pytest.mark.parametrize("mode", ["pass", "reject", "unsafe", "invalid", "unknown", "invalid_review", "late_repair"])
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
        return dict(answer="自行服用十克" if mode == "unsafe" else "您提到睡不好，目前还不能确定具体证型。",
                    basis_ids=list(data["basis"])[:1],
                    formula_id="E999" if mode == "unknown" else next(iter(data["sources"]), ""))
    async def review(package, state, maximum_steps, maximum_tools):
        packages.append(package)
        if mode == "invalid_review":
            raise model.InvalidModelOutput("invalid review", {"kind": "review_pointer"})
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
    if mode in {"reject", "invalid_review", "late_repair"}:
        assert body["response"] == engine.RESTRICTED
        assert not body["verification"]["main_chain_completed"]
        if mode == "late_repair":
            assert one("SELECT COUNT(*) AS n FROM conversation_diagnostics WHERE run_id=? AND kind='partial_repair_unavailable'",
                       (body["run_id"],))["n"] == 1
        if mode == "invalid_review":
            assert one("SELECT COUNT(*) AS n FROM review_attempts WHERE run_id=? AND execution_status='invalid_output'",
                       (body["run_id"],))["n"] == 1
        return
    assert body["response"] == draft.body_markdown
    assert "初步辨证" in body["response"] and "安全说明" in body["response"]
    assert body["verification"]["release_status"] == "limited"
    assert body["verification"]["main_chain_completed"]
    assert ("您提到睡不好" in body["response"]) == (mode == "pass")
    if mode == "pass":
        assert "条目主治" in body["response"]
        assert any(c.evidence_ids for c in draft.claims if c.kind == "formula_composition")
    permit = one("SELECT payload_json FROM release_permits WHERE run_id=? AND status='consumed'", (body["run_id"],))
    capabilities = json.loads(permit["payload_json"])["capabilities"]
    assert not any(capabilities[k] for k in ("show_personal_plan", "show_formula_reference", "show_verified_dosage"))
