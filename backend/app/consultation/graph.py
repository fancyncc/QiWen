"""Production graph: one ordered four-agent chain and explicit auxiliary exits."""
from langgraph.graph import StateGraph, START, END

from .contracts import ARCHITECTURE
from . import orchestrator


def build(workflow):
    from ..verification.engine import finish_auxiliary
    from ..verification.permits import verify

    def prepare(state):
        return {**workflow.prepare(state), "workflow_mode": "multi", "architecture_version": ARCHITECTURE,
                "orchestration": {}, "verification": {}, "frozen_presentation": {}}

    def final_check(state):
        verify(state, workflow.invocation.get())
        return {}

    def enter(state):
        return "auxiliary" if state.get("knowledge_ambiguous") or state.get("intent_type") == "consult" else "dispatch"

    def after_stage(state):
        if state.get("orchestration", {}).get("permit"):
            return "complete"
        if state["orchestration"]["cursor"]["stage_status"] == "awaiting_input":
            return "auxiliary"
        return "dispatch"

    graph = StateGraph(workflow.FlowState)
    for name, function in (("prepare", prepare), ("document_parse", workflow.document_parse),
        ("subject_resolve", workflow.subject_resolve), ("episode_resolve", workflow.episodes.resolve),
        ("profile_load", workflow.profile_load), ("pre_safety", workflow.pre_safety), ("inquiry", workflow.inquire),
        ("main_route", workflow.evidence_ready), ("context_budget", workflow.context_budget),
        ("episode_write", workflow.episode_write), ("finish", final_check)):
        graph.add_node(name, workflow.instrument(name, function))
    graph.add_node("orchestrator_start", orchestrator.start)
    graph.add_node("orchestrator", workflow.instrument("orchestrator", orchestrator.prepare_current))
    graph.add_node("execute_stage", orchestrator.execute_current)
    graph.add_node("auxiliary", finish_auxiliary)
    graph.add_edge(START, "prepare")
    for before, after in zip(("prepare", "document_parse", "subject_resolve", "episode_resolve", "profile_load"),
                             ("document_parse", "subject_resolve", "episode_resolve", "profile_load", "pre_safety")):
        graph.add_edge(before, after)
    graph.add_conditional_edges("pre_safety", workflow.pre_safety_route, {"blocked": "auxiliary", "allowed": "inquiry"})
    graph.add_edge("inquiry", "main_route")
    graph.add_conditional_edges("main_route", workflow.main_route,
                                {"diagnose": "orchestrator_start", "knowledge": "orchestrator_start", "end": "auxiliary"})
    graph.add_conditional_edges("orchestrator_start", enter, {"auxiliary": "auxiliary", "dispatch": "orchestrator"})
    graph.add_edge("orchestrator", "execute_stage")
    graph.add_conditional_edges("execute_stage", after_stage, {"dispatch": "orchestrator", "auxiliary": "auxiliary", "complete": "context_budget"})
    graph.add_edge("auxiliary", "context_budget")
    graph.add_edge("context_budget", "episode_write")
    graph.add_edge("episode_write", "finish")
    graph.add_edge("finish", END)
    return graph
