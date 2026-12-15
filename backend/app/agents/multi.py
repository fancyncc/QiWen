from __future__ import annotations

import asyncio
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .runtime import AgentRun, run_agent_graph
from .tools import attachment_tools
from .tools import (CLASSICS_TOOL, COMPATIBILITY_TOOL, DOSAGE_TOOL, FORMULA_TOOL, HERB_TOOL,
                    PROFILE_TOOL, USER_RISK_TOOL)
from .. import model
from ..db import one
from ..context import clinical_context, clinical_bundle
from ..symptoms import duration_text
from ..clinical_output import ASSESSMENT_STYLE, FORMULA_STYLE, ClinicalAssessmentFields, KnowledgeAnswer, assessment_text
from ..prescription import CandidatePlan, migrate_plan, names
from ..consultation_followup import (InformationGap, FOLLOWUP_RULE, TREATMENT_RULE, needs_patient_answer, answer_preferences,
                                    question_text, followup_response, pending_inquiry)


class BianzhengArtifact(ClinicalAssessmentFields):
    knowledge_answers: list[KnowledgeAnswer] = Field(default_factory=list, max_length=12)
    historical_fact_ids: list[str] = Field(default_factory=list, max_length=64,
        description="只能引用allowed_historical_fact_ids中的既往诊疗记录ID；本次阴性症状不属于历史，目录为空必须填[]。")
    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["completed", "need_user_input"]
    conclusion: str = Field(max_length=3000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=30)
    uncertainties: list[str] = Field(default_factory=list, max_length=20)
    question: str = Field(default="", max_length=500,
        description="status=need_user_input或information_gap=patient时必填一至三个具体问题，合为一个字符串。")
    information_gap: InformationGap
    followup_reason: str = Field(default="", max_length=500)
    summary: str = Field(default="", max_length=1000)


class FormulaArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["completed", "need_user_input"]
    plan: CandidatePlan | None = None
    supporting_fact_ids: list[str] = Field(default_factory=list, max_length=10)
    opposing_fact_ids: list[str] = Field(default_factory=list, max_length=10)
    evidence_ids: list[str] = Field(default_factory=list, max_length=40)
    uncertainties: list[str] = Field(default_factory=list, max_length=20)
    question: str = Field(default="", max_length=500)
    information_gap: InformationGap
    followup_reason: str = Field(default="", max_length=500)
    comparison: str = Field(default="", max_length=2000)
    non_drug_advice: list[Annotated[str, Field(min_length=1, max_length=240)]] = Field(default_factory=list, max_length=4)
    medical_guidance: list[Annotated[str, Field(min_length=1, max_length=240)]] = Field(default_factory=list, max_length=4)


class FormulaKnowledge(FormulaArtifact):
    plan: None = None


class HerbReviewArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["approved", "revise", "clarify", "rejected"]
    problems: list[str] = Field(default_factory=list, max_length=30,
                                description="实际知识或候选错误：相关药材过敏、配伍冲突、来源/标识不符等；个人适用性待确认写uncertainties")
    required_actions: list[str] = Field(default_factory=list, max_length=30)
    evidence_ids: list[str] = Field(default_factory=list, max_length=40,
        description="仅填本阶段成功工具返回的source_ids或evidence[].id，未提供编号时留空；禁止填写工具调用ID、药名或上游引用")
    question: str = Field(default="", max_length=500)
    information_gap: InformationGap
    followup_reason: str = Field(default="", max_length=500)
    uncertainties: list[str] = Field(default_factory=list, max_length=20, description="剩余待医师核对事项，不等同于已发现药材知识错误")
    clinical_review: str = Field(default="", max_length=2400)


def _clinical_task(state: dict) -> dict:
    """Workflow owns dispatch, permissions and provenance. The clinical bundle
    already carries the current message, profile, facts and their sources."""
    task = state.get("stage_task") or {}
    return {key: task[key] for key in ("expert", "purpose", "goal_text", "issue_ids", "evidence_ids")
            if task.get(key)}


def _followup_rules(bundle, *, assessment=False):
    # Read the same frozen progress as the model. Never make a second database
    # query, and do not include instructions for reopening a completed inquiry.
    progress = json.loads(next(i.content for i in bundle.items if i.id == "inquiry-progress"))
    if assessment and not progress["routine_questions_closed"] and not progress["final_reference_requested"]:
        return FOLLOWUP_RULE
    boundary = (
        "用户已要求根据现有资料整理受限参考，不追加常规追问；未知保留局限，安全门禁独立执行。"
        if progress["final_reference_requested"] else
        "常规追问预算已用尽，不再提问。使用现有事实完成受限分析，保留未知；安全门禁独立执行。"
        if progress["routine_questions_closed"] else
        "按共享追问进度执行，每轮最多三项。patient仅问影响判断且尚未回答的必要新问题，"
        "第二轮须用followup_reason说明将如何影响选择。已答一轮后不再追问可选资料。"
    )
    return (boundary + "information_gap：none无缺项，optional可选未知，evidence缺少证据须查询或说明局限，不能让用户代查。"
            "结合问答原文与逐项释义，提问不是事实。单个“没有”不否定多项，明确全称回答仅适用于对应是非项。"
            "不得将未知、否认或饮食偏好推断为症状。保留矛盾、已知过敏及舌脉自述；不重复询问。"
            + ("" if assessment else TREATMENT_RULE))


def _query(state: dict) -> str:
    return state.get("search_query") or " ".join(state.get("symptoms", [])) or state.get("message", "")[:200]


def _traces(state: dict, agent: str, run: AgentRun) -> dict:
    return {**state.get("agent_traces", {}), agent: run.trace}


def _artifacts(state: dict, agent: str, value: dict) -> dict:
    return {**state.get("agent_artifacts", {}), agent: value}


def pause_for_answer(state: dict, agent: str, artifact: dict, run: AgentRun) -> dict:
    question = question_text(artifact)
    return {"agent_stop": "need_user_input", "clarification_stage": agent, "intent_type": "consult",
            "response": followup_response(state, artifact, assessment=agent == "bianzheng"),
            "pending_question": question, "pending_context": state.get("episode_text", ""),
            **pending_inquiry(state, artifact, agent),
            **({"diagnosis": artifact.get("conclusion", ""), "preliminary_analysis": True} if agent == "bianzheng" else {}),
            "agent_traces": _traces(state, agent, run), "agent_artifacts": _artifacts(state, agent, artifact)}


def can_analyze_provisionally(state: dict, *, require_duration: bool = True) -> bool:
    safe = state.get("safety_state", {})
    return bool(safe.get("subject_confirmed") and state.get("symptoms")
                and not state.get("symptom_pending") and state.get("preflight", {}).get("decision") in {"allow", "clarify"}
                and not state.get("preflight", {}).get("question_keys")
                and (not require_duration or duration_text(state.get("episode_text", "")) or any(
                    f.get("duration_text") and f.get("subject") == safe.get("subject")
                    and f.get("time_scope") == "current" and not f.get("superseded_by") and not f.get("archived_episode")
                    for f in state.get("symptom_facts", []))))


def provisional_updates(state: dict, artifact: dict) -> dict:
    reason = ("四诊资料尚不完整，辨证及处方参考需结合剩余缺项由医师复核"
              if artifact.get("information_gap") == "optional" else "可用文献或候选依据不足，本轮仅作知识对照，不能确定个人处方")
    questions = artifact.get("uncertainties", [])
    return {"analysis_only": bool(state.get("analysis_only") or artifact.get("information_gap") != "optional"), "preliminary_analysis": True,
            "manual_review_reasons": list(dict.fromkeys([*state.get("manual_review_reasons", []), reason])),
            "analysis_questions": list(dict.fromkeys([*state.get("analysis_questions", []), *questions]))[:3]}


def _mock_diagnosis(state: dict) -> dict:
    symptoms = "、".join(state.get("symptoms", [])) or "所述不适"
    denied = "、".join(state.get("denied_symptoms", []))
    return {"status": "completed", "information_gap": "none",
            "conclusion": (f"根据已提供信息，用户描述主要涉及{symptoms}。"
                           + (f"用户表示没有{denied}。" if denied else "")
                           + "现有信息不足以确定证型，以下仅展示多 Agent 分析流程。"),
            "evidence_ids": [row["id"] for row in state.get("docs", [])],
            "uncertainties": ["缺少面诊和完整临床资料"], "question": ""}


def _classics_from_run(run: AgentRun) -> tuple[list[dict], dict]:
    documents, warnings, statuses, attempts = [], [], [], []
    for observation in run.observations:
        if observation.get("tool") != "search_classics":
            continue
        if observation.get("status") != "success":
            statuses.append("dependency_error")
            warnings.append("古籍工具未完成，本轮没有取得该次检索证据。")
            attempts.append({"outcome": "dependency_error", "error_type": observation.get("error", "ToolFailure")})
            continue
        result = observation.get("result", {})
        statuses.append(result.get("status", "unknown"))
        if result.get("retrieval_trace"):
            attempts.append(result["retrieval_trace"])
        if result.get("warning"):
            warnings.append(result["warning"])
        for item in result.get("documents", []):
            row = one("SELECT id,title,chapter,body,metadata FROM corpus WHERE id=?", (item.get("id"),))
            if row is None:
                from ..evidence_sources import source_lookup
                row = source_lookup([]).get(item.get("id"))
            if row and item.get("excerpt") and item["excerpt"] in row["body"]:
                row["retrieval"] = {**item.get("retrieval", {}), "evidence": item["excerpt"],
                                    "admitted_by": item.get("retrieval", {}).get("admitted_by", "agent_tool")}
                documents.append(row)
    unique = {row["id"]: row for row in documents}
    documents = list(unique.values())
    trace = {"requested_mode": "agent", "active_mode": "agent_tool",
             "outcome": "success" if documents else statuses[-1] if statuses else "not_called",
             "attempts": attempts,
             "warning": " ".join(dict.fromkeys(warnings)),
             "rerank": {"status": statuses[-1] if statuses else "not_called"},
             "selected": [{"id": row["id"], "title": row["title"], "chapter": row["chapter"]}
                          for row in documents]}
    for source, row in zip(trace["selected"], documents):
        source["excerpt"] = row["retrieval"]["evidence"]
    return documents, trace


async def bianzheng_agent(state: dict) -> dict:
    query = _query(state)
    final = _mock_diagnosis(state)
    final["knowledge_answers"] = [{**item, "answer": "当前为Mock工程演示，本轮未生成真实模型的知识解释；该问题已记录，尚缺可核验的回答。",
                                  "status": "insufficient_evidence", "evidence_ids": []} for item in state.get("knowledge_query_items", [])]
    skip_classics = answer_preferences(state).get("skip_classics", False)
    direct = model.MODEL_MODE != "mock" and state.get("identity_mode") == "clinical"

    def planner(step: int, observations: list[dict]) -> dict:
        if step == 1:
            return {"tool": "get_patient_profile", "arguments": {}}
        if step == 2 and not skip_classics:
            return {"tool": "search_classics", "arguments": {"query": query}}
        completed = {**final, "evidence_ids": [item["id"] for observation in observations
                                                if observation.get("tool") == "search_classics"
                                                for item in observation.get("result", {}).get("documents", [])]}
        if completed.get("status") == "completed" and any(item["status"] != "supported" for item in completed.get("knowledge_answers", [])):
            completed["information_gap"] = "evidence"
        return {"final": completed}

    bundle = clinical_bundle(state)
    from ..fact_catalog import catalog
    facts = catalog(state)
    supporting = [key for key, row in facts.items() if "support" in row["allowed_usages"]]
    task = json.dumps({
        "goal": ("本轮仅整理辨证假设与不确定性，不拟定个人用药。已明确的非草药过敏保留待复核，不单独阻断辨证知识分析；必要症状资料不足仍正常追问。"
                 if state.get("analysis_only") else "形成有证据支持、明确不确定性的辨证假设；资料不足时请求用户补充。"),
        "symptoms": state.get("symptoms", []),
        "stage_task": _clinical_task(state),
        "review_requirements": state.get("workflow_state", {}).get("repair_ticket"),
        "denied_symptoms": state.get("denied_symptoms", []), "retrieval_query": query,
        "allowed_supporting_fact_ids": supporting,
        "allowed_historical_fact_ids": [key for key, row in facts.items() if "history" in row["allowed_usages"]],
        "patient_context": clinical_context(state, bundle),
        "followup_rule": _followup_rules(bundle, assessment=True),
        "completion_rule": ASSESSMENT_STYLE + "supporting_fact_ids逐字取allowed_supporting_fact_ids中实际相关项，不用否定、背景或消息ID。"
                           "每项表现关联事实目录ID；未提及不等于无或排除，未登记描述待核实。只追问预算内尚未回答的必要鉴别项。",
        "display_summary": "syndrome_assessments仅列平行候选及各自依据，不设置主要方向，不通过排序指定首选。summary概括实际依据与不确定性，不输出内部思维链。",
        "knowledge_subqueries": state.get("knowledge_subqueries", []),
        "knowledge_query_items": state.get("knowledge_query_items", []),
        "knowledge_answer_rule": ("knowledge_answers仅逐项复制knowledge_query_items的query_id与question，每项一次，无项目填[]。"
                                  "supported必须有非空回答和实际可见文献ID。未检索到依据或等待下游核查方药时，"
                                  "填status=insufficient_evidence，evidence_ids=[]，answer说明尚缺的依据。"
                                  "各层evidence_ids禁止填患者事实、问题编号、工具名或方名。"),
    }, ensure_ascii=False, separators=(",", ":"))
    run = await run_agent_graph(name="辨证 Agent", role="bianzheng", task=task, state=state, bundle=bundle,
                                tools=[PROFILE_TOOL, *([] if skip_classics else [CLASSICS_TOOL]), *attachment_tools(state)],
                                output_schema=BianzhengArtifact, mock_planner=planner, max_steps=6,
                                initial_tool_calls=[{"id": "prefetch-clinical-classics", "name": "search_classics", "arguments": {"query": query[:300]}}]
                                                   if direct and not skip_classics else None,
                                finalize_after_initial_tools=direct)
    artifact = run.output
    agent_docs, retrieval_trace = _classics_from_run(run)
    merged_docs = {row["id"]: row for row in [*state.get("docs", []), *agent_docs]}
    search_count = sum(item.get("tool") == "search_classics" for item in run.observations)
    retrieval_updates = {
        "docs": list(merged_docs.values()), "search_required": search_count > 0,
        "search_attempts": state.get("search_attempts", 0) + search_count,
        "retrieval_trace": retrieval_trace,
        "retrieval_history": [*state.get("retrieval_history", []), retrieval_trace] if search_count else state.get("retrieval_history", []),
        "retrieval_warning": retrieval_trace["warning"],
    }
    context = model.invocation.get()
    if context and context.emit and artifact.get("conclusion"):
        context.emit("candidate.delta", {"channel": "body", "text": artifact["conclusion"]})
    if needs_patient_answer(artifact):
        return {**retrieval_updates, **pause_for_answer(state, "bianzheng", artifact, run)}
    preliminary = artifact["status"] == "need_user_input" or artifact.get("information_gap") in {"optional", "evidence"}
    clinical_result = assessment_text(artifact)
    return {**retrieval_updates, "agent_stop": "", "diagnosis": clinical_result, "bianzheng_note": clinical_result,
            **(provisional_updates(state, artifact) if preliminary else {}),
            "agent_traces": _traces(state, "bianzheng", run),
            "agent_artifacts": _artifacts(state, "bianzheng", artifact)}


def bianzheng_route(state: dict) -> str:
    return "stop" if state.get("agent_stop") == "need_user_input" else "continue"


def _mock_plan(state: dict, revision: bool) -> dict:
    if revision:
        return {"name": "安全审查后未提供候选方剂", "herbs": []}
    symptoms = state.get("symptoms", [])
    name = ("酸枣仁汤" if any(item in symptoms for item in ("失眠", "睡眠"))
            else "桂枝汤" if any(item in symptoms for item in ("怕冷", "鼻塞")) else "")
    if not name:
        return {"name": "暂无匹配的示例方剂", "herbs": []}
    row = one("SELECT name,structured_herbs FROM formulas WHERE name=?", (name,))
    return migrate_plan({"name": row["name"], "herbs": json.loads(row["structured_herbs"])} if row
                        else {"name": "基础方剂数据缺失", "herbs": []})


async def formula_agent(state: dict) -> dict:
    revision = bool(state.get("safety_errors"))
    context = model.invocation.get()
    assessment_unavailable = bool(context and context.stage_limits.get("bianzheng"))
    mock_plan = _mock_plan(state, revision)
    formula_query = " ".join(state.get("symptoms", [])) or state.get("diagnosis", "")[:100] or _query(state)
    herb_names = names(mock_plan)

    def planner(step: int, _observations: list[dict]) -> dict:
        if step == 1:
            return {"tool": "search_formulas", "arguments": {"query": mock_plan["name"] if herb_names else formula_query}}
        if not revision and 2 <= step < 2 + min(2, len(herb_names)):
            return {"tool": "lookup_herb", "arguments": {"name": herb_names[step - 2]}}
        if not revision and step == 2 + min(2, len(herb_names)) and herb_names:
            return {"tool": "check_herb_compatibility", "arguments": {"herbs": herb_names}}
        return {"final": {"status": "completed", "information_gap": "none", "plan": None if compare or assessment_unavailable else mock_plan,
                           "evidence_ids": [source for herb in mock_plan.get("herbs", [])
                                            for source in herb.get("source_ids", [])],
                           "uncertainties": (["候选剂量仍需人工复核"] if herb_names else []), "question": ""}}

    bundle = clinical_bundle(state)
    compare = answer_preferences(state).get("comparison_only")
    direct = model.MODEL_MODE != "mock" and state.get("identity_mode") == "clinical"
    task = json.dumps({
        "goal": ("结合已有初步辨证及已回答资料，检索有来源的方剂，尽量形成带条件的处方参考及具体组成，剂量全部留空，不确认个人适用性。已明确的非草药过敏保留待医师复核。无证据支持候选时如实说明，不编造条目。"
                 if state.get("analysis_only") else "根据辨证产物形成结构化候选方剂。先查询方剂和药材，缺少剂量证据时必须留空，不得猜测。"),
        "diagnosis": state.get("diagnosis", ""), "symptoms": state.get("symptoms", []),
        "review_feedback": state.get("safety_errors", []),
        "stage_task": _clinical_task(state),
        "review_requirements": state.get("workflow_state", {}).get("repair_ticket"),
        "patient_context": clinical_context(state, bundle),
        "followup_rule": _followup_rules(bundle),
        "available_dosage_evidence": "需要时调用 get_dosage_evidence，不得从模型常识补充",
        "daily_guidance_rule": "non_drug_advice仅写与已有资料相关的日常生活建议，不含药材、方剂、剂量或服法。medical_guidance说明面诊与就医条件；未报告的危险症状只可写为如果出现时的就医条件。无依据留空。",
        "answer_preferences": answer_preferences(state),
        "completion_rule": FORMULA_STYLE + "选方仅引用事实目录允许的supporting_fact_ids及opposing_fact_ids，纯知识对照无个人依据时为空。实际检索方剂和药材，按批查询。逐项沿用来源herb_id、name、source_ids；未核验剂量省略dosage字段。"
                           "追问后可选缺项不单独导致plan=null；无依据时说明具体缺口。",
    }, ensure_ascii=False, separators=(",", ":"))
    if compare:
        request = json.loads(task)
        request.update(goal="仅做用户指定的方剂知识对照。用search_formulas精确查方名，禁止为患者选方或生成用药方案，plan=null。",
                       followup_rule="本阶段不追问个人选方条件，未匹配如实说明。",
                       completion_rule="comparison用单段简明列出命中的方名、实际出处、组成、条目适用条件及禁忌。禁忌为空须注明未载不等于安全。与自述事实区分，不提供用量或服法，不推断个人适用。仅引用真实检索结果，未返回证据ID留空。information_gap按知识核对所需证据判断，不以未开处方为证据不足。")
        task = json.dumps(request, ensure_ascii=False, separators=(",", ":"))
    if assessment_unavailable:
        request = json.loads(task)
        request.update(goal="辨证模型未形成有效结论。仅按已确认表现检索方剂知识，说明条目范围和未知，不选个人方剂，plan=null。",
                       followup_rule="模型执行失败不是患者缺资料，不为此重复追问。已有安全门禁保持有效。")
        task = json.dumps(request, ensure_ascii=False, separators=(",", ":"))
    run = await run_agent_graph(name="方剂 Agent", role="formula", task=task, state=state, bundle=bundle,
                                tools=[FORMULA_TOOL, HERB_TOOL, DOSAGE_TOOL, COMPATIBILITY_TOOL],
                                output_schema=FormulaKnowledge if compare or assessment_unavailable else FormulaArtifact,
                                mock_planner=planner, max_steps=8,
                                initial_tool_calls=[{"id": "prefetch-clinical-formulas", "name": "search_formulas",
                                                     "arguments": {"query": (state.get("message", "") if compare else formula_query)[:300]}}]
                                                   if direct else None,
                                finalize_after_initial_tools=direct)
    artifact = run.output
    if needs_patient_answer(artifact):
        return pause_for_answer(state, "formula", artifact, run)
    from ..formula_selection import repair_source_choice
    from .runtime import _execute_tool
    sources = [row for observation in (run.visible if run.visible is not None else run.observations)
               if observation.get("tool") == "search_formulas" and observation.get("status") == "success"
               for row in observation.get("result", {}).get("formulas", [])]
    if not sources and not any(item.get("result", {}).get("formulas") for item in run.observations):
        # Even a model that prematurely ends must obtain source data. Keep this
        # read-only lookup in the public execution trace like model tool calls.
        result = await _execute_tool(FORMULA_TOOL, state, {"query": formula_query[:300] or _query(state)[:300]})
        observation = {"step": len(run.trace) + 1, "tool": "search_formulas", "status": "success",
                       "arguments": {"query": formula_query[:300]}, "result": result}
        run.observations.append(observation)
        run.trace.append(observation)
        sources = result["formulas"]
    proposed = artifact.get("plan") or {"name": "", "herbs": []}
    source_safety_notes = []
    if model.MODEL_MODE != "mock" and not compare and not assessment_unavailable and not run.limitation:
        candidate_input = {**proposed, "information_gap": artifact["information_gap"]}
        try:
            reserve = 2 * model.role_config("reviewer").timeout + model.role_config("herb").timeout
            if state.get("partial_answer"):
                reserve += model.role_config("synthesis").timeout
            allowance = min(model.role_config("formula").timeout, context.budget.remaining() - reserve) if context else model.role_config("formula").timeout
            async with asyncio.timeout(max(.001, allowance)):
                repaired = await repair_source_choice(state, candidate_input, sources, model.acomplete_json)
        except (TimeoutError, model.ModelServiceError) as exc:
            if isinstance(exc, model.ModelServiceError) and model.failure_details(exc)["category"] not in {
                    "timeout", "connection", "upstream_unavailable", "rate_limited"}:
                raise
            from ..conversation_store import diagnostic
            reason = "本轮未能完成候选与方剂来源的匹配，暂不形成个人方剂方案。"
            diagnostic(state.get("run_id"), "formula", "source_repair_unavailable", {"reason": type(exc).__name__})
            artifact = {**artifact, "plan": None, "information_gap": "evidence", "comparison": reason,
                        "uncertainties": list(dict.fromkeys([*artifact.get("uncertainties", []), reason]))[:20]}
            if context:
                context.stage_limits["formula"] = "source_repair_unavailable"
            repaired = candidate_input
        if repaired is not candidate_input:
            source_safety_notes = repaired.get("safety_notes", [])
            artifact = {**artifact, "plan": {key: repaired[key] for key in ("name", "herbs")},
                        "information_gap": repaired.get("information_gap", artifact["information_gap"]),
                        "comparison": repaired.get("rationale") or artifact.get("comparison", ""),
                        "supporting_fact_ids": [], "opposing_fact_ids": []}
    # No plan is an evidence limitation, not a fabricated request for patient data.
    preliminary = (not compare and not artifact.get("plan")) or artifact.get("information_gap") in {"optional", "evidence"}
    plan = migrate_plan(artifact.get("plan") or {"name": "本轮未形成个人方剂候选", "herbs": []})
    for herb in plan.get("herbs", []):
        herb["verification_status"] = "unverified"
        if answer_preferences(state).get("omit_dose") or state.get("analysis_only") or not artifact.get("plan") or artifact.get("information_gap") == "evidence":
            herb["dosage"].update(min=None, max=None)
    artifact = {**artifact, "plan": plan if artifact.get("plan") is not None else None}
    context = model.invocation.get()
    if context:
        context.stage_artifacts["formula"] = artifact
        context.stage_observations["formula"] = run.observations
        # Source repair programmatically copies validated source composition.
        context.stage_sources["formula"] = sources
    return {"agent_stop": "", "treatment_plan": plan, "formula_note": f'候选方剂：{plan["name"]}',
            "formula_reasoning": artifact.get("comparison", ""), "treatment_safety_notes": source_safety_notes,
            "non_drug_advice": artifact.get("non_drug_advice", []), "medical_guidance": artifact.get("medical_guidance", []),
            **(provisional_updates(state, artifact) if preliminary else {}),
            "safety_errors": [], "reviewer_approved": True,
            "safety_retry_count": state.get("safety_retry_count", 0) + (1 if revision else 0),
            "agent_traces": _traces(state, "formula", run),
            "agent_artifacts": _artifacts(state, "formula", artifact)}


def formula_route(state: dict) -> str:
    return "stop" if state.get("agent_stop") == "need_user_input" else "continue"


async def herb_agent(state: dict) -> dict:
    plan = state.get("treatment_plan", {})
    herb_names = names(plan)
    direct = model.MODEL_MODE != "mock" and state.get("identity_mode") == "clinical"
    # Search rank is not a prescription. Only look up a non-selected formula
    # as knowledge when the patient explicitly named that exact entry.
    reference_name = None
    if not herb_names:
        from ..consultation_followup import requested_formula
        entry = requested_formula(state)
        if entry:
            reference_name = entry["name"]
            herb_names = [herb["name"] for herb in entry["herbs"]]
    if direct and not herb_names:
        # There is no drug object to inspect. Record that absence rather than
        # asking the model to invent a composition or call missing data a
        # compatibility conflict. This is explicitly NOT a safety approval.
        from ..stage_acceptance import accept_stage
        from ..conversation_store import diagnostic
        artifact = HerbReviewArtifact(status="rejected", information_gap="evidence", problems=[],
            clinical_review="本轮没有个人候选或已确认的方剂条目，未执行具体药材核验；不能确认配伍、剂量或个人用药安全。",
            uncertainties=["没有具体药材核验对象，本草核对未完成；已有患者风险仍须独立审核。"],
            required_actions=["后续形成候选后，须逐味核对来源、配伍、个人风险及所需剂量依据。"]).model_dump()
        context = model.invocation.get()
        accept_stage("herb", state, artifact, context=context)
        if context:
            context.stage_artifacts["herb"] = artifact
            context.stage_observations["herb"] = []
            context.stage_visible["herb"] = []
            context.stage_limits["herb"] = "no_review_target"
        diagnostic(state.get("run_id"), "herb", "no_review_target", {"status": "not_performed", "approved": False})
        return {"agent_stop": "", "herb_review": artifact, "herb_note": artifact["clinical_review"],
                **provisional_updates(state, artifact),
                "agent_traces": {**state.get("agent_traces", {}), "herb": [{"status": "not_performed", "reason": "no_review_target"}]},
                "agent_artifacts": _artifacts(state, "herb", artifact)}

    def planner(step: int, observations: list[dict]) -> dict:
        if step == 1:
            return {"tool": "get_patient_profile", "arguments": {}}
        if herb_names and step == 2:
            return {"tool": "check_herb_compatibility", "arguments": {"herbs": herb_names}}
        if herb_names and step == 3:
            return {"tool": "check_user_risks", "arguments": {"herbs": herb_names}}
        dosage_index = step - 4
        if 0 <= dosage_index < len(herb_names):
            return {"tool": "lookup_herb" if state.get("analysis_only") else "get_dosage_evidence",
                    "arguments": {"name": herb_names[dosage_index]}}
        problems = []
        evidence_ids = []
        for observation in observations:
            result = observation.get("result", {})
            if isinstance(result, dict):
                problems.extend(result.get("violations", []))
                problems.extend(f"画像提示可能对{name}过敏" for name in result.get("allergy_risks", []))
                problems.extend(f"画像存在需人工复核的特殊风险：{name}" for name in result.get("special_risks", []))
                evidence_ids.extend(item["id"] for item in result.get("evidence", []) if item.get("id"))
        status = "revise" if problems else "approved"
        return {"final": {"status": status, "information_gap": "none", "problems": list(dict.fromkeys(problems)),
                           "required_actions": (["修改候选后重新进行本草审查"] if problems else []),
                           "evidence_ids": list(dict.fromkeys(evidence_ids)), "question": ""}}

    bundle = clinical_bundle(state)
    task = json.dumps({
        "goal": ("核对已检索药材的知识内容。status=approved只表示本次文献组成和药材内容未发现实际错误，不批准个人用药。"
                 "已知非草药过敏的相关性待医师复核，写uncertainties与required_actions，不单凭此列为problems或返回revise/rejected。"
                 "剂量留空、舌脉细项未知等仅限制个人适用性，已取得药材条目时information_gap=optional。"
                 "确实存在相关草药过敏、配伍冲突或来源错误时必须写problems并revise/rejected；不能为展示处方而忽略真实风险。"
                 if state.get("analysis_only") or state.get("preliminary_analysis")
                 else "独立审查候选药材与当前画像、配伍和剂量证据。未知药物相互作用必须标记人工复核。"),
        "candidate": plan,
        "stage_task": _clinical_task(state),
        "review_requirements": state.get("workflow_state", {}).get("repair_ticket"),
        "patient_context": clinical_context(state, bundle),
        "followup_rule": _followup_rules(bundle),
        "reference_herbs": herb_names, "answer_preferences": answer_preferences(state),
        "completion_rule": "实际调用lookup_herb查询药材。任何工具返回非空violations、allergy_risks或special_risks时禁止approved，逐项说明并revise或rejected。clinical_review面向用户解释本方药物如何配合治法、具体过敏/禁忌/配伍风险、炮制与剂量待核对项；用具体药名说明理由，不罗列整篇本草词典，不只写审查状态，不输出数值剂量或服法。仅缺可选舌脉写入uncertainties，不作为配伍错误。不推定未报告的体质或过敏，不把知识核对当作个人用药批准。",
    }, ensure_ascii=False, separators=(",", ":"))
    if not plan.get("herbs"):
        request = json.loads(task)
        request["goal"] = ("没有个人候选。只对照用户点名的知识条目" + reference_name + "，逐味核对来源、禁忌及未知项，不作个人适用性结论。"
                           if reference_name else "没有个人候选或已确认的方剂条目。仅核查已有安全事实和未解决风险，不能选药、推定组成、编造药材核查结果或给用药建议。")
        request["completion_rule"] = ("clinical_review明确核查范围和局限。如有点名条目，逐味lookup_herb并用全部药名查配伍和用户风险，说明出处与禁忌。任何风险均须报告，不得忽略工具风险。"
                                      "没有具体药材时，不能宣称已核验配伍、剂量或个人适用性。"
                                      "缺少候选或来源属于information_gap=evidence及uncertainties，不能虚构成配伍冲突或已发现的药物问题。problems只列实际发现的风险或错误。")
        request["followup_rule"] = "不代替方剂阶段选方；证据缺口不能交给用户代查。"
        if reference_name and answer_preferences(state).get("comparison_only"):
            request["completion_rule"] += ("程序会逐味展示实际查询条目，clinical_review只需概括核对范围、配伍结论、风险及未明项。"
                "按知识核对任务判断information_gap。无个人处方，不查剂量，不将未开处方列为错误。条目禁忌缺失须明示未知，禁止推断安全。")
        task = json.dumps(request, ensure_ascii=False, separators=(",", ":"))
    run = await run_agent_graph(name="本草 Agent", role="herb", task=task, state=state, bundle=bundle,
                                tools=[PROFILE_TOOL, HERB_TOOL, DOSAGE_TOOL, COMPATIBILITY_TOOL, USER_RISK_TOOL],
                                output_schema=HerbReviewArtifact, mock_planner=planner,
                                max_steps=min(12, 5 + len(herb_names)),
                                initial_tool_calls=([{"id": f"prefetch-herb-{i}", "name": "lookup_herb", "arguments": {"name": name}}
                                                     for i, name in enumerate(herb_names)]
                                    + ([{"id": "prefetch-compatibility", "name": "check_herb_compatibility", "arguments": {"herbs": herb_names}},
                                        {"id": "prefetch-patient-risks", "name": "check_user_risks", "arguments": {"herbs": herb_names}}]
                                       if herb_names else [])
                                    + [{"id": f"prefetch-dosage-{i}", "name": "get_dosage_evidence", "arguments": {"name": item["name"]}}
                                       for i, item in enumerate(plan.get("herbs", [])) if item.get("dosage", {}).get("min") is not None])
                                                   if direct else None,
                                finalize_after_initial_tools=direct)
    artifact = run.output
    if needs_patient_answer(artifact):
        return {**pause_for_answer(state, "herb", artifact, run), "herb_review": artifact}
    if artifact.get("information_gap") == "evidence" and artifact["status"] == "approved":
        # Missing evidence disallows medication. Do not turn the absence of
        # a dose into a fabricated dose mismatch. Preserve every real problem.
        artifact = {**artifact, "status": "rejected"}
    note = ("本草 Agent 审查通过；未知风险仍需医师或药师复核。" if artifact["status"] == "approved"
            else "本草 Agent 发现问题：" + "；".join(artifact["problems"]))
    return {"agent_stop": "", "herb_review": artifact, "herb_note": note,
            **(provisional_updates(state, artifact) if artifact.get("information_gap") in {"optional", "evidence"} else {}),
            "agent_traces": _traces(state, "herb", run),
            "agent_artifacts": _artifacts(state, "herb", artifact)}


def herb_route(state: dict) -> str:
    return "stop" if state.get("agent_stop") == "need_user_input" else "continue"


def synthesize_agents(state: dict) -> dict:
    return {"consultation_notes": [
        {"expert": "辨证", "content": state.get("bianzheng_note", "")},
        {"expert": "方剂", "content": state.get("formula_note", "")},
        {"expert": "本草", "content": state.get("herb_note", "")},
    ]}


async def review_agents(state: dict) -> dict:
    from ..workflow import _context, _review

    approved, reason = await _review(state.get("treatment_plan", {}), _context(state))
    herb_review = state.get("herb_review", {})
    if herb_review.get("status") != "approved":
        approved = False
        reason = "；".join(herb_review.get("problems", [])) or "本草 Agent 未批准候选"
    from ..prescription import fingerprint
    return {"reviewer_approved": approved,
            "reviewer_hash": fingerprint(state.get("treatment_plan", {})),
            "safety_errors": [] if approved else [reason[:500] or "独立审查未通过"]}
