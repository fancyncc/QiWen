from types import SimpleNamespace

import pytest

from app import model
from app.consultation.contracts import ReviewPackage
from app.db import one
from app.verification import targets, engine
from test_sequential_workflow import account, chat, report


def test_inventory_only_splits_between_rows_and_preserves_final_risk():
    import json
    from app.agents.runtime import _inventory_inputs
    row = {"tool": "read_review_evidence", "result": {"evidence": [{"id": "a"}, {"risk": "conflict"}]}}
    messages = [{}, {}, {"role": "tool", "content": json.dumps(row)}]
    partial, middle, final = _inventory_inputs("{}", messages)
    assert partial == "user:\n{}"
    assert json.loads(middle.split("tool:\n")[1])["result"]["evidence"] == [{"id": "a"}]
    assert final == partial + "\n\ntool:\n" + messages[2]["content"]
    assert "conflict" in final


@pytest.mark.parametrize("code,passes", [("claim_coverage_missing", False), ("fabricated_fact", False),
                                       ("known_allergy", False), ("reference_dose_unavailable", True),
                                       ("optional_information_unknown", True)])
def test_pass_cannot_downgrade_blocking_code_to_warning(code, passes):
    from pydantic import ValidationError
    from app.consultation.contracts import ReviewModelOutput
    item = dict(criterion="fact_fidelity", code=code, severity="warning", target_kind="artifact", target_id="A1",
                target_revision=1, field_path="/payload/clinical_basis", description="synthetic", fact_ids=[],
                evidence_ids=[], responsible_stage="bianzheng", repairability="repairable", required_change="核对事实")
    data = dict(verdict="pass", summary="synthetic", criteria=[dict(criterion="fact_fidelity", status="passed",
                finding_indexes=[0], explanation="synthetic")], findings=[item], resolved_finding_ids=[],
                resolution_evidence=[], question_proposals=[])
    if passes:
        assert ReviewModelOutput.model_validate(data).verdict == "pass"
    else:
        with pytest.raises(ValidationError, match="Pass conflicts"):
            ReviewModelOutput.model_validate(data)


def test_review_inventory_preserves_artifact_table_and_last_risk():
    import json
    from app.agents.runtime import _inventory_inputs
    table = {"columns": ["artifact_ref", "payload"], "rows": [["A1", {}], ["A2", {}], ["A3", {"risk": "conflict"}]]}
    message = {"role": "tool", "content": json.dumps({"tool": "read_review_artifact", "result": {"artifacts": table}})}
    inputs = list(_inventory_inputs("{}", [{}, {}, message]))
    assert len(inputs) == 4
    for n in range(1, 4):
        assert json.loads(inputs[n].split("tool:\n")[1])["result"]["artifacts"] == {**table, "rows": table["rows"][:n]}
    assert inputs[-1].endswith(message["content"]) and "conflict" in inputs[-1]


def test_citation_view_round_trip_retains_last_failure():
    from app.agents.runtime import _citation_view
    checks = [{"claim_id": i, "statement": str(i), "position_valid": True, "references_visible": i != 4,
               "semantic_support": "requires_independent_review"} for i in range(5)]
    table = _citation_view({"checks": checks})["checks"]
    assert [{**table["common_to_every_row"], **dict(zip(table["columns"], row))} for row in table["rows"]] == checks


def test_frozen_presentation_error_hides_values_and_preserves_limit():
    from app.verification.package import _validated_presentation
    with pytest.raises(model.InvalidModelOutput) as caught:
        _validated_presentation(sections=[], diagnosis_details=None, notes=[],
            prescription_reference=None, compatibility={"status": "not_checked"},
            safety_warnings=["private-warning"] * 31)
    info = caught.value.validation
    assert info["schema"] == "FrozenPresentation" and "private-warning" not in str(info)
    assert info["issues"] == [{"path": ["safety_warnings"], "type": "too_long",
                               "actual_length": 31, "max_length": 30}]


def test_frozen_addresses():
    draft = {"sections": [{"content": str(i)} for i in range(4)], "run_id": "private"}
    assert targets.resolve("draft", draft, "/payload/sections/3/content") == "/sections/3/content"
    for bad in ("/payload/sections/4/content", "/payload/run_id", "/payload/sections/3/nonexistent"):
        with pytest.raises((ValueError, KeyError, IndexError)):
            targets.resolve("draft", draft, bad)
    obj = {"artifact_status": "completed", "payload": {
        "recommendation": "review", "clinical_review": {}, "knowledge_answers": [{"status": "unsupported"}]}}
    for path in ("/recommendation", "/clinical_review", "/knowledge_answers/0/status"):
        assert targets.resolve("artifact", obj, path) == "/payload" + path
        assert targets.resolve("artifact", obj, "/payload" + path) == "/payload" + path
    assert targets.resolve("artifact", obj, "/artifact_status") == "/artifact_status"
    for bad in ("knowledge_answers", "/knowledge_answers/-1", "/knowledge_answers/00/status",
                "/knowledge_answers/1", "/knowledge_answers/0/unknown", "/rows/0", "/task_id",
                "/prescription_reference/herbs"):
        with pytest.raises((ValueError, KeyError, IndexError)):
            targets.resolve("artifact", obj, bad)
    with pytest.raises(ValueError):
        targets.resolve("draft", {"run_id": "hidden"}, "/run_id")


def test_exact_snapshot_and_no_partial_findings(account):
    rid = chat(account).json()["run_id"]
    package = ReviewPackage.model_validate_json(one(
        "SELECT package_json FROM review_packages WHERE run_id=?", (rid,))["package_json"])
    att = SimpleNamespace(run_id=rid, package_id=package.package_id, package_sha256=package.package_sha256,
                          review_attempt_id="fixture")
    a = package.artifacts[0]
    item = dict(criterion="clinical_consistency", code="assessment_conflict", severity="error",
                target_kind="artifact", target_id=a.artifact_id, target_revision=a.revision,
                field_path="/artifact_status", description="synthetic", fact_ids=[], evidence_ids=["E1"],
                responsible_stage="bianzheng", repairability="repairable", required_change="review")
    valid = report(package, findings=[item], verdict="revise")
    normalized, mapping = targets.bind(package, att, valid)
    assert normalized[0].evidence_ids == [package.evidence[0].evidence_id]
    assert mapping["snapshot"] == package.package_sha256
    aliases = report(package, findings=[{**item, "target_id": "A1", "fact_ids": ["F1"]}], verdict="revise")
    bound = targets.bind(package, att, aliases)[0][0]
    assert bound.target_id == a.artifact_id and bound.fact_ids == [package.facts[0].fact_id]
    for change in (dict(target_revision=None), dict(target_revision=a.revision+1), dict(target_id="other"),
                   dict(field_path="/run_id"), dict(evidence_ids=["E999"]), dict(fact_ids=["unknown"])):
        invalid = report(package, findings=[item, {**item, **change}], verdict="revise")
        data = {"findings": []}
        with pytest.raises(model.InvalidModelOutput):
            engine._apply_report({}, data, package, att, invalid)
        assert data["findings"] == []
    for key in ("run_id", "package_id", "package_sha256"):
        with pytest.raises(model.InvalidModelOutput):
            targets.bind(package, SimpleNamespace(**{**vars(att), key: "stale"}), valid)
    with pytest.raises(model.InvalidModelOutput):
        targets.evidence_keys(SimpleNamespace(evidence=[package.evidence[0]] * 2))


def test_scoped_preferences_and_override():
    from app.consultation_followup import answer_preferences, pending_inquiry
    state = dict(thread_id="a", episode_id="e", safety_state={"subject": "self"},
                 message="只做知识对照，不用查古籍，不提供个人用药或剂量")
    pending = pending_inquiry(state, {"question": "多久了？"}, "bianzheng")["pending_inquiry"]
    state.update(message="三天", inquiry_answers=[dict(pending, thread_id="a", episode_id="e",
                 subject="self", answer_message_id="m")])
    assert answer_preferences(state) == {"skip_classics": True, "omit_dose": True, "comparison_only": True}
    assert not answer_preferences(dict(state, message="请查古籍"))["skip_classics"]
    for changed in (dict(thread_id="b"), dict(episode_id="f"), dict(safety_state={"subject": "other"})):
        assert not answer_preferences({**state, **changed})


def test_comparison_no_candidate_and_all_herbs(account):
    from app.consultation.artifacts import _payload
    from app.consultation_followup import requested_formula, after_inquiry_schema
    from app.agents.multi import FormulaKnowledge
    rid = chat(account).json()["run_id"]
    data = ReviewPackage.model_validate_json(one(
        "SELECT package_json FROM review_packages WHERE run_id=?", (rid,))["package_json"]).model_dump()
    herbs = [dict(name=f"药{i}", herb_id=f"h{i}") for i in range(5)]
    entry = dict(name="测试方", herbs=herbs)
    searches = [dict(tool="search_formulas", status="success", result={"formulas": [entry]})]
    state = dict(message="只做知识对照，核查测试方，不提供个人用药或剂量", agent_traces={"formula": searches})
    assert not requested_formula({"message": "请分析"}, searches)
    assert not requested_formula(state, [dict(searches[0], status="failed")])
    schema = after_inquiry_schema(FormulaKnowledge, role="formula")
    assert schema.model_json_schema()["properties"]["plan"]["type"] == "null"
    data["evidence"] = [dict(kind="formula", source_id=entry["name"], evidence_id="source", verification_status="source_verified")]
    result = _payload("formula", state, data, {"comparison": "测试方仅作对照"}, searches)
    assert result.candidate is result.selected_formula_evidence_id is None
    assert [c.formula_evidence_id for c in result.compared_formulas] == ["source"]
    checks = [dict(tool="lookup_herb", status="success", result=dict(h, found=True, contraindications="风险"))
              for h in herbs]
    data["evidence"].extend(dict(kind="herb", source_id=h["name"], evidence_id=h["herb_id"]) for h in herbs)
    result = _payload("herb", state, data, {"status": "approved"}, checks)
    assert len(result.herb_checks) == 5
    assert all(c.dosage_status == "not_requested" and c.risk_notes == ["风险"] for c in result.herb_checks)
    assert result.candidate_id is None and result.compatibility.status == "not_applicable"
    checked = dict(tool="check_herb_compatibility", status="success", observation_id="check1",
                   arguments={"herbs": [h["name"] for h in herbs]}, result={"status": "passed", "violations": []})
    result = _payload("herb", state, data, {"status": "approved"}, [*checks, checked])
    assert result.compatibility.status == "passed" and result.patient_risk.status == "not_applicable"
    assert result.candidate_id is None
    checked["arguments"]["herbs"].pop()
    assert _payload("herb", state, data, {"status": "approved"}, [*checks, checked]).compatibility.status == "unknown"


def test_blocking_nonrepairable_never_releases_draft(account, monkeypatch):
    from app.verification import agent
    from app.agents.runtime import AgentRun
    async def review(package, state, maximum_steps, maximum_tools):
        finding = dict(criterion="formula_provenance", code="unsupported_selection", severity="error",
            target_kind="draft", target_id="D1", target_revision=package.draft.revision, field_path="",
            description="验证拒绝", fact_ids=[], evidence_ids=[], responsible_stage="workflow",
            repairability="nonrepairable", required_change="禁止发布")
        value = report(package, findings=[finding], verdict="revise")
        return AgentRun(value.model_dump(), [], [])
    monkeypatch.setattr(agent, "review", review)
    response = chat(account)
    assert response.status_code == 200
    body = response.json()
    for title in ("## 辨证结果", "## 方剂知识对照", "## 本草核对", "## 安全说明"):
        assert title in body["response"]
    assert not body.get("prescription_reference") and not body.get("consultation_notes")


def test_distinct_repair_tickets_for_same_open_issue(account, monkeypatch):
    from app.verification import agent
    from app.agents.runtime import AgentRun
    calls = []
    async def review(package, state, maximum_steps, maximum_tools):
        calls.append(package.draft.revision)
        items = [] if len(calls) != 1 else [dict(
            criterion="herb_safety", code="assessment_conflict", severity="error",
            target_kind="draft", target_id="D1", target_revision=package.draft.revision, field_path="",
            description="模拟原问题尚未修复", fact_ids=[], evidence_ids=[], responsible_stage="herb",
            repairability="repairable", required_change="重新核验方剂依据")]
        verdict = "revise" if len(calls) < 3 else "pass"
        if len(calls) == 2:
            items = [dict(criterion="dosage_integrity", code="reference_dose_unavailable", severity="warning",
                target_kind="draft", target_id="D1", target_revision=package.draft.revision, field_path="",
                description="尚无剂量信息", fact_ids=[], evidence_ids=[], responsible_stage="formula",
                repairability="repairable", required_change="保留不确定性")]
        return AgentRun(report(package, findings=items, verdict=verdict).model_dump(), [], [])
    monkeypatch.setattr(agent, "review", review)
    response = chat(account)
    assert calls == [1, 2, 3]
    assert response.status_code == 200
    assert response.json()["verification"]["repair_rounds"] == 2


def test_claim_links_and_multiple_risk_checks(account):
    from app.consultation.artifacts import _payload
    from app.verification.package import _claim_sources
    rid = chat(account).json()["run_id"]
    data = ReviewPackage.model_validate_json(one(
        "SELECT package_json FROM review_packages WHERE run_id=?", (rid,))["package_json"]).model_dump()
    source = data["artifacts"][0]["payload"]
    from app.consultation.contracts import digest
    fact = data["facts"][0]["fact_id"]
    source["supporting_fact_ids"] = [fact]
    data["artifacts"][0]["payload_sha256"] = digest(source)
    assert _claim_sources(data)["assessment", source["conclusion"]][0] == [fact]
    source["clinical_basis"] = [dict(basis_id="chosen-basis", statement="合成测试的实际依据", supporting_fact_ids=[fact],
                                     opposing_fact_ids=[], evidence_ids=[])]
    data["artifacts"][0]["payload_sha256"] = digest(source)
    assert _claim_sources(data, partial_assessment=("有限答复的重写说明", ["chosen-basis"]))[
        "assessment", "有限答复的重写说明"][0] == [fact]
    with pytest.raises(model.InvalidModelOutput):
        _claim_sources(data, partial_assessment=("不能猜测引用", ["invented-basis"]))
    source["supporting_fact_ids"] = ["other-thread"]
    data["artifacts"][0]["payload_sha256"] = digest(source)
    with pytest.raises(model.InvalidModelOutput):
        _claim_sources(data)
    observations = [dict(tool="check_herb_compatibility", observation_id=str(n), status="success",
                         arguments={"herbs": ["a"]}, result={"violations": v})
                    for n, v in enumerate([["risk"], []])]
    payload = _payload("herb", {"treatment_plan": {}}, data, {"status": "rejected"}, observations)
    assert payload.compatibility.status == "failed"
    assert payload.compatibility.observation_ids == ["0", "1"]
