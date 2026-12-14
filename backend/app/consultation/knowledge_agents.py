"""The same ordered specialist stages, scoped to public knowledge only."""
from __future__ import annotations

import json
import re

from .. import model
from ..agents.runtime import run_agent_graph
from ..agents.multi import BianzhengArtifact, FormulaArtifact, HerbReviewArtifact, _clinical_task
from ..agents.tools import CLASSICS_TOOL, FORMULA_TOOL, HERB_TOOL, attachment_tools
from ..classics import passage_excerpt


async def run(stage, state):
    question = state.get("knowledge_question") or state["message"]
    prior = state.get("agent_artifacts", {})
    if stage == "bianzheng":
        tools, schema, steps = [CLASSICS_TOOL, *attachment_tools(state)], BianzhengArtifact, 6
        if any(term in question for term in ("不用查古籍", "不需要查文献", "无需检索")):
            tools = [tool for tool in tools if tool.name != "search_classics"]

        def planner(step, observations):
            if step == 1 and not state.get("history_requested") and not re.search(r"^(你好|您好|嗨|谢谢|再见)|不用查古籍|无需检索|不需要查文献", question):
                return {"tool": "search_classics", "arguments": {"query": question[:300]}}
            docs = [doc for item in observations for doc in item.get("result", {}).get("documents", [])]
            conclusion = ("你好，可以询问中医概念、古籍与方药知识。" if re.fullmatch(r"(?:你好|您好|嗨|谢谢|再见)[！!。，,.\s]*", question)
                          else f"关于“{question}”：当前为Mock演示，" + ("以下列出实际取得的资料，尚未进行真实模型解释。" if docs else "本轮没有可引用的资料。"))
            if state.get("thread_history_records"):
                conclusion = "以下列示本次载入的本会话历史报告，不代表当前症状或全部历史：\n" + "\n".join(
                    f'- 版本{r["version_no"]}：{r["details"]}（原消息 {r["source"]["message_id"]}）' for r in state["thread_history_records"])
            elif state.get("history_requested"):
                conclusion = "当前会话未找到可核验的相应历史事实记录。"
            return {"final": {"status": "completed", "information_gap": "none" if docs else "evidence",
                "historical_fact_ids": [r["id"] for r in state.get("thread_history_records", [])],
                "conclusion": conclusion, "summary": conclusion, "syndrome_assessments": [], "evidence_ids": [d["id"] for d in docs],
                "uncertainties": [], "question": "", "followup_reason": "", "clinical_basis": [],
                "differentials": [], "treatment_principle": "", "supporting_fact_ids": [], "opposing_fact_ids": []}}
    elif stage == "formula":
        tools, schema, steps = [FORMULA_TOOL, HERB_TOOL], FormulaArtifact, 8

        def planner(step, observations):
            if step == 1 and re.search(r"方剂|桂枝汤|酸枣仁汤|四君子汤|四物汤", question):
                return {"tool": "search_formulas", "arguments": {"query": question[:300]}}
            rows = [row for item in observations for row in item.get("result", {}).get("formulas", [])]
            comparison = ("实际取得的方剂知识条目：" + "；".join(row["name"] + "：" + row["indication"] for row in rows)
                          if rows else "本问题未取得需要比较的具体方剂条目，未形成个人用药候选。")
            return {"final": {"status": "completed", "plan": None, "information_gap": "none" if rows else "evidence",
                "comparison": comparison, "evidence_ids": [], "uncertainties": [], "question": "", "followup_reason": ""}}
    else:
        tools, schema, steps = [HERB_TOOL], HerbReviewArtifact, 8

        def planner(step, observations):
            from ..safety import KNOWN
            explicit = sorted(name for name in KNOWN if name in question)
            if step <= len(explicit) and step < steps:
                return {"tool": "lookup_herb", "arguments": {"name": explicit[step - 1]}}
            rows = [item["result"] for item in observations if item.get("result", {}).get("found")]
            explanation = ("实际核对的药材条目：" + "；".join(row["name"] + "：" + row["effects"] for row in rows)
                           if rows else "已核对前序知识分析，本轮没有具体个人候选或需核对的药材组成。")
            return {"final": {"status": "approved", "information_gap": "none", "clinical_review": explanation,
                "problems": [], "required_actions": [], "evidence_ids": [], "uncertainties": [], "question": "", "followup_reason": ""}}

    task = {"goal": "公开知识任务。依当前专业职责回答原始问题并核对前序结果，不进行个人诊断或个人选方，不要求患者补充病情。"
                     "不相关的方剂或本草项明确不适用，不编造条目。必须真实完成当前专业阶段。"
                     "知识内容不含个人剂量或服药方法。辨证阶段conclusion直接解释问题，syndrome_assessments为空、treatment_principle留空。"
                     "方剂阶段plan必须为null，本草approved仅表示知识核对无异议。",
            "query": question, "stage_task": _clinical_task(state), "prior_artifacts": prior,
            "thread_history_records": state.get("thread_history_records", []),
            "history_rule": "历史资料仅当前会话，历史结论必须引用historical_fact_ids并区分报告、更正和当前性；不将历史症状当当前症状。",
            "review_requirements": state.get("workflow_state", {}).get("repair_ticket")}
    model.observe_input("knowledge_context", {"text": json.dumps(task, ensure_ascii=False)})
    result = await run_agent_graph(name={"bianzheng": "辨证 Agent", "formula": "方剂 Agent", "herb": "本草 Agent"}[stage],
        role=stage, task=json.dumps(task, ensure_ascii=False, separators=(",", ":")), state=state, tools=tools, output_schema=schema,
        mock_planner=planner, max_steps=steps)
    artifact = result.output
    if artifact.get("status") in {"need_user_input", "clarify"} or stage == "formula" and artifact.get("plan") is not None:
        raise model.InvalidModelOutput("Knowledge stage attempted a patient-specific task")
    from ..safety import contains_dosing
    prose = artifact.get("conclusion") or artifact.get("comparison") or artifact.get("clinical_review", "")
    if contains_dosing(prose):
        raise model.InvalidModelOutput("Knowledge stage contains dosing instructions")
    updates = {"agent_artifacts": {**prior, stage: artifact},
               "agent_traces": {**state.get("agent_traces", {}), stage: result.trace}, "agent_stop": ""}
    if stage == "bianzheng":
        from ..agents.multi import _classics_from_run
        actual_docs, retrieval_trace = _classics_from_run(result)
        docs = {row["id"]: row for row in actual_docs}
        selected = [doc for doc in docs.values() if doc["id"] in artifact.get("evidence_ids", [])]
        response = artifact["conclusion"]
        if selected:
            response += "\n\n## 检索出处\n" + "\n".join(
                f'- 《{doc["title"]}》{doc["chapter"]}：' + ("原文涉及用药，摘录省略。" if contains_dosing(passage_excerpt(doc)) else passage_excerpt(doc)) for doc in selected)
        updates.update(docs=list(docs.values()), diagnosis=artifact["conclusion"], bianzheng_note=artifact["conclusion"],
            retrieval_trace=retrieval_trace, retrieval_warning=retrieval_trace.get("warning", ""),
            knowledge_citations=[{"id": d["id"], "title": d["title"], "chapter": d["chapter"], "excerpt": passage_excerpt(d),
                                 "quote_displayed": not contains_dosing(passage_excerpt(d))} for d in selected], response=response)
    elif stage == "formula":
        updates.update(treatment_plan={"name": "本轮未形成个人方剂候选", "herbs": []}, formula_note=prose, formula_reasoning=prose)
    else:
        updates.update(herb_review=artifact, herb_note=prose)
    return updates
