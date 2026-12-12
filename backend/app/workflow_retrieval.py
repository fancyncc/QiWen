"""Retrieval node policy; the graph retains routing and dependency injection."""


def disclosure(state):
    """Explain actual classic-evidence use without turning status into diagnosis."""
    if state.get("docs"):
        return ""
    if state.get("search_attempts", 0):
        return "当前没有可引用的古籍片段。"
    if any(term in state.get("message", "") for term in ("不用查古籍", "不需要查文献", "无需检索")):
        return "本轮按要求未检索古籍。"
    return ""


async def search(state, retrieve, build_plan):
    plan = state.get("search_plan") or build_plan(state)
    from .evidence_planning import requirement, enrich_plan
    if "evidence_requirement" not in plan:
        plan = await enrich_plan(state, plan, requirement(state))
    docs, trace = await retrieve(plan)
    return {"docs": docs, "retrieval_warning": trace["warning"], "search_query": plan["keyword_query"],
            "search_plan": plan, "retrieval_trace": trace,
            "retrieval_history": [*state.get("retrieval_history", []), trace],
            "search_attempts": state.get("search_attempts", 0) + 1}


def evaluate(state, next_plan, max_attempts):
    docs = state.get("docs", [])
    score = 1.0 if docs else 0.0
    warning = state.get("retrieval_warning", "")
    if (score < .5 and state.get("retrieval_trace", {}).get("outcome", "no_match") == "no_match"
            and (state.get("search_attempts", 0) >= max_attempts or next_plan(state) is None
                 or not state.get("retrieval_trace", {}).get("retryable", True))):
        warning = (warning + " " if warning else "") + "检索结果相关性不足，未引用古籍片段。"
        docs = []
    return {"retrieval_score": score, "docs": docs, "retrieval_warning": warning}


def next_plan(state, build_plan, max_attempts):
    previous = state.get("search_plan", {})
    for attempt in range(state.get("search_attempts", 0), max_attempts):
        plan = build_plan(state, attempt=attempt)
        if (plan["keyword_query"], plan["semantic_query"]) != (previous.get("keyword_query"), previous.get("semantic_query")):
            return plan
    return None


def route(state, next_plan, max_attempts):
    trace = state.get("retrieval_trace", {})
    if (state.get("retrieval_score", 0.) < .5 and state.get("search_attempts", 0) < max_attempts
            and trace.get("outcome", "no_match") == "no_match" and trace.get("retryable", True)
            and next_plan(state) is not None):
        return "rewrite"
    return "ready"
