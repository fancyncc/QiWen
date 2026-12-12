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
