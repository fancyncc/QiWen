"""Distinct bounded search retries must not invent patient findings or select a prescription."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app.agents import tools
from app.main import app
from app.terms import search_plan
from app import model
from app.classics import retrieval_cache_key


def test_clinical_retry_plans_are_distinct_and_stay_with_reported_findings():
    state = {"symptoms": ["腹胀", "怕冷", "大便稀"], "safety_state": {"subject": "self"}}
    plans = [search_plan(state, attempt=i) for i in range(3)]
    assert len({(p["keyword_query"], p["semantic_query"]) for p in plans}) == 3
    assert plans[1]["lexical_terms"] == state["symptoms"]
    assert set(plans[2]["lexical_terms"]) <= set(state["symptoms"])
    assert all("脾肾阳虚" not in p["keyword_query"] for p in plans)


def test_multi_classics_no_match_retries_distinct_queries_once_inside_tool(monkeypatch):
    seen = []
    async def retrieve(plan):
        seen.append(plan)
        return [], {"outcome": "no_match", "warning": "", "retryable": True, "selected": []}
    monkeypatch.setattr(tools, "retrieve_classics", retrieve)
    result = asyncio.run(tools.search_classics({"symptoms": ["腹胀", "怕冷", "大便稀"]}, tools.SearchArgs(query="腹胀")))
    assert len(seen) == 3
    assert len({(p["keyword_query"], p["semantic_query"]) for p in seen}) == 3
    assert result["status"] == "no_match" and not result["documents"]
    assert len(result["retrieval_trace"]["query_attempts"]) == 3


@pytest.mark.parametrize("outcome", ["timeout", "dependency_error", "model_unavailable"])
def test_dependency_failures_are_not_retried_as_missing_patient_information(monkeypatch, outcome):
    seen = []
    async def retrieve(plan):
        seen.append(plan)
        return [], {"outcome": outcome, "warning": "系统检索未完成", "retryable": False, "selected": []}
    monkeypatch.setattr(tools, "retrieve_classics", retrieve)
    result = asyncio.run(tools.search_classics({"symptoms": ["腹胀", "怕冷"]}, tools.SearchArgs(query="腹胀")))
    assert len(seen) == 1 and result["status"] == outcome


def test_formula_sources_prioritize_explicit_names_without_claiming_personal_selection():
    with TestClient(app):
        result = tools.search_formulas({"symptoms": ["腹胀", "怕冷", "大便稀"]}, tools.SearchArgs(query="理中丸"))
        assert result["formulas"][0]["name"] == "理中丸"
        assert all(row["selection_status"] == "requires_clinical_comparison" for row in result["formulas"])
        assert not tools.search_formulas({}, tools.SearchArgs(query="不存在的合成方剂ZXQ"))["formulas"]


def test_clinical_cache_probe_uses_complete_plan_and_preserves_retry_constraints(monkeypatch):
    from app.evidence_planning import requirement
    state = {"identity_mode": "clinical", "message": "本人腹胀、怕冷、大便稀三天",
             "symptoms": ["腹胀", "怕冷", "大便稀"]}
    need = requirement(state)
    constraints = {"evidence_requirement": need.model_dump(), "retriever_strategy": "hybrid"}
    context = model.InvocationContext()
    context.retrieval_cache[retrieval_cache_key({**search_plan(state), **constraints})] = (
        [], {"outcome": "no_match", "retryable": True})
    seen = []
    async def enrich(state, plan, need):
        return {**plan, **constraints}
    async def retrieve(plan):
        seen.append(plan)
        return [], {"outcome": "no_match", "warning": "", "retryable": True, "selected": []}
    monkeypatch.setattr("app.evidence_planning.enrich_plan", enrich)
    monkeypatch.setattr(tools, "retrieve_classics", retrieve)
    async def run():
        token = model.invocation.set(context)
        try:
            return await tools.search_classics(state, tools.SearchArgs(query="附子 脾肾阳虚"))
        finally:
            model.invocation.reset(token)
    result = asyncio.run(run())
    assert [p["attempt"] for p in seen] == [2, 3]
    assert all(all(p[k] == v for k, v in constraints.items()) for p in seen)
    assert all("附子" not in p["keyword_query"] and "脾肾阳虚" not in p["keyword_query"] for p in seen)
    assert len(result["retrieval_trace"]["query_attempts"]) == 2


def test_classical_digestive_terms_recall_sources_without_changing_patient_facts():
    import copy
    from app.terms import CATALOG
    state = {"symptoms": ["腹胀", "大便稀"], "denied_symptoms": ["腹痛"]}
    original = copy.deepcopy(state)
    plan = search_plan(state)
    assert state == original and plan["primary"] == original["symptoms"]
    assert {"腹满", "自利", "下利"} <= set(plan["lexical_terms"])
    assert "腹痛" not in plan["keyword_query"]
    assert "腹满" not in CATALOG["腹胀"]["aliases"]
    assert "自利" not in CATALOG["大便稀"]["aliases"]
    assert any(q["kind"] == "classical_related" and "腹满" in q["keyword_query"] for q in plan["recall_queries"])


def test_clinical_plan_does_not_wait_for_ignored_model_query_proposals(monkeypatch):
    from app.evidence_planning import requirement, enrich_plan
    state = {"identity_mode": "clinical", "message": "本人腹胀、怕冷、大便稀", "symptoms": ["腹胀", "怕冷", "大便稀"]}
    plan = search_plan(state)
    need = requirement(state)
    async def forbidden(*args, **kwargs):
        raise AssertionError("Authoritative clinical recall must not spend a provider request on unused query rewrites")
    monkeypatch.setattr(model, "MODEL_MODE", "openai_compatible")
    monkeypatch.setattr(model, "acomplete_json", forbidden)
    result = asyncio.run(enrich_plan(state, plan, need))
    assert result == {**plan, "evidence_requirement": need.model_dump()}
