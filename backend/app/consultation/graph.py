"""Workflow owns every normal, pause, repair and release edge."""
import asyncio

from langgraph.graph import StateGraph, START, END

from .. import model
from ..context import ContextBudgetError
from ..run_budget import RunBudgetExceeded
from ..stage_acceptance import StageRejected
from .contracts import ARCHITECTURE, ORDER
from . import state as execution
from .state import bundle, publish_context
from .tasks import prepare_stage, advance, repair_destination
from .artifacts import execute_expert

STAGE_LABELS = {"bianzheng": "辨证", "formula": "方剂", "herb": "本草"}


def build(workflow):
    from ..query_understanding import understand
    from ..agents import multi
    from ..verification.engine import finish_auxiliary, execute_review
    from ..verification.permits import verify

    def prepare(state):
        return {**workflow.prepare(state), "workflow_mode": "multi", "architecture_version": ARCHITECTURE,
                "workflow_state": {}, "verification": {}, "frozen_presentation": {}}

    def final_check(state):
        verify(state, workflow.invocation.get())
        return {}

    def enter(state):
        return "auxiliary" if state.get("knowledge_ambiguous") or state.get("intent_type") == "consult" else ORDER[0]

    def professional_node(stage, clinical_handler):
        async def specialist(current):
            if current.get("identity_mode") == "knowledge":
                from .knowledge_agents import run
                return await run(stage, current)
            return await clinical_handler(current)

        async def execute(state):
            prepared = prepare_stage(state, stage)
            current = {**state, **prepared}
            try:
                result = await execute_expert(current, stage, specialist)
            except (asyncio.CancelledError, StageRejected, RunBudgetExceeded, ContextBudgetError):
                raise
            except Exception as exc:
                # A specialist outage still owes the user the perspectives that
                # did run, with explicit safety limits, instead of no answer.
                from ..verification.engine import degradable, limited_release
                if not degradable(exc):
                    raise
                from ..conversation_store import diagnostic
                diagnostic(state.get("run_id"), stage, "stage_failure",
                           {"error_type": type(exc).__name__, "failure": model.failure_details(exc)})
                try:
                    failed = bundle(current)
                except Exception:
                    raise exc
                failed["cursor"]["stage_status"] = "failed"
                publish_context(failed)
                limited = limited_release(current, failed, reason_code="stage_failed",
                                          details=[f"{STAGE_LABELS.get(stage, stage)}阶段未能完成，本轮仅整理已取得的资料。"])
                if limited is None:
                    raise
                return {**prepared, **limited}
            data = result["workflow_state"]
            if data["cursor"]["stage_status"] == "completed":
                advance(current, data)
                execution.publish_context(data)
            return {**prepared, **result}
        return execute

    async def review_node(state):
        prepared = prepare_stage(state, "reviewer")
        result = await execute_review({**state, **prepared})
        return {**prepared, **result}

    def after_professional(stage):
        successor = ORDER[ORDER.index(stage) + 1]
        def route(state):
            if state.get("agent_stop") == "limited":
                return "limited"
            cursor = state["workflow_state"]["cursor"]
            if cursor["stage_status"] == "awaiting_input" and cursor["current_stage"] == stage:
                return "auxiliary"
            if cursor["current_stage"] != successor or cursor["stage_status"] != "pending":
                raise ValueError("Workflow successor does not match the completed stage")
            return successor
        return route

    def after_review(state):
        if state["workflow_state"].get("permit"):
            return "context_budget"
        return repair_destination(state)

    graph = StateGraph(workflow.FlowState)
    for name, function in (("prepare", prepare), ("document_parse", workflow.document_parse),
        ("subject_resolve", workflow.subject_resolve), ("episode_resolve", workflow.episodes.resolve),
        ("profile_load", workflow.profile_load), ("pre_safety", workflow.pre_safety), ("inquiry", workflow.inquire),
        ("main_route", workflow.evidence_ready), ("context_budget", workflow.context_budget),
        ("episode_write", workflow.episode_write), ("finish", final_check)):
        graph.add_node(name, workflow.instrument(name, function))
    graph.add_node("workflow_start", workflow.instrument("workflow_start", execution.start))
    graph.add_node("query_understanding", workflow.instrument("query_understanding", understand))
    for stage, handler in zip(ORDER[:3], (multi.bianzheng_agent, multi.formula_agent, multi.herb_agent)):
        graph.add_node(stage, professional_node(stage, handler))
    graph.add_node("reviewer", review_node)
    graph.add_node("auxiliary", finish_auxiliary)
    graph.add_edge(START, "prepare")
    for before, after in zip(("prepare", "document_parse", "query_understanding", "subject_resolve", "episode_resolve", "profile_load"),
                             ("document_parse", "query_understanding", "subject_resolve", "episode_resolve", "profile_load", "pre_safety")):
        graph.add_edge(before, after)
    graph.add_conditional_edges("pre_safety", workflow.pre_safety_route, {"blocked": "auxiliary", "allowed": "inquiry"})
    graph.add_edge("inquiry", "main_route")
    graph.add_conditional_edges("main_route", workflow.main_route,
                                {"diagnose": "workflow_start", "knowledge": "workflow_start", "end": "auxiliary"})
    graph.add_conditional_edges("workflow_start", enter, {"auxiliary": "auxiliary", ORDER[0]: ORDER[0]})
    for stage, successor in zip(ORDER[:3], ORDER[1:]):
        graph.add_conditional_edges(stage, after_professional(stage),
                                    {successor: successor, "auxiliary": "auxiliary", "limited": "context_budget"})
    graph.add_conditional_edges("reviewer", after_review, {name: name for name in [*ORDER, "context_budget"]})
    graph.add_edge("auxiliary", "context_budget")
    graph.add_edge("context_budget", "episode_write")
    graph.add_edge("episode_write", "finish")
    graph.add_edge("finish", END)
    return graph
