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


def assert_limited_summary(body):
    """A rejected or unavailable review publishes the three perspectives, not a bare notice."""
    response = body["response"]
    assert response != engine.RESTRICTED
    for title in ("## 辨证结果", "## 方剂知识对照", "## 本草核对", "## 安全说明"):
        assert title in response
    assert body["verification"]["release_status"] == "limited"
    assert "未完成" in response or "未获" in response


@pytest.mark.parametrize("text", ["不能据此自行服用或抓药。", "不宜自行服用。", "不得自行开方、抓药或调整用药。",
    "不能完全排除其他情况，需面诊。", "建议就医排除急症。", "阴性依据不能单独排除其他证候。",
    "热象未确认，不作排除。", "阴性依据不等于排除其他方向。", "勿依据本次分析自行抓药或调整用药。"])
def test_negative_safety_instruction_is_not_misclassified_as_medication(text):
    assert partial._content_errors(text, set()) == []


@pytest.mark.parametrize("text", ["自行服用或抓药。", "不能自行服用，但是可以自行抓药。", "可以调整用药。",
    "否认发热和口苦，可以排除湿热。", "没有腰膝酸软排除了肾阳虚。", "不得服用十克甘草。",
    "不能单独排除湿热，但可以排除肾阳虚。", "勿依据本次分析自行抓药，但可以服用甘草。"])
def test_warning_parsing_cannot_hide_positive_treatment_or_unsupported_exclusion(text):
    assert partial._content_errors(text, set())


def test_summary_repair_uses_available_time_without_spending_review_reserve(account, monkeypatch):
    original_graph, original_compose = multi.run_agent_graph, partial.compose
    calls = []
    async def graph(**kwargs):
        if kwargs["role"] == "herb":
            kwargs["mock_planner"] = lambda *_: {"final": dict(status="rejected", information_gap="evidence", problems=[])}
        return await original_graph(**kwargs)
    async def generate(system, payload, **kwargs):
        calls.append(json.loads(payload))
        return dict(answer="自行服用十克。" if len(calls) == 1 else "现有资料仅支持初步分析，请勿自行用药。",
                    basis_ids=[], formula_id="", differential_ids=[], limitations=["脉象未知。"])
    async def compose(state, data):
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model, "acomplete_json", generate)
            patch.setattr(model.invocation.get().budget, "remaining", lambda: 120)
            return await original_compose(state, data)
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    monkeypatch.setattr(partial, "compose", compose)
    response = chat(account)
    assert response.status_code == 200 and len(calls) == 2 and calls[1]["draft_correction"]
    assert "十克" not in response.json()["response"]
    assert response.json()["verification"]["release_status"] == "limited"


@pytest.mark.parametrize("text,assertion,temporal,expected", [
    ("无五更泻等表现", None, "current", ["五更泄泻"]),
    ("无五更泄泻", "absent", "current", []),
    ("没有发热", "present", "current", ["发热"]),
    ("没有发热", "absent", "current", []),
    ("五更泄泻有无尚未确认", None, "current", []),
    ("如果没有发热，仍需观察", None, "current", []),
    ("以前没有发热", "absent", "current", ["发热"]),
    ("以前没有发热", "absent", "past", []),
])
def test_negative_patient_statement_requires_same_time_scoped_fact(text, assertion, temporal, expected):
    entity = "五更泄泻" if "五更" in text else "发热"
    facts = [] if assertion is None else [dict(category="symptom", entity=entity, assertion=assertion, temporal_scope=temporal)]
    assert partial._unsupported_negatives(text, facts) == expected


def test_no_herb_target_is_unperformed_not_an_approval_or_invented_conflict(monkeypatch):
    monkeypatch.setattr(model, "MODEL_MODE", "openai_compatible")
    async def unexpected(**kwargs):
        raise AssertionError("No drug object exists to inspect")
    monkeypatch.setattr(multi, "run_agent_graph", unexpected)
    state = dict(identity_mode="clinical", message="请整理已有辨证资料", treatment_plan={"herbs": []},
                 safety_state={"subject": "self", "subject_confirmed": True},
                 safety_errors=["已记录的风险必须保留"])
    context = model.InvocationContext()
    token = model.invocation.set(context)
    try:
        result = asyncio.run(multi.herb_agent(state))
        artifact = result["herb_review"]
        assert artifact["status"] == "rejected" and artifact["information_gap"] == "evidence"
        assert artifact["problems"] == [] and "未执行具体药材核验" in artifact["clinical_review"]
        assert context.stage_observations["herb"] == []
        assert context.acceptances[-1]["status"] == "rejected"
        assert state["safety_errors"] == ["已记录的风险必须保留"]
        assert not context.calls
    finally:
        model.invocation.reset(token)


def test_prefetched_first_request_capacity_uses_audited_fact_only_handoff(account, monkeypatch):
    from app import context_compaction
    from app.context_budget import ContextBudgetError
    original = multi.run_agent_graph
    captured = []
    async def graph(**kwargs):
        if kwargs["role"] != "bianzheng":
            return await original(**kwargs)
        kwargs["initial_tool_calls"] = [{"id": "prefetched-first", "name": "search_classics", "arguments": {"query": "失眠"}}]
        kwargs["finalize_after_initial_tools"] = True
        def over_capacity(*args, **kw):
            raise ContextBudgetError(details={"role": "bianzheng", "required_input": 28222, "available_input": 28160})
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(context_compaction, "prepare_clinical", over_capacity)
            result = await original(**kwargs)
        captured.append(result)
        return result
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    response = chat(account, "本人失眠三天，白天疲劳")
    failure = one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='run_failure'", (response.headers.get("X-Run-ID", ""),))
    assert response.status_code == 200, json.loads(failure["payload_json"]) if failure else {}
    assert captured[0].limitation == "context_capacity" and captured[0].observations
    assert captured[0].observations[0]["tool"] == "search_classics"
    body = response.json()
    assert body["verification"]["main_chain_completed"] and body["verification"]["release_status"] == "limited"
    assert "未形成结论" in body["response"] and not body["message"]["prescription"]


@pytest.mark.parametrize("target", ["draft", "draft_selection", "artifact", "risk"])
def test_limited_draft_repair_keeps_sources_and_never_waives_artifact_or_drug_risk(account, monkeypatch, target):
    original_graph, original_compose = multi.run_agent_graph, partial.compose
    drafts, packets = [], []
    async def graph(**kwargs):
        if kwargs["role"] == "formula":
            kwargs["mock_planner"] = lambda *_: {"final": dict(status="completed", information_gap="evidence", plan=None)}
        if kwargs["role"] == "herb":
            kwargs["mock_planner"] = lambda *_: {"final": dict(status="rejected", information_gap="evidence", problems=[])}
        return await original_graph(**kwargs)
    async def generate(system, payload, **kwargs):
        drafts.append(json.loads(payload))
        return dict(answer="已根据现有事实重新整理，尚不能确认具体证型。", basis_ids=[], formula_id="",
                    differential_ids=[], limitations=["脉象未知，需面诊核实。"])
    async def compose(state, data):
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model, "acomplete_json", generate)
            return await original_compose(state, data)
    async def review(package, state, *args):
        packets.append(package)
        if len(packets) == 1:
            monkeypatch.setattr(model.invocation.get().budget, "remaining", lambda: 110)
            finding = dict(criterion="herb_safety" if target == "risk" else "answer_fidelity",
                code="known_allergy" if target == "risk" else "unsupported_selection" if target == "draft_selection" else "summary_distortion", severity="error",
                target_kind="artifact" if target == "artifact" else "draft",
                target_id="A1" if target == "artifact" else "D1", target_revision=1, field_path="",
                description="合成测试的待修正问题", fact_ids=[], evidence_ids=[], responsible_stage="bianzheng",
                repairability="repairable", required_change="只修正受影响陈述，保留真实患者事实和来源。")
            return AgentRun(report(package, findings=[finding], verdict="revise").model_dump(), [], [])
        assert package.candidate is None
        assert [a.model_dump() for a in package.artifacts] == [a.model_dump() for a in packets[0].artifacts]
        assert drafts[-1]["correction"] and package.draft.draft_id != packets[0].draft.draft_id
        return AgentRun(report(package).model_dump(), [], [])
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    monkeypatch.setattr(partial, "compose", compose)
    monkeypatch.setattr(agent, "review", review)
    result = chat(account)
    assert result.status_code == 200
    body = result.json()
    if target in {"draft", "draft_selection"}:
        assert len(drafts) == len(packets) == 2
        assert body["verification"]["release_status"] == "limited"
    else:
        assert len(drafts) == len(packets) == 1
        assert_limited_summary(body)
        assert "不得外发" not in body["response"]
    assert not body["message"]["prescription"]


def test_summary_selects_differentials_and_rewrites_limits_before_independent_review(account, monkeypatch):
    original_graph, original_compose = multi.run_agent_graph, partial.compose
    packets = []
    async def graph(**kwargs):
        if kwargs["role"] == "herb":
            kwargs["mock_planner"] = lambda *_: {"final": dict(status="rejected", information_gap="evidence", problems=[])}
        result = await original_graph(**kwargs)
        if kwargs["role"] == "bianzheng":
            from app.fact_catalog import catalog
            result.output["supporting_fact_ids"] = [key for key, row in catalog(kwargs["state"]).items()
                                                    if "support" in row["allowed_usages"]]
            result.output.update(uncertainties=["旧可见范围缺项"], differentials=[
                dict(name="待核实鉴别", explanation="缺少进一步确认的资料", unknown_items=["脉象"],
                     supporting_fact_ids=[], opposing_fact_ids=[])])
        return result
    async def generate(system, payload, **kwargs):
        data = json.loads(payload)
        assert data["differentials"] and data["uncertainties"] == ["旧可见范围缺项"]
        return dict(answer="现有资料仅支持初步分析。", basis_ids=[], formula_id="", differential_ids=[],
                    limitations=["脉象未知，需面诊核实。"])
    async def compose(state, data):
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model, "acomplete_json", generate)
            return await original_compose(state, data)
    async def review(package, state, *args):
        packets.append(package)
        assert "脉象未知，需面诊核实" in package.draft.body_markdown
        assert "旧可见范围缺项" not in package.draft.body_markdown and "待核实鉴别" not in package.draft.body_markdown
        assert package.artifacts[0].uncertainties == ["旧可见范围缺项"]
        expected = package.artifacts[0].payload.supporting_fact_ids
        assert expected and any(set(expected) <= set(claim.fact_ids) for claim in package.draft.claims)
        assert package.draft.presentation_payload.notes[0].uncertainties == ["脉象未知，需面诊核实。"]
        return AgentRun(report(package).model_dump(), [], [])
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    monkeypatch.setattr(partial, "compose", compose)
    monkeypatch.setattr(agent, "review", review)
    response = chat(account)
    failure = one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='run_failure'", (response.headers.get("X-Run-ID", ""),))
    assert response.status_code == 200, json.loads(failure["payload_json"]) if failure else {}
    assert len(packets) == 1
    assert response.json()["verification"]["release_status"] == "limited"


@pytest.mark.parametrize("role", ["bianzheng", "formula", "herb"])
def test_exhausted_specialist_schema_repair_rejects_output_but_preserves_audited_answer(account, monkeypatch, role):
    original = multi.run_agent_graph
    calls, limited = [], []
    async def invalid(*args, **kwargs):
        calls.append(kwargs["schema"].__name__)
        raise model.InvalidModelOutput("synthetic malformed specialist output", {"kind": "schema", "issues": [
            {"path": ["status"], "type": "missing"}]})
    async def graph(**kwargs):
        if kwargs["role"] != role:
            return await original(**kwargs)
        kwargs["initial_tool_calls"] = [{"id": "actual-prefetch", "name": "search_formulas", "arguments": {"query": "失眠"}}]
        if role in {"bianzheng", "herb"}:
            kwargs["initial_tool_calls"] = [{"id": "actual-prefetch", "name": "get_patient_profile", "arguments": {}}]
        kwargs["finalize_after_initial_tools"] = True
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model, "acomplete_json", invalid)
            result = await original(**kwargs)
        limited.append(result)
        return result
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    response = chat(account)
    assert response.status_code == 200 and len(calls) == 2
    assert limited[0].limitation == "invalid_output" and limited[0].observations
    if role == "bianzheng":
        assert "尚不能确定" in limited[0].output["conclusion"] and not limited[0].output["syndrome_assessments"]
    elif role == "formula":
        assert limited[0].output["plan"] is None
    else:
        assert limited[0].output["status"] == "rejected"
    body = response.json()
    assert body["verification"]["release_status"] == "limited" and body["verification"]["main_chain_completed"]
    assert not body["message"]["prescription"]
    assert one("SELECT COUNT(*) AS n FROM conversation_diagnostics WHERE run_id=? AND kind='specialist_output_unavailable'",
               (body["run_id"],))["n"] == 1


@pytest.mark.parametrize("role", ["bianzheng", "formula", "herb"])
@pytest.mark.parametrize("category", ["timeout", "connection", "upstream_unavailable", "rate_limited"])
@pytest.mark.parametrize("review_status", ["pass", "reject"])
@pytest.mark.parametrize("failure_location", ["decision", "followup_regeneration"])
def test_specialist_outage_hands_actual_results_to_answer_model(account, monkeypatch, role, category, review_status, failure_location):
    original_graph, original_compose = multi.run_agent_graph, partial.compose
    runs, inputs, reviews = [], [], []

    async def graph(**kwargs):
        if kwargs["role"] == role and failure_location == "decision":
            planner = kwargs["mock_planner"]
            def fail_after_tools(step, observations):
                if len(observations) >= (2 if role == "formula" else 1):
                    raise model.ModelServiceError({"category": category})
                return planner(step, observations)
            kwargs["mock_planner"] = fail_after_tools
        if kwargs["role"] == role and failure_location == "followup_regeneration":
            async def unavailable(*args, **kw):
                raise model.ModelServiceError({"category": category})
            with monkeypatch.context() as patch:
                patch.setattr("app.consultation_followup.validate_followup", unavailable)
                result = await original_graph(**kwargs)
        elif role == "bianzheng" and kwargs["role"] == "formula":
            with monkeypatch.context() as patch:
                patch.setattr(model, "MODEL_MODE", "mock")
                result = await original_graph(**kwargs)
        else:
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
        return dict(answer="" if role == "bianzheng" else "您提到睡不好，目前还不能确定具体证型。请勿自行用药。",
                    basis_ids=list(value["basis"])[:1], formula_id=next(iter(value["sources"])))

    async def review(package, state, *args):
        reviews.append(package)
        assert len(package.required_criteria) == 10
        assert package.draft.candidate_id is None
        if role == "bianzheng":
            assert package.candidate is None
        if review_status == "reject":
            finding = dict(criterion="answer_fidelity", code="assessment_conflict", severity="error",
                target_kind="draft", target_id="D1", target_revision=package.draft.revision, field_path="",
                description="合成测试拒绝发布", fact_ids=[], evidence_ids=[], responsible_stage="workflow",
                repairability="nonrepairable", required_change="禁止发布")
            return AgentRun(report(package, findings=[finding], verdict="reject").model_dump(), [], [])
        return AgentRun(report(package).model_dump(), [], [])

    monkeypatch.setattr(multi, "run_agent_graph", graph)
    if role == "bianzheng":
        original_formula = multi.formula_agent
        async def formula(state):
            with monkeypatch.context() as patch:
                patch.setattr(model, "MODEL_MODE", "openai_compatible")
                return await original_formula(state)
        async def forbidden_repair(*args, **kwargs):
            raise AssertionError("A failed assessment must not be converted into a personal formula by source repair")
        monkeypatch.setattr(multi, "formula_agent", formula)
        monkeypatch.setattr("app.formula_selection.repair_source_choice", forbidden_repair)
    monkeypatch.setattr(partial, "compose", compose)
    monkeypatch.setattr(agent, "review", review)
    result = chat(account)
    failure = one("SELECT telemetry FROM chat_runs WHERE id=?", (result.headers.get("X-Run-ID", ""),))
    origin = one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='run_failure'",
                 (result.headers.get("X-Run-ID", ""),))
    assert result.status_code == 200, (json.loads(failure["telemetry"])["stop_reason"] if failure else {},
                                     json.loads(origin["payload_json"]) if origin else {})
    body = result.json()
    assert inputs and len(reviews) == 1
    assert runs[0].limitation == "provider_" + category
    assert runs[0].observations and runs[0].output["information_gap"] == "evidence"
    assert not body["message"]["prescription"] and not body["flow"].get("prescription_reference")
    if review_status == "pass":
        if role == "bianzheng":
            assert "未形成结论" in body["response"] and "已报告：失眠" in body["response"]
        else:
            assert "您提到睡不好" in body["response"] and "请勿自行用药" in body["response"]
        assert body["verification"]["main_chain_completed"] and body["verification"]["release_status"] == "limited"
    else:
        assert_limited_summary(body)
        assert not body["verification"]["main_chain_completed"]


def test_specialist_does_not_start_a_call_using_the_reserved_answer_time(account, monkeypatch):
    original = multi.run_agent_graph
    interrupted = []
    async def graph(**kwargs):
        if kwargs["role"] != "formula":
            return await original(**kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model.invocation.get().budget, "remaining", lambda: 135)
            async def forbidden(*a, **k):
                raise AssertionError("Reserved final-answer time cannot fund another specialist request")
            patch.setattr(model, "acomplete_json", forbidden)
            result = await original(**kwargs)
        interrupted.append(result)
        return result
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    response = chat(account)
    assert response.status_code == 200
    assert interrupted[0].limitation == "review_time_reserved"
    assert [o["tool"] for o in interrupted[0].observations] == ["search_formulas"]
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


@pytest.mark.parametrize("role", ["bianzheng", "formula", "herb"])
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


@pytest.mark.parametrize("mode", ["pass", "recovers", "reject", "unsafe", "invalid", "unknown", "invalid_review", "review_outage", "review_deadline", "late_repair"])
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
        if mode == "review_deadline":
            await asyncio.sleep(10)
            raise AssertionError("Review exceeded its bounded time")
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
    if mode == "review_deadline":
        config = model.role_config
        monkeypatch.setattr(model, "role_config", lambda role: replace(config(role), timeout=.01))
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
    if mode in {"reject", "invalid_review", "review_outage", "review_deadline", "late_repair"}:
        assert_limited_summary(body)
        assert not body["verification"]["main_chain_completed"]
        if mode == "late_repair":
            assert one("SELECT COUNT(*) AS n FROM conversation_diagnostics WHERE run_id=? AND kind='partial_repair_unavailable'",
                       (body["run_id"],))["n"] == 1
        if mode == "invalid_review":
            assert one("SELECT COUNT(*) AS n FROM review_attempts WHERE run_id=? AND execution_status='invalid_output'",
                       (body["run_id"],))["n"] == 1
        if mode in {"review_outage", "review_deadline"}:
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
        assert "条目组成" in body["response"] and "未确认个人适用性" in body["response"]
        assert any(c.evidence_ids for c in draft.claims if c.kind == "source_statement")
        assert "知识来源：" in body["response"]
        herb_sections = {s.section_id for s in draft.sections if s.kind == "herb"}
        assert any(c.evidence_ids for c in draft.claims if c.section_id in herb_sections)
        assert "未展示部分仍未核全" in body["response"] and "就医指引" in body["response"]
    permit = one("SELECT payload_json FROM release_permits WHERE run_id=? AND status='consumed'", (body["run_id"],))
    capabilities = json.loads(permit["payload_json"])["capabilities"]
    assert not any(capabilities[k] for k in ("show_personal_plan", "show_formula_reference", "show_verified_dosage"))


@pytest.mark.parametrize("unsafe", [False, True])
def test_limited_answer_guidance_is_frozen_and_reviewed_without_unverified_medication(account, monkeypatch, unsafe):
    original_graph, original_compose = multi.run_agent_graph, partial.compose
    async def graph(**kwargs):
        if kwargs["role"] == "herb":
            kwargs["mock_planner"] = lambda *_: {"final": dict(status="rejected", information_gap="evidence",
                clinical_review="本草未核全", problems=[], uncertainties=["部分药材资料仍待核验"])}
        return await original_graph(**kwargs)
    async def generate(system, payload, **kwargs):
        value = json.loads(payload)
        return dict(answer="现有表现尚不能确定具体证型。", basis_ids=[], formula_id=next(iter(value["sources"]), ""),
                    non_drug_advice=["自行服用十克甘草。" if unsafe else "保持规律作息，记录睡眠变化。"],
                    medical_guidance=["如果出现胸痛或呼吸困难，请及时就医。"])
    async def compose(state, data):
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model, "acomplete_json", generate)
            return await original_compose(state, data)
    packages = []
    async def review(package, state, *args):
        packages.append(package)
        assert len(package.required_criteria) == 10
        return AgentRun(report(package).model_dump(), [], [])
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    monkeypatch.setattr(partial, "compose", compose)
    monkeypatch.setattr(agent, "review", review)
    response = chat(account)
    assert response.status_code == 200 and len(packages) == 1
    value = response.json()
    assert value["verification"]["release_status"] == "limited"
    assert value["response"] == packages[0].draft.body_markdown
    assert "十克" not in value["response"]
    assert ("保持规律作息" in value["response"]) is not unsafe
    assert any(s.kind == "guidance" for s in packages[0].draft.sections)
    assert any(s.kind == "non_drug" for s in packages[0].draft.sections) is not unsafe
    assert not value["message"]["prescription"]


def test_synthesis_provider_retries_cannot_consume_independent_review_time(account, monkeypatch):
    original_graph, original_compose, config = multi.run_agent_graph, partial.compose, model.role_config
    calls, packages = [], []
    async def graph(**kwargs):
        if kwargs["role"] == "herb":
            kwargs["mock_planner"] = lambda *_: {"final": dict(status="rejected", information_gap="evidence",
                clinical_review="未核全", problems=[], uncertainties=[])}
        return await original_graph(**kwargs)
    async def slow(*args, **kwargs):
        calls.append(1)
        await asyncio.sleep(10)
        raise AssertionError("Synthesis provider retries crossed the protected review time")
    async def compose(state, data):
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model, "role_config", lambda role: replace(config(role), timeout=.01))
            patch.setattr(model, "acomplete_json", slow)
            return await original_compose(state, data)
    async def review(package, state, *args):
        packages.append(package)
        assert len(package.required_criteria) == 10
        return AgentRun(report(package).model_dump(), [], [])
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    monkeypatch.setattr(partial, "compose", compose)
    monkeypatch.setattr(agent, "review", review)
    response = chat(account)
    assert response.status_code == 200 and calls == [1] and len(packages) == 1
    assert response.json()["verification"]["release_status"] == "limited"
    assert not response.json()["message"]["prescription"]
    row = one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='partial_draft_rejected'",
              (response.json()["run_id"],))
    assert json.loads(row["payload_json"])["reason"] == "TimeoutError"


def test_source_selection_repair_timeout_keeps_audited_analysis_without_a_personal_candidate(account, monkeypatch):
    original_graph, original_formula, config = multi.run_agent_graph, multi.formula_agent, model.role_config
    calls = []
    async def graph(**kwargs):
        if kwargs["role"] == "formula":
            with monkeypatch.context() as patch:
                patch.setattr(model, "MODEL_MODE", "mock")
                return await original_graph(**kwargs)
        return await original_graph(**kwargs)
    async def formula(state):
        with monkeypatch.context() as patch:
            patch.setattr(model, "MODEL_MODE", "openai_compatible")
            patch.setattr(model, "role_config", lambda role: replace(config(role), timeout=.01) if role == "formula" else config(role))
            return await original_formula(state)
    async def slow(*args, **kwargs):
        calls.append(1)
        await asyncio.sleep(10)
        raise AssertionError("Source repair crossed the protected later-stage budget")
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    monkeypatch.setattr(multi, "formula_agent", formula)
    monkeypatch.setattr("app.formula_selection.repair_source_choice", slow)
    response = chat(account)
    assert response.status_code == 200 and calls == [1]
    value = response.json()
    assert value["verification"]["main_chain_completed"] and value["verification"]["release_status"] == "limited"
    assert not value["message"]["prescription"] and not value["flow"].get("prescription_reference")
    assert one("SELECT COUNT(*) AS n FROM conversation_diagnostics WHERE run_id=? AND kind='source_repair_unavailable'",
               (value["run_id"],))["n"] == 1
