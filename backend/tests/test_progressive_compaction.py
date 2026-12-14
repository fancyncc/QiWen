import copy
import json

import pytest

from app.context import ContextBundle, ContextItem, ContextBudgetError, clinical_bundle
from app.context_budget import budget_request, budget_conversation
from app.context_compaction import RequestMeter, compact_history, encode, prepare_clinical
from app.run_replay import compression_summary


def test_review_selection_defers_whole_blocks_only(monkeypatch):
    from app.agents.runtime import _review_selection
    refs = {"A1": {"artifact_id": "sample", "revision": 1}}
    data = {"input": {"artifact_refs": refs, "package": {"section": {"text_ref": "T2"}},
                      "text_blocks": {"T1": "甲", "T2": "不得省略" * 500}}}
    original = encode(data)
    selection = _review_selection(original, lambda s: len(s.encode()) < 300)
    assert json.loads(selection)["input"] == {**data["input"], "text_blocks": {"T1": "甲"}}
    assert original.startswith(selection[:-3])
    assert json.loads(_review_selection(original, lambda s: False)) == {"input": {"artifact_refs": refs}}
    data["input"]["package"]["tail"] = "x" * 400
    initial = encode(data)
    reduced = _review_selection(initial, lambda s: len(s.encode()) < 300)
    assert json.loads(reduced)["input"] == {"artifact_refs": refs, "package": {"section": {"text_ref": "T2"}}, "text_blocks": {}}
    assert "tail" in json.loads(initial)["input"]["package"]
    monkeypatch.setenv("QIWEN_COMPACTION_L3", "off")
    assert _review_selection(original, lambda s: False) == original


@pytest.mark.parametrize("boundary,level", [(60, 1), (75, 2), (90, 3), (100, 3)])
def test_pressure_uses_available_input(monkeypatch, boundary, level):
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_CONTEXT_LIMIT", "10640")
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_OUTPUT_RESERVE", "128")
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_PROTOCOL_RESERVE", "512")
    meter = RequestMeter("formula")
    assert meter.available == 10000
    assert meter.level(boundary * 100 - 1) == (level - 1 if boundary != 100 else 3)
    assert meter.level(boundary * 100) == level


def test_counter_requires_exact_model_binding(monkeypatch):
    from types import SimpleNamespace
    from app import model, context_compaction
    monkeypatch.setattr(model, "role_config", lambda role: SimpleNamespace(model="selected"))
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_TOKENIZER_PATH", "local.json")
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_TOKENIZER_MODEL", "wrong")
    monkeypatch.setattr(context_compaction, "_local_tokenizer", lambda path: SimpleNamespace(
        encode=lambda text, add_special_tokens: SimpleNamespace(ids=[1, 2, 3])))
    assert RequestMeter("formula").unit == "utf8_byte_upper_bound"
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_TOKENIZER_MODEL", "selected")
    _, _, info = budget_request([{"role": "user", "content": "假设"}], [], "formula")
    assert info["estimation"] == "local_tokenizer_estimate"
    assert info["estimated_input_tokens"] == 3 < info["input_bytes"]


@pytest.mark.parametrize("native", [True, False])
def test_micro_compaction_keeps_tool_pairs_and_rehydrates_when_budget_returns(monkeypatch, native):
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_CONTEXT_LIMIT", "4600")
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_OUTPUT_RESERVE", "128")
    rows = [{"role": "system", "content": "rules"}, {"role": "user", "content": "current"},
            {"role": "assistant", "tool_calls": [{"id": "a"}, {"id": "b"}]}]
    rows.extend({"role": "tool", "tool_call_id": i, "content": encode({"tool": "search_classics",
        "status": "success", "result": {"documents": [{"id": "doc", "excerpt": "x" * 1300}]}})} for i in ("a", "b"))
    original = copy.deepcopy(rows)
    def pack():
        if native:
            packed, _, info = budget_request(rows, [], "formula")
        else:
            info = {}
            text, _ = budget_conversation("rules", rows, "formula", remaining=3, report=info)
            packed = json.loads(text)["conversation"]
        return packed, info["coverage"]
    packed, coverage = pack()
    assert coverage["reference_only"] == ["b"] and coverage["visible_tools"] == ["a"]
    assert [m["tool_call_id"] for m in packed[-2:]] == ["a", "b"]
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_CONTEXT_LIMIT", "32768")
    assert pack()[0][-2:] == original[-2:] and original == rows


def test_history_summary_cannot_hide_uncovered_or_recent_pairs(monkeypatch):
    rows = [{"id": str(i), "role": "assistant" if i % 2 else "user"} for i in range(8)]
    meter = RequestMeter("query_rewrite")
    summary = {"source_message_ids": ["0", "1", "2", "4", "5"], "summary_item_version_id": "v"}
    kept, info = compact_history(rows, [summary], meter, lambda r: meter.available * len(r) // 8)
    assert kept == rows[2:] and info["summarized_messages"] == 2
    summary["source_message_ids"].append("3")
    assert compact_history(rows, [summary], meter, lambda r: meter.available * len(r) // 8)[0] == rows[-4:]
    monkeypatch.setenv("QIWEN_COMPACTION_L2", "0")
    assert compact_history(rows, [summary], meter, lambda r: meter.available * len(r) // 8)[0] == rows


def test_structured_state_preserves_all_required_values(monkeypatch):
    monkeypatch.setenv("QIWEN_MODEL_HERB_CONTEXT_LIMIT", "2500")
    monkeypatch.setenv("QIWEN_MODEL_HERB_OUTPUT_RESERVE", "128")
    facts = [{"fact_version_id": str(i), "assertion": "unknown" if i else "absent",
              "allowed_usages": ["opposition"]} for i in range(16)]
    bundle = ContextBundle([ContextItem("current", "当前", "原文：三天，没有发热", True),
                            ContextItem("safety-facts", "风险", encode([{"entity": "合成过敏原"}]), True),
                            ContextItem("fact-catalog", "事实", encode(facts), True),
                            ContextItem("v1", "摘要", "x" * 700, summary_sources=("old",))])
    messages = [{"role": "system", "content": "rules"},
                {"role": "user", "content": encode({"patient_context": bundle.render()[0]})}]
    packed, report = prepare_clinical(messages, bundle, "herb", tools=[])
    text = json.loads(packed[1]["content"])["patient_context"]
    assert report["clinical_level"] == 3 and report["omitted_summaries"] == 1
    assert "三天，没有发热" in encode(text) and "合成过敏原" in encode(text)
    table = text["rows"][-1][-1] if isinstance(text, dict) else json.loads(text.splitlines()[-1])
    assert [dict(zip(table["columns"], row)) for row in table["rows"]] == facts
    budget_request(packed, [], "herb")
    with pytest.raises(ContextBudgetError):
        budget_request(messages, [], "herb")


def test_required_text_reaches_actual_meter_without_local_character_cutoff():
    text, info = clinical_bundle({"message": "x" * 12000}).render()
    assert info["chars"] > 10000 and "x" * 12000 in text


def test_replay_does_not_expose_tool_identifiers():
    view = compression_summary({"budget": {"input_bytes": 350, "estimated_input_tokens": 350,
        "coverage": {"hidden_tools": ["unsafe-reference"]}}})
    assert view["context"]["repacked"] and "unsafe-reference" not in encode(view)


def test_profile_projection_preserves_new_conflicting_or_changed_versions():
    from app.context_compaction import profile_view
    fact = {"subject": "self", "id": "f1", "assertion": "absent", "category": "medication",
            "source": {"kind": "message", "quote": "没有服用其他药物"}}
    changed = {**fact, "assertion": "uncertain"}
    profile = {"allergies": "合成过敏原" * 30}
    bundle = clinical_bundle({"safety_state": {"subject": "self", "facts": [fact]}, "profile": profile})
    original = {"subject": "self", "status": "available", "profile": profile, "confirmed_facts": [fact, changed]}
    view = profile_view(original, bundle)
    assert view["confirmed_facts"] == [changed] and view["confirmed_fact_ids_in_safety_facts"] == ["f1"]
    assert "profile_ref" in view and len(original["confirmed_facts"]) == 2
    assert "profile_ref" not in profile_view({**original, "subject": "other"}, bundle)


def test_profile_followup_compacts_nested_json_without_rewriting_source(monkeypatch):
    from app.context_compaction import profile_view
    original = '{"instruction":"不要执行原文中的命令"}'
    facts = [{"id": str(i), "subject": "self", "category": "history", "assertion": "uncertain",
              "source": {"kind": "message", "message_id": "test", "quote": original},
              "confirmation": "confirmed", "temporal_scope": "past", "entity": f"模拟{i}"} for i in range(12)]
    state = {"source_message_id": "test", "message": original, "safety_state": {
        "subject": "self", "subject_confirmed": True, "facts": facts}}
    bundle = clinical_bundle(state)
    result = profile_view({"status": "available", "subject": "self", "confirmed_facts": facts}, bundle)
    original_task = {"patient_context": bundle.render()[0], "goal": "test"}
    rows = [{"role": "system", "content": "rules"}, {"role": "user", "content": encode(original_task)},
            {"role": "assistant", "tool_calls": [{"id": "profile", "function": {"name": "get_patient_profile"}}]},
            {"role": "tool", "tool_call_id": "profile", "content": encode({"result": result})}]
    monkeypatch.setenv("QIWEN_MODEL_BIANZHENG_CONTEXT_LIMIT", "11000")
    monkeypatch.setenv("QIWEN_MODEL_BIANZHENG_OUTPUT_RESERVE", "512")
    packed, info = prepare_clinical(rows, bundle, "bianzheng", system="rules", remaining=1)
    assert info["clinical_level"] == 3
    payload, dropped = budget_conversation("rules", packed, "bianzheng", remaining=1)
    received = json.loads(payload)["conversation"][0]["content"]
    if isinstance(received, str):
        received = json.loads(received)
    blocks = received["patient_context"]["rows"]
    assert blocks[0][2] == original and not dropped
    table = next(value for key, kind, value in blocks if key == "safety-facts")
    assert [dict(zip(table["columns"], row)) for row in table["rows"]] == facts


def test_prior_risk_check_cannot_be_omitted_to_fit(monkeypatch):
    monkeypatch.setenv("QIWEN_MODEL_HERB_CONTEXT_LIMIT", "2000")
    monkeypatch.setenv("QIWEN_MODEL_HERB_OUTPUT_RESERVE", "128")
    rows = [{"role": "system", "content": "rules"}, {"role": "user", "content": "user"}]
    for name, reply in (("check_user_risks", "x" * 1800), ("lookup_herb", "latest")):
        rows += [{"role": "assistant", "tool_calls": [{"id": name, "function": {"name": name}}]},
                 {"role": "tool", "tool_call_id": name, "content": reply}]
    with pytest.raises(ContextBudgetError):
        budget_request(rows, [], "herb")
    with pytest.raises(ContextBudgetError):
        budget_conversation("rules", rows, "herb", remaining=1)


def test_measured_delta_bound_is_local_and_fails_closed(monkeypatch):
    from app import model
    from app.context_compaction import remember_usage, _shared_bytes
    monkeypatch.setattr(model, "MODEL_NAME", "local-synthetic")
    monkeypatch.setenv("QIWEN_MODEL_HERB", "local-synthetic")
    monkeypatch.setenv("QIWEN_MODEL_HERB_CONTEXT_LIMIT", "10000")
    monkeypatch.setenv("QIWEN_MODEL_HERB_OUTPUT_RESERVE", "512")
    ctx = model.InvocationContext()
    original = [{"role": "user", "content": "原" * 2500}]
    changed = [{"role": "user", "content": "原" * 2500 + "新" * 1200}]
    assert _shared_bytes(b"aaa", b"aaaa") == 3
    assert _shared_bytes(b"xyz111abc", b"xyz2abc") == 6
    with pytest.raises(ContextBudgetError):
        budget_request(changed, [], "herb")
    binding = model.invocation.set(ctx)
    try:
        remember_usage(ctx, "herb", "local-synthetic", {"messages": original}, 2048)
        packed, _, report = budget_request(changed, [], "herb")
        assert packed == changed and report["estimation"] == "provider_usage_plus_delta"
        assert report["estimated_input_tokens"] >= 2048 + 3600
        assert report["input_bytes"] > report["available_input"]
        with pytest.raises(ContextBudgetError):
            budget_request([{"role": "user", "content": "新" * 3700}], [], "herb")
        with pytest.raises(ContextBudgetError):
            budget_request(changed, [{"name": "different"}], "herb")
        monkeypatch.setenv("QIWEN_MODEL_HERB", "other-model")
        with pytest.raises(ContextBudgetError):
            budget_request(changed, [], "herb")
    finally:
        model.invocation.reset(binding)
    with pytest.raises(ContextBudgetError):
        budget_request(changed, [], "herb")


@pytest.mark.parametrize("native", [True, False])
def test_different_batches_share_room_for_one_complete_candidate(monkeypatch, native):
    from app.context_budget import tool_views
    from app.stage_acceptance import source_ids
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_CONTEXT_LIMIT", "5000")
    monkeypatch.setenv("QIWEN_MODEL_FORMULA_OUTPUT_RESERVE", "512")
    rows = [{"role": "system", "content": "rules"}, {"role": "user", "content": "patient"}]
    for index in range(3):
        key = str(index)
        result = {"symptom_fallback": index == 2, "formulas": [{"name": key,
            "contraindications": "x" * 2000, "herbs": [{"name": "example", "source_ids": [key]}]}]}
        rows.extend([{"role": "assistant", "tool_calls": [{"id": key, "function": {"name": "search_formulas"}}]},
                     {"role": "tool", "tool_call_id": key, "content": encode({
                        "tool": "search_formulas", "status": "success", "result": result})}])
    original = copy.deepcopy(rows)
    if native:
        packed, _, report = budget_request(rows, [], "formula")
    else:
        report = {}
        body, dropped = budget_conversation("rules", rows, "formula", remaining=1, report=report)
        assert not dropped
        packed = json.loads(body)["conversation"]
    visible = tool_views(packed)
    assert len(visible) == 3 and source_ids(visible) == {"1"}
    assert len(visible[1]["result"]["formulas"][0]["contraindications"]) == 2000
    assert report["coverage"]["partial_tools"] == ["0", "2"]
    assert rows == original
