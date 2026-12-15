"""Behavioral contracts for the sole production workflow and terminal review."""
import copy
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main, model
from app.agents.runtime import AgentRun
from app.consultation.contracts import ORDER, ARCHITECTURE, WorkflowCursor, StageTransition, ReviewModelOutput
from app.db import connection, one, all_rows
from app.verification import agent


@pytest.fixture
def account():
    with TestClient(main.app) as client:
        response = client.post("/api/register", json={"username": "seq_" + uuid4().hex[:12], "password": "synthetic-test-password"})
        assert response.status_code == 201
        value = response.json()
        yield client, {"Authorization": "Bearer " + value["access_token"]}, value["user"]["id"]


def chat(account, query="本人失眠三天，白天疲劳，不用查古籍", **extra):
    client, headers, _ = account
    return client.post("/api/chat", headers=headers, json={"message": query, **extra})


def report(package, *, findings=None, verdict="pass"):
    findings = findings or []
    issues = [f for f in package.open_findings if f.origin == "reviewer"]
    refs = [{"artifact_id": a.artifact_id, "revision": a.revision, "payload_sha256": a.payload_sha256} for a in package.artifacts]
    return ReviewModelOutput(verdict=verdict, summary="合成测试：核对实际冻结产物。",
        criteria=[{"criterion": code, "status": "failed" if any(f["criterion"] == code for f in findings) else "passed",
                   "finding_indexes": [i for i, f in enumerate(findings) if f["criterion"] == code], "explanation": "合成场景的预设验收结果。"}
                  for code in package.required_criteria], findings=findings,
        resolved_finding_ids=[f.finding_id for f in issues] if verdict == "pass" else [],
        resolution_evidence=[{"finding_id": f.finding_id, "replacement_artifact_refs": refs, "evidence_ids": [],
                              "explanation": "已替换问题所针对的旧草稿，并重新执行方剂和本草。"} for f in issues] if verdict == "pass" else [],
        question_proposals=[])


def test_cursor_and_transition_forbid_skips_and_reordered_stages():
    with pytest.raises(ValidationError):
        WorkflowCursor(stage_order=["bianzheng", "herb", "formula", "reviewer"], scope_sha256="0" * 64)
    with pytest.raises(ValidationError):
        StageTransition(transition_id="t", run_id="r", from_stage="bianzheng", to_stage="herb", trigger="normal_advance",
                        completed_dispatch_id="d", repair_ticket_id=None, scope_sha256="0" * 64, created_at="synthetic")
    with pytest.raises(ValidationError):
        WorkflowCursor(current_stage="reviewer", stage_index=1, scope_sha256="0" * 64)


@pytest.mark.parametrize("query", ["你好", "什么是阴虚", "本人失眠三天，白天疲劳，不用查古籍"])
def test_all_formal_queries_run_four_stages_and_consume_one_permit(account, query, monkeypatch):
    from app import workflow
    failures = []
    instrument = workflow.instrument
    def observed(name, function):
        actual = instrument(name, function)
        async def execute(state):
            try:
                return await actual(state)
            except Exception as exc:
                failures.append((name, type(exc).__name__, str(exc)))
                raise
        return execute
    monkeypatch.setattr(workflow, "instrument", observed)
    response = chat(account, query, mode="fixed")
    diagnostic = json.loads(one("SELECT telemetry FROM chat_runs WHERE user_id=? ORDER BY created_at DESC LIMIT 1", (account[2],))["telemetry"])
    assert response.status_code == 200, json.dumps([failures, {key: diagnostic.get(key) for key in ("stop_reason", "stage_acceptances")}])
    result = response.json()
    assert result["architecture_version"] == ARCHITECTURE
    assert result["verification"]["main_chain_completed"] is True
    assert result["verification"]["review_mode"] == "agent"
    assert result["flow"]["mode"] == "multi"
    assert result["verification"]["repair_rounds"] == 0
    stages = [json.loads(r["payload_json"])["stage"] for r in all_rows(
        "SELECT payload_json FROM workflow_decisions WHERE run_id=? AND kind='stage_dispatch' ORDER BY record_index", (result["run_id"],))]
    assert stages == ORDER
    dispatches = [json.loads(r["payload_json"]) for r in all_rows(
        "SELECT payload_json FROM workflow_decisions WHERE run_id=? AND kind='workflow_dispatch' ORDER BY record_index", (result["run_id"],))]
    assert [d["current_stage"] for d in dispatches] == ORDER
    assert all(d["origin"] == "workflow" for d in dispatches)
    assert one("SELECT COUNT(*) AS n FROM workflow_decisions WHERE run_id=? AND kind='orchestrator'", (result["run_id"],))["n"] == 0
    assert one("SELECT COUNT(*) AS n FROM release_permits WHERE run_id=? AND status='consumed'", (result["run_id"],))["n"] == 1
    assert one("SELECT COUNT(*) AS n FROM run_events WHERE run_id=? AND type='answer.final'", (result["run_id"],))["n"] == 1
    if result["plan_candidate_id"]:
        assert result["plan_candidate_id"] != result["candidate_id"]
        assert one("SELECT kind FROM candidates WHERE id=?", (result["plan_candidate_id"],))["kind"] == "plan"
    assert all(step["status"] == "done" for step in result["flow"]["steps"])


def test_unknown_patient_pauses_without_fabricating_specialist_completion(account):
    response = chat(account, "咳嗽三天怎么办")
    assert response.status_code == 200
    value = response.json()
    assert value["verification"]["main_chain_completed"] is False
    assert value["verification"]["review_mode"] == "deterministic_template"
    assert all(step["status"] != "done" for step in value["flow"]["steps"])
    assert one("SELECT COUNT(*) AS n FROM consultation_tasks WHERE run_id=?", (value["run_id"],))["n"] == 0


def test_reviewed_formula_repair_reexecutes_herb_and_review_in_order(account, monkeypatch):
    from app.consultation import graph
    from app.stage_acceptance import StageRejected
    destination = graph.repair_destination
    def guarded(state):
        for field, value in (("repair_ticket_id", "unregistered"), ("status", "closed"),
                             ("source_review_attempt_id", "unregistered")):
            changed = copy.deepcopy(state)
            changed["workflow_state"]["repair_ticket"][field] = value
            with pytest.raises((ValueError, StageRejected)):
                destination(changed)
        return destination(state)
    monkeypatch.setattr(graph, "repair_destination", guarded)
    calls = []
    async def review(package, state, maximum_steps, maximum_tools):
        calls.append(package)
        findings = []
        if len(calls) == 1:
            findings = [{"criterion": "formula_provenance", "code": "unsupported_selection", "severity": "error",
                "target_kind": "draft", "target_id": package.draft.draft_id, "target_revision": package.draft.revision,
                "field_path": "", "description": "合成测试要求重新比较来源。", "fact_ids": [], "evidence_ids": [],
                "responsible_stage": "formula", "repairability": "repairable", "required_change": "重新执行方剂比较、本草及审核。"}]
        value = report(package, findings=findings, verdict="revise" if findings else "pass")
        return AgentRun(value.model_dump(), [], [])
    monkeypatch.setattr(agent, "review", review)
    response = chat(account)
    assert response.status_code == 200
    value = response.json()
    assert value["verification"]["main_chain_completed"] is True
    assert value["verification"]["repair_rounds"] == 1
    assert len(calls) == 2
    stages = [json.loads(r["payload_json"])["stage"] for r in all_rows(
        "SELECT payload_json FROM workflow_decisions WHERE run_id=? AND kind='stage_dispatch' ORDER BY record_index", (value["run_id"],))]
    assert stages == [*ORDER, "formula", "herb", "reviewer"]
    assert calls[0].artifacts[0].artifact_id == calls[1].artifacts[0].artifact_id
    assert calls[0].artifacts[1].artifact_id != calls[1].artifacts[1].artifact_id
    assert calls[0].artifacts[2].artifact_id != calls[1].artifacts[2].artifact_id
    assert one("SELECT COUNT(*) AS n FROM review_findings WHERE run_id=? AND status!='resolved' AND blocks_release=1", (value["run_id"],))["n"] == 0


def test_graph_exposes_fixed_expert_edges_without_scheduler_agent():
    from app import workflow
    graph = workflow.build_graph().compile().get_graph()
    assert set(ORDER) <= set(graph.nodes)
    assert not {"orchestrator", "orchestrator_start", "execute_stage"} & set(graph.nodes)
    for stage, successor in zip(ORDER[:3], ORDER[1:]):
        assert {e.target for e in graph.edges if e.source == stage} == {successor, "auxiliary", "context_budget"}


@pytest.mark.parametrize("new,old,expected", [(None, None, 12), (None, "8", 8), ("6", "bad", 6)])
def test_dispatch_budget_alias_and_priority(monkeypatch, new, old, expected):
    from app.consultation.state import limits
    for key, value in (("QIWEN_WORKFLOW_MAX_STAGE_DISPATCHES", new), ("QIWEN_ORCHESTRATOR_MAX_STAGE_DISPATCHES", old)):
        monkeypatch.delenv(key, raising=False)
        if value is not None:
            monkeypatch.setenv(key, value)
    if new is None and old is not None:
        with pytest.warns(DeprecationWarning):
            assert limits()["stage_dispatches"] == expected
    else:
        assert limits()["stage_dispatches"] == expected


@pytest.mark.parametrize("value", ["3", "13", "invalid"])
def test_invalid_dispatch_budget_fails_without_disclosing_value(monkeypatch, value):
    from app.consultation.state import limits
    monkeypatch.setenv("QIWEN_WORKFLOW_MAX_STAGE_DISPATCHES", value)
    with pytest.raises(RuntimeError, match="^Invalid configuration: QIWEN_WORKFLOW_MAX_STAGE_DISPATCHES$"):
        limits()


def test_retired_orchestrator_cannot_be_enabled_with_model_override(monkeypatch):
    monkeypatch.setenv("QIWEN_MODEL_ORCHESTRATOR", "must-never-be-called")
    assert "orchestrator" not in model.ROLES
    with pytest.raises(ValueError):
        model.role_config("orchestrator")


@pytest.mark.parametrize("target", ["body", "card", "profile"])
def test_changes_after_review_cannot_be_committed(account, monkeypatch, target):
    save = main._save_answer
    def changed(run, result, trace):
        if target == "body":
            result["response"] += "\n未经审核的新正文。"
        elif target == "card":
            result["frozen_presentation"]["safety_warnings"].append("未经审核的新卡片内容。")
        else:
            with connection() as db:
                db.execute("UPDATE profiles SET safety_revision=safety_revision+1 WHERE user_id=?", (run.user_id,))
        return save(run, result, trace)
    monkeypatch.setattr(main, "_save_answer", changed)
    response = chat(account)
    assert response.status_code == 503
    row = one("SELECT id,status FROM chat_runs WHERE user_id=? ORDER BY created_at DESC LIMIT 1", (account[2],))
    assert row["status"] == "failed"
    assert one("SELECT COUNT(*) AS n FROM run_events WHERE run_id=? AND type='answer.final'", (row["id"],))["n"] == 0
    assert one("SELECT COUNT(*) AS n FROM release_permits WHERE run_id=? AND status='consumed'", (row["id"],))["n"] == 0


def test_missing_review_criteria_never_releases_the_draft(account, monkeypatch):
    async def incomplete(package, state, maximum_steps, maximum_tools):
        value = report(package).model_dump()
        value["criteria"] = value["criteria"][:1]
        return AgentRun(value, [], [])
    monkeypatch.setattr(agent, "review", incomplete)
    response = chat(account)
    # An unusable verdict cannot release the draft; the three perspectives still
    # reach the user with explicit safety limits.
    assert response.status_code == 200
    body = response.json()
    for title in ("## 辨证结果", "## 方剂知识对照", "## 本草核对", "## 安全说明"):
        assert title in body["response"]
    assert body["verification"]["release_status"] == "limited" and not body["verification"]["main_chain_completed"]
    assert not body["message"]["prescription"]
    run_id = one("SELECT id FROM chat_runs WHERE user_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1", (account[2],))["id"]
    assert one("SELECT COUNT(*) AS n FROM review_attempts WHERE run_id=? AND execution_status='invalid_output'", (run_id,))["n"] == 1
    assert one("SELECT COUNT(*) AS n FROM release_permits WHERE run_id=? AND status='consumed' "
               "AND json_extract(payload_json,'$.candidate_id') IS NOT NULL", (run_id,))["n"] == 0


def test_verification_api_only_exposes_owned_metadata(account):
    client, headers, _ = account
    value = chat(account, "本人失眠三天，白天疲劳，不用查古籍，元数据专用标记").json()
    response = client.get(f"/api/runs/{value['run_id']}/verification", headers=headers)
    assert response.status_code == 200
    assert "元数据专用标记" not in response.text
    assert "package_json" not in response.text and "question_text" not in response.text
    assert response.json()["attempts"][0]["review_mode"] == "agent"
    other = client.post("/api/register", json={"username": "other_" + uuid4().hex[:12], "password": "synthetic-test-password"}).json()
    result = client.get(f"/api/runs/{value['run_id']}/verification", headers={"Authorization": "Bearer " + other["access_token"]})
    assert result.status_code == 404


@pytest.mark.parametrize("criterion", ["formula_provenance", "herb_safety", "dosage_integrity", "evidence_integrity"])
def test_applicable_candidate_checks_cannot_be_marked_not_applicable(account, monkeypatch, criterion):
    async def skipped(package, *args):
        assert package.candidate is not None
        value = report(package)
        next(c for c in value.criteria if c.criterion == criterion).status = "not_applicable"
        return AgentRun(value.model_dump(), [], [])
    monkeypatch.setattr(agent, "review", skipped)
    # A verdict that skips a mandatory check is rejected, never released; the
    # user still receives the restricted three-perspective summary.
    response = chat(account)
    assert response.status_code == 200
    body = response.json()
    for title in ("## 辨证结果", "## 方剂知识对照", "## 本草核对", "## 安全说明"):
        assert title in body["response"]
    assert body["verification"]["release_status"] == "limited" and not body["verification"]["main_chain_completed"]
    assert not body["message"]["prescription"]
    run_id = one("SELECT id FROM chat_runs WHERE user_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1", (account[2],))["id"]
    assert one("SELECT COUNT(*) AS n FROM release_permits WHERE run_id=? AND status='consumed' "
               "AND json_extract(payload_json,'$.candidate_id') IS NOT NULL", (run_id,))["n"] == 0


def test_consumed_permit_cannot_release_again(account, monkeypatch):
    from app.verification.permits import verify
    from app.stage_acceptance import StageRejected
    captured = {}
    save = main._save_answer
    def remember(run, result, trace):
        captured.update(state=copy.deepcopy(result), context=run.context)
        return save(run, result, trace)
    monkeypatch.setattr(main, "_save_answer", remember)
    assert chat(account).status_code == 200
    with pytest.raises(StageRejected):
        verify(captured["state"], captured["context"])


def test_terminal_run_cannot_receive_a_new_release_permit(account):
    from app.consultation import store
    from app.consultation.contracts import ReleasePermit
    value = chat(account).json()
    row = one("SELECT payload_json FROM release_permits WHERE run_id=?", (value["run_id"],))
    permit = ReleasePermit.model_validate_json(row["payload_json"]).model_copy(update={
        "permit_id": str(uuid4()), "acceptance_id": str(uuid4()), "status": "issued", "consumed_at": None})
    with pytest.raises(ValueError):
        store.save_permit(permit)
    assert one("SELECT COUNT(*) AS n FROM release_permits WHERE run_id=? AND status='issued'", (value["run_id"],))["n"] == 0


def test_chat_delete_cascades_private_review_packages(account):
    value = chat(account).json()
    assert account[0].delete(f"/api/threads/{value['thread_id']}", headers=account[1]).status_code == 204
    for table in ("consultation_tasks", "consultation_artifacts", "review_packages", "review_attempts", "review_findings", "release_permits", "run_evidence", "tool_observations"):
        assert one(f"SELECT COUNT(*) AS n FROM {table} WHERE run_id=?", (value["run_id"],))["n"] == 0


def test_prechain_question_retains_pending_and_continues(account, monkeypatch):
    from app import runs
    failures = []
    original = runs.run_flow
    async def observe(*args, **kwargs):
        try:
            async for event in original(*args, **kwargs):
                yield event
        except Exception as exc:
            failures.append((type(exc).__name__, str(exc)))
            raise
    monkeypatch.setattr(runs, "run_flow", observe)
    response = chat(account, "我肚子胀、怕冷、大便稀")
    assert response.status_code == 200, str(failures)
    first = response.json()
    assert first["verification"]["main_chain_completed"] is False
    package = json.loads(one("SELECT package_json FROM review_packages WHERE run_id=?", (first["run_id"],))["package_json"])
    assert package["pending_questions"] and all(q["proposed_by"] == "workflow" and q["source_artifact_id"] is None for q in package["pending_questions"])
    response = chat(account, "没有口干口苦、腹痛，舌苔发白，大概两三天吧", thread_id=first["thread_id"])
    assert response.status_code == 200, str(failures)
    assert response.json()["verification"]["main_chain_completed"]


def test_selected_attachment_facts_bind_actual_upload(account, monkeypatch):
    from app import runs
    original = runs.run_flow
    failures = []
    async def observe(*args, **kwargs):
        try:
            async for event in original(*args, **kwargs):
                yield event
        except Exception as exc:
            failures.append((type(exc).__name__, str(exc)))
            raise
    monkeypatch.setattr(runs, "run_flow", observe)
    client, headers, _ = account
    upload_id = client.post("/api/upload", headers=headers, files={"file": ("synthetic.txt", "已经失眠三天，伴有疲劳。".encode())}).json()["id"]
    response = chat(account, "请看附件", files=[upload_id])
    assert response.status_code == 200, str(failures)
    first = response.json()
    response = chat(account, "附件是我本人的病历", thread_id=first["thread_id"])
    assert response.status_code == 200, str(failures)
    rows = all_rows("SELECT package_json FROM review_packages WHERE run_id=?", (response.json()["run_id"],))
    facts = json.loads(rows[-1]["package_json"])["facts"]
    sources = [source for fact in facts for source in fact["sources"] if source["kind"] == "attachment"]
    assert sources and all(source["source_id"] == upload_id for source in sources)


def test_cancel_during_terminal_review_cannot_publish_or_consume_permit(account, monkeypatch):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    entered = threading.Event()
    async def blocked(*args):
        entered.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(agent, "review", blocked)
    client, headers, user_id = account
    run_id = str(uuid4())
    with ThreadPoolExecutor() as pool:
        result = pool.submit(chat, account, run_id=run_id)
        assert entered.wait(15)
        client.post(f"/api/runs/{run_id}/cancel", headers=headers).raise_for_status()
        assert result.result(timeout=10).json()["type"] == "run.cancelled"
    assert one("SELECT execution_status FROM review_attempts WHERE run_id=?", (run_id,))["execution_status"] == "cancelled"
    assert one("SELECT COUNT(*) AS n FROM release_permits WHERE run_id=? AND status='consumed'", (run_id,))["n"] == 0
    assert one("SELECT COUNT(*) AS n FROM run_events WHERE run_id=? AND type='answer.final'", (run_id,))["n"] == 0
    assert one("SELECT COUNT(*) AS n FROM thread_safety_state WHERE user_id=?", (user_id,))["n"] == 1
    assert one("SELECT COUNT(*) AS n FROM conversation_summary_tasks WHERE trigger_run_id=?", (run_id,))["n"] == 0


@pytest.mark.parametrize("protocol", ["native", "json"])
def test_real_review_protocol_fits_default_context_without_network(account, monkeypatch, protocol):
    import httpx
    from app import context_budget
    from test_model import configure
    actual = agent.review
    calls = []
    sizes = []
    budget = context_budget.budget_request
    def measured(messages, tools, role):
        if role == "reviewer":
            sizes.append(context_budget.estimate({"messages": messages, "tools": tools}))
        return budget(messages, tools, role)
    monkeypatch.setattr(context_budget, "budget_request", measured)
    async def compatible(package, state, maximum_steps, maximum_tools):
        expected = report(package)
        def response(request):
            calls.append(1)
            wire = json.loads(request.content)
            args = {"artifact_refs": [{"artifact_id": a.artifact_id, "revision": a.revision, "payload_sha256": a.payload_sha256} for a in package.artifacts]}
            if len(calls) == 1 and "prefetch-review-artifacts" not in json.dumps(wire["messages"]):
                message = ({"role": "assistant", "tool_calls": [{"id": "read-all", "type": "function", "function": {
                    "name": "read_review_artifact", "arguments": json.dumps(args)}}]} if protocol == "native" else
                    {"content": json.dumps({"tool": "read_review_artifact", "arguments": args, "final": None})})
            else:
                value = expected.model_dump()
                if protocol == "json" and "这是最后一次决策" not in wire["messages"][0]["content"]:
                    value = {"final": value}
                message = {"role": "assistant", "content": json.dumps(value, ensure_ascii=False)}
            return httpx.Response(200, json={"choices": [{"message": message}],
                                            "usage": {"prompt_tokens": 100, "completion_tokens": 100}})
        with monkeypatch.context() as local:
            configure(local, response)
            local.setattr(model, "TOOL_PROTOCOL", protocol)
            model.invocation.get().tool_protocol = protocol
            local.setenv("QIWEN_MODEL_REVIEWER_CONTEXT_LIMIT", "32768")
            local.setenv("QIWEN_MODEL_REVIEWER_OUTPUT_RESERVE", "4096")
            return await actual(package, state, maximum_steps, maximum_tools)
    monkeypatch.setattr(agent, "review", compatible)
    response = chat(account)
    diagnostic = json.loads(one("SELECT telemetry FROM chat_runs WHERE user_id=? ORDER BY created_at DESC LIMIT 1", (account[2],))["telemetry"]).get("stop_reason")
    assert response.status_code == 200, json.dumps([diagnostic, sizes])
    assert response.json()["verification"]["main_chain_completed"]
    assert calls
    assert max(sizes) <= 32768 - 4096 - 512


@pytest.mark.parametrize("protocol", ["native", "json"])
def test_review_can_decide_after_workflow_reads_exact_artifacts_without_a_planning_call(account, monkeypatch, protocol):
    import httpx
    from app.agents import multi
    from test_model import configure
    actual = agent.review
    original_graph = multi.run_agent_graph
    calls = []
    async def graph(**kwargs):
        if kwargs["role"] == "herb":
            kwargs["mock_planner"] = lambda *_: {"final": dict(status="rejected", information_gap="evidence",
                clinical_review="资料未核全", problems=[], uncertainties=[])}
        return await original_graph(**kwargs)
    async def review(package, state, maximum_steps, maximum_tools):
        expected = report(package)
        def respond(request):
            wire = json.loads(request.content)
            calls.append(wire)
            assert "read_review_artifact" in json.dumps(wire["messages"])
            value = expected.model_dump()
            if protocol == "json" and "这是最后一次决策" not in wire["messages"][0]["content"]:
                value = {"final": value}
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(value)}}],
                                            "usage": {"prompt_tokens": 100, "completion_tokens": 100}})
        with monkeypatch.context() as patch:
            configure(patch, respond)
            patch.setattr(model, "TOOL_PROTOCOL", protocol)
            model.invocation.get().tool_protocol = protocol
            patch.setenv("QIWEN_MODEL_REVIEWER_CONTEXT_LIMIT", "32768")
            patch.setenv("QIWEN_MODEL_REVIEWER_OUTPUT_RESERVE", "4096")
            result = await actual(package, state, maximum_steps, maximum_tools)
        read = result.observations[0]
        assert read["tool_call_id"] == "prefetch-review-artifacts" and read["status"] == "success"
        assert read["arguments"]["artifact_refs"] == [r.model_dump() for r in package.draft.artifact_refs]
        cited = {identifier for claim in package.draft.claims for identifier in claim.evidence_ids}
        inspected = {identifier for observation in result.observations
                     if observation.get("tool") == "read_review_evidence" and observation.get("status") == "success"
                     for identifier in observation["arguments"]["evidence_ids"]}
        assert cited <= inspected
        return result
    monkeypatch.setattr(agent, "review", review)
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    result = chat(account)
    assert result.status_code == 200 and len(calls) == 1
    assert result.json()["verification"]["main_chain_completed"]


def test_prefetched_review_can_measure_inventory_without_discarding_reads(account, monkeypatch):
    from app import context_budget
    from app.agents import multi
    from app.context import ContextBudgetError
    from test_model import configure, output
    original_graph, original_review, budget = multi.run_agent_graph, agent.review, context_budget.budget_request
    forced, requests = [], []
    async def graph(**kwargs):
        if kwargs["role"] == "formula":
            kwargs["mock_planner"] = lambda *_: {"final": dict(status="completed", information_gap="evidence", plan=None)}
        if kwargs["role"] == "herb":
            kwargs["mock_planner"] = lambda *_: {"final": dict(status="rejected", information_gap="evidence", problems=[])}
        result = await original_graph(**kwargs)
        if kwargs["role"] == "bianzheng":
            from app.fact_catalog import catalog
            support = [key for key, row in catalog(kwargs["state"]).items() if "support" in row["allowed_usages"]]
            result.output["syndrome_assessments"] = [dict(assessment_id=f"S{i}", label=f"合成方向{i}",
                supporting_fact_ids=support, opposing_fact_ids=[], evidence_ids=[], uncertainties=[]) for i in (1, 2)]
        return result
    def measured(messages, tools, role):
        if role == "reviewer" and not forced and "这是最后一次决策" in messages[0]["content"]:
            forced.append(1)
            raise ContextBudgetError(details={"required_input": 30000, "available_input": 28160})
        return budget(messages, tools, role)
    async def review(package, state, steps, tools):
        expected = report(package).model_dump()
        def respond(request):
            wire = json.loads(request.content)
            requests.append(wire)
            if len(requests) == 1:
                assert "仅核对清单" in wire["messages"][0]["content"]
                return output(json.dumps({"artifact_refs": ["A1", "A2", "A3"]}),
                              usage={"prompt_tokens": 6000, "completion_tokens": 20})
            assert "这是最后一次决策" in wire["messages"][0]["content"]
            assert "prefetch-review-artifacts" in wire["messages"][1]["content"]
            return output(json.dumps(expected))
        with monkeypatch.context() as patch:
            configure(patch, respond)
            model.invocation.get().tool_protocol = "json"
            patch.setattr(context_budget, "budget_request", measured)
            result = await original_review(package, state, steps, tools)
        assert any(o.get("tool_call_id") == "prefetch-review-artifacts" and o.get("status") == "success"
                   for o in result.observations)
        read = next(o for o in result.observations if o.get("tool_call_id") == "prefetch-review-artifacts")
        rows = read["result"]["artifacts"]
        assert isinstance(rows, list)
        assessment = next(row["payload"] for row in rows if row["expert"] == "bianzheng")
        assert isinstance(assessment["syndrome_assessments"], list)
        assert assessment["syndrome_assessments"][0]["assessment_id"] == "S1"
        herb = next(row["payload"] for row in rows if row["expert"] == "herb")
        assert herb["candidate_id"] is None and herb["herb_checks"] == []
        assert isinstance(herb["clinical_review"], str) and herb["problems"] == []
        return result
    monkeypatch.setattr(multi, "run_agent_graph", graph)
    monkeypatch.setattr(agent, "review", review)
    response = chat(account)
    failure = one("SELECT payload_json FROM conversation_diagnostics WHERE run_id=? AND kind='run_failure'", (response.headers.get("X-Run-ID", ""),))
    assert response.status_code == 200, json.loads(failure["payload_json"]) if failure else {}
    assert forced and len(requests) == 2
    assert response.json()["verification"]["release_status"] == "limited"


def test_source_change_after_review_cannot_release_stale_candidate(account, monkeypatch):
    save = main._save_answer
    originals = []
    def changed(run, result, trace):
        candidate = result["workflow_state"].get("candidate")
        assert candidate is not None
        with connection() as db:
            row = db.execute("SELECT indication FROM formulas WHERE name=?", (candidate["plan"]["name"],)).fetchone()
            originals.append((candidate["plan"]["name"], row[0]))
            db.execute("UPDATE formulas SET indication=indication || ' synthetic revision' WHERE name=?", (candidate["plan"]["name"],))
        return save(run, result, trace)
    monkeypatch.setattr(main, "_save_answer", changed)
    try:
        assert chat(account).status_code == 503
        run = one("SELECT id FROM chat_runs WHERE user_id=? ORDER BY created_at DESC LIMIT 1", (account[2],))
        assert one("SELECT COUNT(*) AS n FROM release_permits WHERE run_id=? AND status='consumed'", (run["id"],))["n"] == 0
    finally:
        with connection() as db:
            for name, indication in originals:
                db.execute("UPDATE formulas SET indication=? WHERE name=?", (indication, name))


@pytest.mark.parametrize("defer_blocks,skip_cross_check", [(False, False), (True, False), (True, True)])
def test_long_clinical_review_reads_all_artifacts_within_budget(account, monkeypatch, defer_blocks, skip_cross_check):
    from app.agents import multi
    from app.context_budget import budget_request
    from test_model import configure, output

    original_graph, original_review = multi.run_agent_graph, agent.review
    calls = []
    if defer_blocks:
        projection = agent.review_projection

        def with_blocks(package):
            data = projection(package)
            for i in range(15):
                data["text_blocks"][f"Z{i:02}"] = "合成审核记录" * 36 + f"尾标{i}"
            return data

        monkeypatch.setattr(agent, "review_projection", with_blocks)

    async def longer_assessment(**kwargs):
        result = await original_graph(**kwargs)
        if kwargs["role"] == "bianzheng":
            result.output.update(conclusion=("合成辨证依据与鉴别条件" * 9 + "。") * 12,
                                 summary="合成辨证摘要" * 15)
        return result

    async def compatible(package, state, maximum_steps, maximum_tools):
        expected = report(package).model_dump()
        if skip_cross_check:
            criterion = next(c for c in expected["criteria"] if c["criterion"] == "cross_artifact_consistency")
            criterion["status"] = "not_applicable"
        def respond(request):
            body = json.loads(request.content)
            messages = body["messages"]
            system = messages[0]["content"]
            calls.append(budget_request(messages, [], "reviewer")[2]["estimated_input_tokens"])
            if len(calls) == 1:
                args = {"artifact_refs": [{"artifact_id": a.artifact_id, "revision": a.revision,
                                           "payload_sha256": a.payload_sha256} for a in package.artifacts]}
                if defer_blocks:
                    assert "尾标14" not in messages[1]["content"]
                    assert all(a.artifact_id in messages[1]["content"] for a in package.artifacts)
                return output(json.dumps({"tool_calls": [{"name": "read_review_artifact", "arguments": args}]}),
                              usage={"prompt_tokens": 7800, "completion_tokens": 200} if defer_blocks else None)
            if defer_blocks:
                assert "尾标14" in messages[1]["content"]
            assert ("合成辨证依据与鉴别条件" * 9 + "。") * 12 in messages[1]["content"]
            return output(json.dumps(expected if "最后一次决策" in system else {"final": expected}))
        with monkeypatch.context() as local:
            configure(local, respond)
            model.invocation.get().tool_protocol = "json"
            local.setenv("QIWEN_MODEL_REVIEWER_CONTEXT_LIMIT", "32768")
            local.setenv("QIWEN_MODEL_REVIEWER_OUTPUT_RESERVE", "4096")
            return await original_review(package, state, maximum_steps, maximum_tools)

    monkeypatch.setattr(multi, "run_agent_graph", longer_assessment)
    monkeypatch.setattr(agent, "review", compatible)
    result = chat(account)
    if skip_cross_check:
        # A skipped cross-artifact check still blocks the candidate; the turn
        # publishes the restricted summary instead of ending empty.
        assert result.status_code == 200 and len(calls) == 2
        body = result.json()
        assert body["verification"]["release_status"] == "limited" and not body["verification"]["main_chain_completed"]
        assert not body["message"]["prescription"]
        run_id = result.headers.get("X-Run-ID")
        assert one("SELECT COUNT(*) AS n FROM release_permits WHERE run_id=? AND status='consumed' "
                   "AND json_extract(payload_json,'$.candidate_id') IS NOT NULL", (run_id,))["n"] == 0
        return
    failure = one("SELECT payload_json FROM conversation_diagnostics WHERE run_id IN (SELECT id FROM chat_runs WHERE user_id=?) AND kind='run_failure'", (account[2],))
    assert result.status_code == 200, (calls, str(json.loads(failure["payload_json"]).get("capacity", {})) if failure else {})
    assert result.json()["verification"]["main_chain_completed"]
    assert len(calls) == 2 and max(calls) <= 28160
