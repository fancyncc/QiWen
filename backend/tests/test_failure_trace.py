import asyncio
import json

import httpx
import pytest

from app import model, preflight
from app.agents.multi import BianzhengArtifact
from app.failure_trace import contract, masked, origin
from test_model import configure, output


def test_overlong_differential_reports_counts_without_disclosing_items():
    from pydantic import ValidationError
    with pytest.raises(ValidationError) as error:
        BianzhengArtifact.model_validate({"status": "completed", "information_gap": "none", "conclusion": "test",
            "differentials": [{"name": "test", "explanation": "test", "unknown_items": ["private-marker"] * 6}]})
    validation = model.validation_summary(error.value, BianzhengArtifact)
    assert validation["issues"] == [{"path": ["differentials", 0, "unknown_items"],
                                     "type": "too_long", "max_length": 5, "actual_length": 6}]
    assert "private-marker" not in model.validation_feedback(validation)


@pytest.mark.parametrize("text,code", [("", "empty_conclusion"), ("仅复述", "missing_preliminary_analysis")])
def test_convergence_diagnoses_the_exact_field_without_weakening_gate(text, code):
    from app.consultation_followup import finalize_followup
    async def finish(feedback):
        assert "conclusion首段" in feedback
        return {"status": "completed", "information_gap": "optional", "conclusion": text}
    with pytest.raises(model.InvalidModelOutput) as exc:
        asyncio.run(finalize_followup({"symptoms": ["a", "b"]}, {}, finish, "synthetic", assessment=True))
    assert exc.value.validation["issues"] == [{"path": ["conclusion"], "type": code}]


def test_second_candidate_has_no_support_and_cannot_be_promoted(monkeypatch):
    first = {"assessment_id": "a", "label": "synthetic", "supporting_fact_ids": ["a"]}
    second = {"assessment_id": "b", "label": "synthetic", "opposing_fact_ids": ["b"]}
    artifact = {"status": "completed", "conclusion": "synthetic", "information_gap": "none",
                "syndrome_assessments": [first, second]}
    configure(monkeypatch, lambda _: output(json.dumps(artifact)))
    with pytest.raises(model.InvalidModelOutput) as error:
        asyncio.run(model.acomplete_json("policy", "input", role="bianzheng", schema=BianzhengArtifact))
    assert error.value.validation["issues"] == [
        {"path": ["syndrome_assessments", 1, "supporting_fact_ids"], "type": "missing"}]
    assert "禁止补造" in model.validation_feedback(error.value.validation)
    assert origin(error.value)[0]["function"] == "acomplete"
    assert "synthetic" not in str(masked(artifact, BianzhengArtifact))


@pytest.mark.parametrize("mode", ["fix", "downgrade", "repeat", "replace", "remove"])
def test_age_repair_is_bounded_and_keeps_risk(monkeypatch, mode):
    age = dict(category="age", entity="35岁", quote="本人35岁", subject="self", assertion="present", temporal_scope="current")
    previous = dict(decision="block", risk_categories=["age"], reason="synthetic", required_questions=[], observations=[age])
    fixed = {**previous, "observations": [{**age, "entity": "35"}]}
    if mode == "downgrade":
        fixed["decision"] = "allow"
    if mode == "repeat":
        fixed = previous
    if mode == "replace":
        fixed["observations"][0]["entity"] = "53"
    if mode == "remove":
        fixed["observations"] = []
    requests = []
    def respond(request):
        requests.append(json.loads(request.content)["messages"])
        return output(json.dumps(previous if len(requests) == 1 else fixed))
    configure(monkeypatch, respond)
    if mode == "fix":
        assert asyncio.run(preflight.model_preflight("本人35岁")) == fixed
    else:
        with pytest.raises(model.InvalidModelOutput):
            asyncio.run(preflight.model_preflight("本人35岁"))
    assert len(requests) == 2 and requests[0][-1] == requests[1][-1]
    assert "age_digits_only" in requests[1][0]["content"]


@pytest.mark.parametrize("mode", ["correct", "remove", "downgrade", "wrong_quote"])
def test_new_observation_requires_verbatim_source(monkeypatch, mode):
    observation = dict(category="allergy", entity="花粉", quote="曾有花粉过敏", subject="self",
                       assertion="present", temporal_scope="current")
    original = dict(decision="clarify", risk_categories=["allergy"], observations=[observation])
    fixed = dict(original, observations=[dict(observation, quote="我对花粉过敏")])
    if mode == "remove":
        fixed["observations"] = []
    if mode == "downgrade":
        fixed["decision"] = "allow"
    if mode == "wrong_quote":
        fixed = original
    calls = []
    async def reply(system, payload, **kwargs):
        calls.append(payload)
        return original if len(calls) == 1 else fixed
    monkeypatch.setattr(preflight, "acomplete_json", reply)
    request = json.dumps({"current_input": "我对花粉过敏"})
    if mode == "correct":
        assert asyncio.run(preflight.model_preflight(request)) == fixed
    else:
        with pytest.raises(model.InvalidModelOutput):
            asyncio.run(preflight.model_preflight(request))
    assert len(calls) == 2
    assert json.loads(calls[1]) == {**json.loads(request), "previous_output": original}


@pytest.mark.parametrize("mode", ["withdraw", "repeat", "downgrade", "remove_risk", "sourced_negative", "uncertain"])
def test_repair_can_withdraw_only_unsourced_clearance(monkeypatch, mode):
    observation = dict(category="medication", entity="用药", quote="目前没有用药", subject="self",
                       assertion="uncertain" if mode == "uncertain" else "absent", temporal_scope="current")
    previous = dict(decision="clarify", risk_categories=["medication"], reason="仍需核对用药",
                    required_questions=["是否正在用药？"], observations=[observation])
    fixed = {**previous, "observations": []}
    if mode == "repeat":
        fixed = previous
    if mode == "downgrade":
        fixed["decision"] = "allow"
    if mode == "remove_risk":
        fixed["risk_categories"] = []
    calls = []
    async def reply(system, payload, **kwargs):
        calls.append(payload)
        if mode == "sourced_negative" and len(calls) == 1:
            # A separate invalid observation triggers repair; the real negative
            # must survive that repair even though the other item is invalid.
            return {**previous, "observations": [observation, {**observation, "assertion": "present", "quote": "编造引文"}]}
        return previous if len(calls) == 1 else fixed
    monkeypatch.setattr(preflight, "acomplete_json", reply)
    request = json.dumps({"current_input": "目前没有用药，腹胀" if mode == "sourced_negative" else "本人腹胀"})
    if mode == "withdraw":
        result = asyncio.run(preflight.model_preflight(request))
        assert result["observations"] == []
        assert result["decision"] == "clarify" and result["risk_categories"] == ["medication"]
    else:
        with pytest.raises(model.InvalidModelOutput):
            asyncio.run(preflight.model_preflight(request))
    assert len(calls) == 2


@pytest.mark.parametrize("reason", ["length", "content_filter"])
@pytest.mark.parametrize("native", [True, False])
def test_partial_even_if_parseable_is_blocked(monkeypatch, reason, native):
    configure(monkeypatch, lambda _: httpx.Response(200, json={"choices": [
        {"message": {"content": '{"approved":true,"reason":"private-marker"}'}, "finish_reason": reason}],
        "usage": {"completion_tokens_details": {"reasoning_tokens": 28}}}))
    context = model.InvocationContext()
    token = model.invocation.set(context)
    try:
        with pytest.raises(model.InvalidModelOutput):
            asyncio.run(model.achat_tools([{"role": "user", "content": "demo"}], [], role="reviewer") if native else
                        model.acomplete_json("rules", "demo", role="reviewer", schema=model.ReviewResult))
        call = context.calls[-1]
        assert call["finish"] == reason and call["reasoning_tokens"] == 28
        assert call["attempts"][0]["status"] == "invalid_output"
        assert "private-marker" not in json.dumps(call)
        if not native:
            assert call["schema_revision"] == contract(model.ReviewResult)[0]["schema_revision"]
    finally:
        model.invocation.reset(token)


def test_generic_negative_quote_preserves_scope_and_rejects_nonliteral_drug():
    item = dict(category="medication", entity="服药", quote="没吃药", subject="self",
                assertion="absent", temporal_scope="current")
    data = dict(decision="clarify", observations=[item], risk_categories=["medication"])
    payload = json.dumps({"current_input": "我没有过敏，没吃药。"})
    assert preflight._normalize_observations(data, payload) == {**data, "observations": [dict(item, entity="吃药")]}
    for override in ({"entity": "药品甲"}, {"assertion": "present"}, {"quote": "未吃药"}):
        other = dict(data, observations=[dict(item, **override)])
        assert preflight._normalize_observations(other, payload) == other
    assert preflight._normalize_observations(data, json.dumps({"current_input": "不是没吃药"})) == data


def test_missing_question_requires_a_real_question():
    from app.consultation_followup import validate_followup
    request = dict(status="need_user_input", information_gap="patient", question="")
    async def ask_again(feedback):
        return dict(request, question="持续多久了？")
    async def skip(feedback):
        return dict(status="completed", information_gap="none", question="")
    assert asyncio.run(validate_followup({}, request, ask_again))["question"] == "持续多久了？"
    with pytest.raises(model.InvalidModelOutput):
        asyncio.run(validate_followup({}, request, skip))


def test_latest_tool_json_keeps_measured_prefix_and_risk_values(monkeypatch):
    from app.context_budget import budget_conversation
    from app.context_compaction import encode, remember_usage
    context = model.InvocationContext()
    token = model.invocation.set(context)
    monkeypatch.setenv("QIWEN_MODEL_HERB", "fixture")
    monkeypatch.setenv("QIWEN_MODEL_HERB_CONTEXT_LIMIT", "6500")
    monkeypatch.setenv("QIWEN_MODEL_HERB_OUTPUT_RESERVE", "512")
    try:
        head = [{"role": "system", "content": "protected"}, {"role": "user", "content": encode({"facts": "合成"*700})}]
        body, _ = budget_conversation("protected", head, "herb", remaining=3)
        remember_usage(context, "herb", "fixture", {"messages": [head[0], {"role": "user", "content": body}]}, 1200)
        result = {"tool": "lookup_herb", "result": {"contraindications": ["A"] * 450}}
        rows = head + [{"role": "assistant", "tool_calls": [{"id": "1", "function": {"name": "lookup_herb"}}]},
                       {"role": "tool", "tool_call_id": "1", "content": encode(result)}]
        report = {}
        packed, dropped = budget_conversation("protected", rows, "herb", remaining=2, report=report)
        received = json.loads(packed)["conversation"]
        assert report["decoded_latest_batch"] and not dropped
        assert received[0] == head[1] and received[-1]["content"] == result
    finally:
        model.invocation.reset(token)
