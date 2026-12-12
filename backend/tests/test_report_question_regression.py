"""Regressions for the reported 2026-12-12 live failure; no paid model calls."""
import asyncio
import json
import time

import pytest
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ValidationError

from app import model
from app.agents.results import success_fields
from app.agents.tools import search_classics, SearchArgs
from app.clinical_output import BasisClaim
from app.db import one, all_rows
from app.query_understanding import rule_parse
from test_conversation_context import account, chat
from test_tool_recovery import run_scenario


@pytest.mark.parametrize('text', [
    '浑身无力，头晕，没有胃口，这是什么问题',
    '胸痛、呼吸困难，这是什么问题',
    '我最近头晕是什么原因',
    '母亲没有胃口，这是什么问题',
])
def test_report_with_diagnostic_question_stays_clinical(text):
    parsed = rule_parse({'message': text})
    assert [a.type for a in parsed.dialogue_acts] == ['REPORT_SYMPTOM']


@pytest.mark.parametrize('text', ['什么是头晕', '头晕是什么意思', '如果头晕没有胃口，这是什么问题'])
def test_definition_and_hypothetical_do_not_become_patient_facts(text):
    assert all(a.type == 'ASK_KNOWLEDGE' for a in rule_parse({'message': text}).dialogue_acts)


def test_original_query_retains_three_symptoms_and_self_scope(account):
    value = chat(account, '浑身无力，头晕，没有胃口，这是什么问题')
    state = json.loads(one('SELECT state FROM thread_safety_state WHERE thread_id=?', (value['thread_id'],))['state'])
    assert state['subject'] == 'self'
    assert {'乏力', '眩晕', '食欲不振'} <= {f['symptom'] for f in state['symptom_facts']}
    tasks = all_rows('SELECT task_type FROM conversation_query_tasks WHERE run_id=?', (value['run_id'],))
    assert tasks and all(t['task_type'] != 'ASK_KNOWLEDGE' for t in tasks)


def test_urgent_report_with_diagnostic_question_cannot_enter_knowledge(account):
    value = chat(account, '胸痛、呼吸困难，这是什么问题')
    trace = value.get('trace', value.get('message', {}).get('trace', {}))
    assert trace.get('stop_reason', {}).get('code') == 'safety_restricted'
    assert not all_rows("SELECT task_id FROM consultation_tasks WHERE run_id=? AND expert='formula'", (value['run_id'],))


def test_terminal_retrieval_does_not_run_planner_or_consume_evidence_round(monkeypatch):
    async def forbidden(*_args, **_kwargs):
        raise AssertionError('planner must not run after terminal retrieval')
    monkeypatch.setattr('app.evidence_planning.enrich_plan', forbidden)
    context = model.InvocationContext()
    context.retrieval_terminal = 'timeout'
    context.retrieval_deadline = time.monotonic() - 1
    async def scenario():
        token = model.invocation.set(context)
        try:
            return await search_classics({'message': '头晕', 'identity_mode': 'knowledge'}, SearchArgs(query='头晕'))
        finally:
            model.invocation.reset(token)
    result = asyncio.run(scenario())
    assert result['status'] == 'timeout'
    assert not context.evidence_rounds
    assert success_fields(result) == {'outcome': 'dependency_unavailable', 'error_code': 'timeout', 'retryable': False}


@pytest.mark.parametrize('status,outcome', [('timeout', 'dependency_unavailable'), ('evidence_budget_exhausted', 'evidence_budget_exhausted')])
def test_nonretryable_retrieval_is_failure_and_never_no_match(status, outcome):
    result = {'documents': [], 'status': status, 'retrieval_trace': {'outcome': status, 'retryable': False}}
    (first, _), context = run_scenario(lambda _state, _args: result)
    assert first['status'] == 'failed' and first['outcome'] == outcome
    assert first['retry_count'] == 0 and context.budget.used['tool_calls'] == 1


def test_basis_constraint_is_visible_to_model_and_repair_feedback():
    invalid = {'statement': '无引用断言', 'supporting_fact_ids': [], 'opposing_fact_ids': [], 'evidence_ids': []}
    schema = model.schema_for_model(BasisClaim)
    assert list(Draft202012Validator(schema).iter_errors(invalid))
    try:
        BasisClaim.model_validate(invalid)
    except ValidationError as exc:
        summary = model.validation_summary(exc, BasisClaim)
    else:
        raise AssertionError('missing references accepted')
    assert summary['issues'][0]['rule'] == 'missing_basis_reference'
    assert 'clinical_basis' in model.validation_feedback(summary)
    assert not list(Draft202012Validator(schema).iter_errors({**invalid, 'supporting_fact_ids': ['actual-fact']}))


def test_slow_optional_planner_leaves_budget_for_actual_retrieval(monkeypatch):
    from app import evidence_planning
    monkeypatch.setattr(model, 'MODEL_MODE', 'openai_compatible')
    monkeypatch.setattr(evidence_planning, 'PLANNER_TIMEOUT_SECONDS', .01)
    async def slow(*_args, **_kwargs):
        await asyncio.sleep(1)
        raise AssertionError('planner deadline did not cancel')
    monkeypatch.setattr(model, 'acomplete_json', slow)
    state = {'message': '头晕是什么意思', 'identity_mode': 'knowledge'}
    need = evidence_planning.requirement(state, state['message'])
    result = asyncio.run(evidence_planning.enrich_plan(state, {'keyword_query': '头晕'}, need))
    assert result['keyword_query'] == '头晕'
    assert result['evidence_requirement'] == need.model_dump()


def test_controlled_model_receives_constraint_and_exact_repair_rule(monkeypatch):
    from app.agents.runtime import run_agent_graph
    from test_model import configure, output
    class Report(BaseModel):
        clinical_basis: list[BasisClaim]
    requests = []
    def handler(request):
        payload = json.loads(request.content)
        requests.append(payload)
        assert 'minItems' in payload['messages'][0]['content']
        if len(requests) == 1:
            return output(json.dumps({'clinical_basis': [{'statement': '无依据', 'evidence_ids': []}]}))
        assert 'missing_basis_reference' in json.dumps(payload['messages'], ensure_ascii=False)
        assert 'clinical_basis可为[]' in json.dumps(payload['messages'], ensure_ascii=False)
        return output(json.dumps({'clinical_basis': []}))
    configure(monkeypatch, handler)
    monkeypatch.setattr(model, 'TOOL_PROTOCOL', 'auto')
    result = asyncio.run(run_agent_graph(name='受控格式校验', role='knowledge', task='没有可用证据', state={},
        tools=[], output_schema=Report, mock_planner=lambda *_: None, max_steps=3))
    assert result.output == {'clinical_basis': []}
    assert len(requests) == 2
