"""Small follow-up inputs must not fail because of JSON envelope overhead."""
import asyncio
import copy
import json

import pytest
from pydantic import BaseModel, Field

from app import model
from app.agents.runtime import EmptyArgs, ToolSpec, run_agent_graph
from app.context import ContextBudgetError
from app.context_budget import budget_conversation, budget_request, estimate
from test_model import configure, output


def test_lossless_compaction_precedes_latest_tool_or_patient_removal(monkeypatch):
    monkeypatch.setenv('QIWEN_MODEL_CONTEXT_LIMIT', '32768')
    monkeypatch.setenv('QIWEN_MODEL_OUTPUT_RESERVE', '4096')
    task = {'current_message': '1.大便偏稀\n2.有恶心胸闷\n3.怕冷',
            'facts': [{'id': f'synthetic-{i:036d}', 'source': {'message_id': 'synthetic-answer', 'quote': '没有发热' if i == 0 else '怕冷'},
                       'assertion': 'absent' if i == 0 else 'present', 'allowed_usages': ['opposition'] if i == 0 else ['support', 'opposition']}
                      for i in range(12)],
            'allergies': ['合成过敏原'], 'unknown': ['舌象未知'], 'fixed_rules': 'rules'}
    messages = [{'role': 'user', 'content': json.dumps(task, ensure_ascii=False)}]
    system = 'synthetic contract ' * 600
    # Place the first request just below the real default dispatch threshold.
    empty = json.dumps({'conversation': messages, 'remaining_decision_rounds': 6}, ensure_ascii=False, separators=(',', ':'))
    used = estimate({'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': empty}], 'tools': []})
    system += 'x' * (27800 - used)
    budget_conversation(system, messages, 'bianzheng', remaining=6)
    tool = {'status': 'success', 'result': {'profile': {'allergies': ['合成过敏原']}, 'references': ['source-' + str(i) for i in range(30)]}}
    messages += [{'role': 'assistant', 'tool_calls': [{'id': 'profile', 'function': {'name': 'get_patient_profile', 'arguments': '{}'}}]},
                 {'role': 'tool', 'tool_call_id': 'profile', 'content': json.dumps(tool, ensure_ascii=False)}]
    original = copy.deepcopy(messages)
    payload, dropped = budget_conversation(system, messages, 'bianzheng', remaining=5)
    packed = json.loads(payload)
    assert packed['content_encoding'].startswith('json_values')
    assert packed['conversation'][0]['content'] == task
    assert packed['conversation'][-1]['content'] == tool
    assert not dropped and messages == original
    _, _, info = budget_request([{'role': 'system', 'content': system}, {'role': 'user', 'content': payload}], [], 'bianzheng')
    assert info['estimated_input_tokens'] <= 32768 - 4096 - 512


def test_genuinely_oversized_required_content_still_fails_with_size_diagnostics(monkeypatch):
    monkeypatch.setenv('QIWEN_MODEL_CONTEXT_LIMIT', '1024')
    monkeypatch.setenv('QIWEN_MODEL_OUTPUT_RESERVE', '128')
    with pytest.raises(ContextBudgetError) as exc:
        budget_conversation('instructions', [{'role': 'user', 'content': '必要患者原文' * 1000}], 'bianzheng', remaining=2)
    assert exc.value.details['required_input_bytes'] > exc.value.details['available_input_bytes']
    assert exc.value.details['unit'] == 'utf8_byte_upper_bound'
    assert '分批上传' not in exc.value.public_message


def test_final_request_has_one_schema_and_no_attempt_telemetry(monkeypatch):
    class Report(BaseModel):
        status: str
        result: int = Field(description='UNIQUE-FINAL-CONTRACT-SENTINEL')
    requests = []
    def handler(request):
        payload = json.loads(request.content)
        requests.append(payload)
        system = payload['messages'][0]['content']
        assert system.count('UNIQUE-FINAL-CONTRACT-SENTINEL') == 1
        assert 'PRESERVED-CLINICAL-RULE' in system
        if len(requests) == 1:
            return output(json.dumps({'tool': 'read_synthetic', 'arguments': {}, 'final': None}))
        conversation = json.loads(payload['messages'][1]['content'])['conversation']
        result = json.loads(conversation[-1]['content'])
        assert result['result'] == {'value': 3} and result['status'] == 'success'
        assert not {'attempts', 'started_at', 'elapsed_ms', 'tool_version'} & result.keys()
        return output(json.dumps({'status': 'completed', 'result': 3}))
    configure(monkeypatch, handler)
    token = model.invocation.set(model.InvocationContext(tool_protocol='json'))
    try:
        result = asyncio.run(run_agent_graph(name='合成容量验证', role='knowledge', task='small reply', state={},
            tools=[ToolSpec('read_synthetic', 'read', EmptyArgs, lambda *_: {'value': 3})], output_schema=Report,
            mock_planner=lambda *_: None, max_steps=2, system_rules='PRESERVED-CLINICAL-RULE'))
        assert result.output['result'] == 3
        assert len(result.observations[0]['attempts']) == 1
    finally:
        model.invocation.reset(token)
    assert len(requests) == 2

def test_three_formula_calls_share_space_and_only_visible_rows_can_be_cited(monkeypatch):
    from app.stage_acceptance import evaluate_stage
    from app.agents.multi import FormulaArtifact
    from app.agents.tools import FORMULA_TOOL, HERB_TOOL, DOSAGE_TOOL, COMPATIBILITY_TOOL
    from app.agents import runtime
    monkeypatch.setattr("app.db.one", lambda *_: None)

    monkeypatch.setenv("QIWEN_MODEL_FORMULA_CONTEXT_LIMIT", "32768")
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_OUTPUT_RESERVE", "4096")
    patient = {"facts": "原" * 4900, "denied": ["合成否认"], "allergies": ["合成过敏原"]}
    rows = [{"name": str(i), "indication": "x" * 1850, "contraindications": "保留禁忌",
             "herbs": [{"name": "合成药", "source_ids": [f"ref-{i}"]}]} for i in range(8)]
    async def lookup(spec, state, args):
        return {"formulas": rows[:1] if args["query"] == "first" else rows[1:], "warning": "保留警告"}
    monkeypatch.setattr(runtime, "_execute_tool", lookup)
    sent = []
    def handler(request):
        body = json.loads(request.content)
        assert estimate({"messages": body["messages"], "tools": []}) <= 28160
        data = json.loads(body["messages"][1]["content"])["conversation"]
        sent.append(data)
        if len(sent) == 1:
            return output(json.dumps({"tool_calls": [{"name": "search_formulas", "arguments": {"query": q}}
                                                     for q in ("first", "second", "third")]}))
        assert data[0]["content"] == patient
        assert len(data[1]["tool_calls"]) == 3
        assert [m["tool_call_id"] for m in data[2:]] == [c["id"] for c in data[1]["tool_calls"]]
        a, b, c = [m["content"]["result"] for m in data[2:]]
        assert a["formulas"] == rows[:1] and b["formulas"][0] == rows[1]
        assert b["warning"] == "保留警告" and "7" in b["omitted_evidence_ids"]
        assert c["same_result_as_tool_call_id"] == data[3]["tool_call_id"]
        return output(json.dumps({"status": "completed", "information_gap": "evidence", "evidence_ids": ["ref-0"]}))

    configure(monkeypatch, handler)
    ctx = model.InvocationContext(tool_protocol="json")
    token = model.invocation.set(ctx)
    try:
        run = asyncio.run(run_agent_graph(name="方剂 Agent", role="formula", task=json.dumps(patient, ensure_ascii=False),
            state={"architecture_version": "test"}, tools=[FORMULA_TOOL, HERB_TOOL, DOSAGE_TOOL, COMPATIBILITY_TOOL],
            output_schema=FormulaArtifact, mock_planner=lambda *_: None, max_steps=8))
    finally:
        model.invocation.reset(token)
    assert len(sent) == 2 and ctx.calls[-1]["budget"]["capacity_final_round"]
    assert run.observations[-1]["result"]["formulas"] == rows[1:]
    assert run.visible == ctx.stage_visible["formula"]
    receipt = evaluate_stage("formula", {}, {"plan": rows[-1], "evidence_ids": ["ref-7"]},
                             observations=run.observations, visible_observations=run.visible)
    assert {"unknown_plan_source", "unknown_evidence_reference"} <= set(receipt["reasons"])


def test_native_formula_batch_keeps_complete_rows_and_original_messages(monkeypatch):
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_CONTEXT_LIMIT", "6500")
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_OUTPUT_RESERVE", "512")
    rows = [{"name": str(i), "contraindications": "x" * 1400} for i in range(6)]
    messages = [{"role": "system", "content": "contract"}, {"role": "user", "content": "patient"},
                {"role": "assistant", "tool_calls": [{"id": "a"}, {"id": "b"}]}]
    for key in ("a", "b"):
        messages.append({"role": "tool", "tool_call_id": key, "content": json.dumps(
            {"tool": "search_formulas", "status": "success", "result": {"formulas": rows}})})
    original = copy.deepcopy(messages)
    packed, _, budget = budget_request(messages, [], "formula")
    result = json.loads(packed[-2]["content"])["result"]
    assert result["formulas"] == rows[:3] and result["omitted_evidence_ids"] == ["3", "4", "5"]
    assert json.loads(packed[-1]["content"])["result"] == {"same_result_as_tool_call_id": "a"}
    assert messages == original and not budget["dropped_tool_call_ids"]


def test_herb_batch_fits_without_trimming_risk_or_dose(monkeypatch):
    from app.agents import runtime, tools
    from app.agents.multi import HerbReviewArtifact
    from app.context_budget import tool_views

    monkeypatch.setattr("app.db.one", lambda *_: None)
    monkeypatch.setenv("QIWEN_MODEL_HERB_CONTEXT_LIMIT", "32768")
    monkeypatch.setenv("QIWEN_MODEL_HERB_OUTPUT_RESERVE", "4096")
    records = {str(i): {"name": str(i), "contraindications": "风险" * 95,
                        "structured_dosage": {"min": None, "max": None},
                        "source_ids": [f"source-{i}"]} for i in range(8)}

    async def lookup(spec, state, args):
        return records[args["name"]]

    def handler(request):
        body = json.loads(request.content)
        data = json.loads(body["messages"][1]["content"])["conversation"]
        assert estimate({"messages": body["messages"], "tools": []}) <= 28160
        if len(data) == 1:
            return output(json.dumps({"tool_calls": [{"name": "lookup_herb", "arguments": {"name": key}}
                                                     for key in records]}))
        assert [item["result"] for item in tool_views(data)] == list(records.values())
        return output(json.dumps({"status": "revise", "information_gap": "evidence"}))

    configure(monkeypatch, handler)
    monkeypatch.setattr(runtime, "_execute_tool", lookup)
    ctx = model.InvocationContext(tool_protocol="json")
    token = model.invocation.set(ctx)
    try:
        run = asyncio.run(run_agent_graph(name="本草 Agent", role="herb", task="x" * 16000,
            state={}, tools=[tools.PROFILE_TOOL, tools.HERB_TOOL, tools.DOSAGE_TOOL,
                             tools.COMPATIBILITY_TOOL, tools.USER_RISK_TOOL],
            output_schema=HerbReviewArtifact, mock_planner=lambda *_: None, max_steps=12))
    finally:
        model.invocation.reset(token)
    assert run.output["status"] == "revise" and len(run.visible) == 8
    assert ctx.calls[-1]["budget"]["capacity_final_round"]


@pytest.mark.parametrize("select_tool", [True, False])
def test_oversized_first_request_splits_contracts_without_skipping_validation(monkeypatch, select_tool):
    class Report(BaseModel):
        status: str = Field(description="FINAL-CONTRACT" + "x" * 3650)

    task = "本轮原文和来源" + "y" * 3500
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_CONTEXT_LIMIT", "10000")
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_OUTPUT_RESERVE", "512")
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        system, user = [item["content"] for item in body["messages"]]
        conversation = json.loads(user)["conversation"]
        assert conversation[0]["content"] == task
        assert estimate({"messages": body["messages"], "tools": []}) <= 8976
        if len(requests) == 1:
            assert "FINAL-CONTRACT" not in system and "read_source" in system
            assert "parameters" in system and "返回契约" in system
            calls = [{"name": "read_source", "arguments": {}}] if select_tool else []
            return output(json.dumps({"tool_calls": calls}))
        assert "FINAL-CONTRACT" in system and "read_source" not in system
        assert (conversation[-1]["role"] == "tool") == select_tool
        return output(json.dumps({"status": "completed"}))

    configure(monkeypatch, handler)
    ctx = model.InvocationContext(tool_protocol="json")
    token = model.invocation.set(ctx)
    try:
        run = asyncio.run(run_agent_graph(name="首请求", role="formula", task=task, state={},
            tools=[ToolSpec("read_source", "read", EmptyArgs, lambda *_: {"value": 1})],
            output_schema=Report, mock_planner=lambda *_: None, max_steps=6))
    finally:
        model.invocation.reset(token)
    assert run.output == {"status": "completed"} and len(run.observations) == int(select_tool)
    assert ctx.calls[0]["budget"]["capacity_tool_selection"]
    assert len(requests) == ctx.agent_decisions["formula"] == 2


def test_clinical_handoff_keeps_decision_inputs_and_full_workflow_record():
    from app.agents.multi import _clinical_task
    task = {"purpose": "repair", "expert": "formula", "goal_text": "核对候选",
            "issue_ids": ["issue"], "evidence_ids": ["source"]}
    full = {**task, "dispatch_id": "workflow-only", "scope_sha256": "hash",
            "handoff_context": {"original_query": "原文", "fact_ids": ["fact"]}}
    snapshot = copy.deepcopy(full)
    assert _clinical_task({"stage_task": full}) == task
    assert full == snapshot


@pytest.mark.parametrize("role", ["formula", "herb"])
def test_clinical_task_keeps_patient_and_profile_once(monkeypatch, role):
    from app.agents import multi
    from app.context import clinical_context

    state = {"message": "已补充一轮", "profile": {"allergies": ["合成过敏原"]},
             "diagnosis": "合成鉴别条件" * 180, "stage_task": {
                 "goal_text": "合成任务", "dispatch_id": "internal-dispatch",
                 "handoff_context": {"original_query": "已补充一轮", "fact_ids": ["id"] * 256}}}
    expected = clinical_context(state)

    class Captured(Exception):
        pass

    async def inspect(**kwargs):
        task = json.loads(kwargs["task"])
        assert kwargs["state"] is state
        assert task["patient_context"] == expected
        assert kwargs["task"].count("合成过敏原") == 1
        assert task["stage_task"] == {"goal_text": "合成任务"}
        assert "internal-dispatch" not in kwargs["task"]
        if role == "formula":
            assert task["diagnosis"] == state["diagnosis"]
        raise Captured()

    monkeypatch.setattr(multi, "run_agent_graph", inspect)
    with pytest.raises(Captured):
        asyncio.run((multi.formula_agent if role == "formula" else multi.herb_agent)(state))
