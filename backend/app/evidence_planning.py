"""Source-scoped retrieval requirements; models plan, Workflow enforces bounds."""
from __future__ import annotations

import asyncio
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .conversation_store import canonical, diagnostic, digest
from .db import connection, now
from .query_plan import knowledge_plan

PLANNER_TIMEOUT_SECONDS = 5.0


class EvidenceRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    requirement_id: str
    query: str
    source_hints: list[str] = Field(default_factory=list)
    required_objects: list[str] = Field(default_factory=list)
    completeness: Literal["bounded", "exhaustive_requested"] = "bounded"


class RetrievalProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    strategy: Literal["lexical", "hybrid"]
    queries: list[str] = Field(min_length=1, max_length=3)
    missing_requirements: list[str] = Field(max_length=10)


def requirement(state, query=None):
    clinical = state.get("identity_mode") == "clinical" or bool(state.get("symptoms"))
    if clinical:
        text = state.get("clinical_message") or state.get("message") or "、".join(state.get("symptoms", []))
        identity = "clinical"
    else:
        tasks = [t for t in state.get("query_plan", []) if t.get("type") == "ASK_KNOWLEDGE"]
        from .query_plan import lexical_terms
        words = set(lexical_terms(query or state["message"]))
        task = max(tasks, key=lambda t: len(words & set(lexical_terms(t.get("resolved_query", "")))), default={})
        text = task.get("resolved_query") or state.get("knowledge_question") or state["message"]
        identity = task.get("task_id", "knowledge")
    objects = []
    if not clinical:
        match = re.search(r"([^，。？?]{1,35}?)(?:与|和|跟)([^，。？?]{1,35}?)(?:的区别|有什么区别|有何区别|区别|比较|有何不同)", text)
        if match:
            objects = [re.sub(r"^(?:请问|请比较|比较一下|比较)\s*", "", part).strip() for part in match.groups()]
    return EvidenceRequirement(requirement_id=digest([state.get("run_id"), identity]), query=text,
        source_hints=re.findall(r"《([^》]{2,30})》", text), required_objects=objects,
        completeness="exhaustive_requested" if re.search(r"所有|全部|列全|完整列", text) else "bounded")


async def enrich_plan(state, plan, need):
    from . import model
    result = {**plan, "evidence_requirement": need.model_dump()}
    if model.MODEL_MODE == "mock" or state.get("identity_mode") == "clinical" or state.get("symptoms"):
        # Clinical recall already uses the verified finding/term catalogue.
        # Its model-written query proposals were not used; do not spend a
        # provider request merely to choose the configured retrieval mode.
        return result
    try:
        # This optional planner shares the tool's deadline with retrieval and
        # reranking. Keep a bounded slice for it, then use the validated baseline.
        from .blocking import remaining_timeout
        async with asyncio.timeout(remaining_timeout(PLANNER_TIMEOUT_SECONDS)):
            proposal = RetrievalProposal.model_validate(await model.acomplete_json(
                "为已确定的证据需求规划检索。仅允许词法或混合路线，最多3个等义查询。只补缺口；保留否定、比较对象与指定来源。"
                "不新增患者症状，不写SQL或工具指令。结果不足不能宣称完整。",
                canonical({"requirement": need.model_dump(), "baseline": plan}), role="query_rewrite", schema=RetrievalProposal, stream_output=False))
        # The model cannot replace the authoritative clinical query or its
        # polarity/source constraints. Extra queries are knowledge paraphrases.
        if state.get("identity_mode") != "clinical" and not state.get("symptoms"):
            variants = [knowledge_plan(q) for q in proposal.queries]
            result["recall_queries"] = [{"kind": "original", "keyword_query": plan["keyword_query"], "semantic_query": plan["semantic_query"]},
                *[{"kind": "planned", "keyword_query": p["keyword_query"], "semantic_query": p["semantic_query"]} for p in variants]][:4]
        from .retrieval import RAG_MODE
        result["retriever_strategy"] = "bm25" if proposal.strategy == "lexical" or RAG_MODE != "hybrid" else "hybrid"
        diagnostic(state.get("run_id"), "retrieval_planner", "evidence_plan", {"requirement": need.model_dump(), "proposal": proposal.model_dump()})
    except (model.InvalidModelOutput, model.ModelServiceError, ValidationError, TimeoutError) as exc:
        diagnostic(state.get("run_id"), "retrieval_planner", "validated_rule_fallback", {"reason": type(exc).__name__})
    return result


def reserve(context, plan):
    """Count distinct retrieval rounds before work, across calls and recovery."""
    need = plan.get("evidence_requirement")
    if not need or not context:
        return True
    key = need["requirement_id"]
    with connection() as db:
        if not context.run_id or not db.execute("SELECT 1 FROM chat_runs WHERE id=?", (context.run_id,)).fetchone():
            rounds = context.evidence_rounds.get(key, 0)
            context.evidence_rounds[key] = rounds + 1
            return rounds < 3
        db.execute("BEGIN IMMEDIATE")
        context.check()
        rounds = db.execute("SELECT COUNT(*) FROM conversation_evidence_rounds WHERE run_id=? AND requirement_id=?", (context.run_id, key)).fetchone()[0]
        if rounds >= 3:
            return False
        db.execute("INSERT INTO conversation_evidence_rounds VALUES(?,?,?,?,?)", (context.run_id, key, rounds+1, canonical(plan), now()))
    return True


def coverage(rows, plan):
    from .classics import passage_excerpt
    from .retrieval_terms import content_check
    need = plan.get("evidence_requirement", {})
    objects = need.get("required_objects", [])
    valid, rejected = [], []
    for row in rows:
        quote = passage_excerpt(row)
        checked = content_check(quote, plan, heading=row.get("chapter", ""))
        if quote and quote in row["body"] and checked["passed"]:
            valid.append(row)
        else:
            rejected.append(row["id"])
    texts = [passage_excerpt(r) for r in valid]
    present = {item: [r["id"] for r, text in zip(valid, texts) if item in text] for item in objects}
    conflicts = [r["id"] for r, text in zip(valid, texts) if re.search(r"禁|不可|不宜|慎|勿|不得", text)]
    return valid, {"requirement_id": need.get("requirement_id"), "covered": bool(valid) and all(present.values()),
        "object_evidence": present, "missing_objects": [key for key, ids in present.items() if not ids],
        "qualification_evidence_ids": conflicts, "post_compression_rejected": rejected,
        "completeness": "partial" if need.get("completeness") == "exhaustive_requested" else "bounded",
        "instruction": "命中片段不证明枚举完整；比较对象分别核验，保留否定与限定，缺口不得用另一对象证据替代。"}
