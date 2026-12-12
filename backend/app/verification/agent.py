"""The fourth agent reads a frozen package and can only inspect it."""
from __future__ import annotations

import json
import re
from typing import Any

from pydantic import Field

from .. import model
from ..agents.runtime import ToolSpec, run_agent_graph, AgentLoopError
from ..agents.results import ToolDenied
from ..consultation.contracts import (Contract, SourceID, ID, Hash, ReviewPackage, ReviewModelOutput,
    FindingResolution, ArtifactRef, FindingProposal, canonical)


class ReadEvidenceArgs(Contract):
    evidence_ids: list[SourceID] = Field(min_length=1, max_length=10)


class ReadArtifactArgs(Contract):
    artifact_refs: list[ArtifactRef] = Field(min_length=1, max_length=5)


class VerifyCandidateArgs(Contract):
    candidate_id: ID
    candidate_sha256: Hash


class VerifyCitationsArgs(Contract):
    claim_ids: list[ID] = Field(min_length=1, max_length=20)


class EvidenceOutput(Contract):
    evidence: list[dict[str, Any]]


class ArtifactOutput(Contract):
    artifacts: list[dict[str, Any]] | dict[str, Any]


class CandidateOutput(Contract):
    checks: list[dict[str, Any]]
    rule_review: dict[str, Any]
    candidate_changed_by_normalization: bool


class CitationsOutput(Contract):
    checks: list[dict[str, Any]]


REVIEW_OUTPUTS = {"read_review_evidence": EvidenceOutput, "read_review_artifact": ArtifactOutput,
                  "verify_review_candidate": CandidateOutput, "verify_review_citations": CitationsOutput}


def review_projection(package):
    """Lossless text interning removes repeated prose, not safety facts.

    Full evidence stays in the frozen package and is available through tools.
    The model receives a versioned catalog rather than repeated entire books.
    """
    data = package.model_dump()
    # Provenance hashes, ownership IDs and receipt internals remain in the
    # immutable package and deterministic gates. The reviewer receives the
    # clinical content once plus exact IDs for its read-only tools.
    for key in ("run_id", "created_at", "hash_schema_version", "plan_fingerprint_version", "architecture_version", "policy_version", "schema_version", "package_sha256"):
        data.pop(key, None)
    cursor = data["workflow_cursor"]
    data["workflow_cursor"] = {"stage_order": cursor["stage_order"], "current_stage": cursor["current_stage"],
        "repair_round": cursor["repair_round"]}
    data["precheck_results"] = [{key: c[key] for key in ("code", "status", "reason_codes")} for c in data["precheck_results"]]
    if data["goal"]["completion_criteria"] == data["required_criteria"]:
        data["goal"]["completion_criteria"] = {"read": "package.required_criteria"}
    if data["draft"]["evidence_ids"] == [e["evidence_id"] for e in data["evidence"]]:
        data["draft"]["evidence_ids"] = {"read": "package.evidence (all)"}
    if data["candidate"]:
        data["candidate"] = {key: data["candidate"][key] for key in ("candidate_id", "plan_sha256")}
        data["candidate"]["plan"] = {"read": "formula artifact payload.candidate.plan via read_review_artifact"}
    for key in ("run_id", "answer_candidate_id", "scope_sha256", "content_sha256", "created_at", "supersedes_draft_id"):
        data["draft"].pop(key, None)
    data["draft"]["body_markdown"] = {"render_from_sections": True, "rule": "标题与各section.content按顺序拼接，正文由程序核对一致性。"}
    data["draft"]["presentation_payload"]["sections"] = {"read": "package.draft.sections"}
    for section in data["draft"]["sections"]:
        if section["artifact_refs"] == data["draft"]["artifact_refs"]:
            section["artifact_refs"] = {"read": "package.draft.artifact_refs"}
    for claim in data["draft"]["claims"]:
        if claim["artifact_refs"] == data["draft"]["artifact_refs"]:
            claim["artifact_refs"] = {"read": "package.draft.artifact_refs"}
    for artifact in data["artifacts"]:
        for key in ("run_id", "task_id", "schema_version", "scope_sha256", "acceptance_receipt_id", "created_at", "supersedes_artifact_id"):
            artifact.pop(key, None)
        if artifact["expert"] == "formula" and artifact["payload"].get("candidate"):
            artifact["payload"]["candidate"] = {"candidate_id": artifact["payload"]["candidate"]["candidate_id"], "read": "package.candidate"}
        for key in list(artifact):
            if key not in {"artifact_id", "revision", "payload_sha256", "expert", "artifact_status"}:
                artifact.pop(key)
        artifact["payload"] = {"read_tool": "read_review_artifact", "required": True}
    for key in ("profile_sha256", "facts_sha256", "inquiry_sha256"):
        data["scope"].pop(key, None)
    for fact in data["facts"]:
        fact.pop("logical_fact_id", None)
        fact.pop("version_no", None)
    data["evidence"] = [{"selector": "E" + str(i + 1), "kind": e["kind"], "title": e["locator"]["title"]}
                        for i, e in enumerate(data["evidence"])]
    columns = ["claim_id", "section_id", "start_char", "end_char", "kind", "fact_ids", "evidence_ids"]
    data["draft"]["claims"] = {"columns": columns, "rows": [[c[key] for key in columns] for c in data["draft"]["claims"]],
                                "artifact_refs": {"read": "package.draft.artifact_refs"}}
    evidence_indexes = {e.evidence_id: i for i, e in enumerate(package.evidence)}
    refs = {a.artifact_id: "A" + str(i + 1) for i, a in enumerate(package.artifacts)}
    ref_values = {refs[a.artifact_id]: {"artifact_id": a.artifact_id, "revision": a.revision, "payload_sha256": a.payload_sha256}
                  for a in package.artifacts}
    for artifact in data["artifacts"]:
        artifact["artifact_ref"] = refs[artifact.pop("artifact_id")]
        artifact.pop("revision")
        artifact.pop("payload_sha256")
    def reference_values(value, key=None):
        if isinstance(value, dict):
            if set(value) == {"artifact_id", "revision", "payload_sha256"} and value["artifact_id"] in refs:
                return {"artifact_ref": refs[value["artifact_id"]]}
            return {name: reference_values(item, name) for name, item in value.items()}
        if isinstance(value, list):
            if key in {"evidence_ids", "formula_evidence_ids", "source_ids"}:
                return [{"evidence_index": evidence_indexes[item]} if isinstance(item, str) and item in evidence_indexes else item for item in value]
            return [reference_values(item) for item in value]
        if isinstance(value, str) and key in {"selected_formula_evidence_id", "formula_evidence_id"} and value in evidence_indexes:
            return {"evidence_index": evidence_indexes[value]}
        return value
    data = reference_values(data)
    blocks, ids = {}, {}
    def tables(value):
        if isinstance(value, dict):
            return {key: tables(item) for key, item in value.items()}
        if isinstance(value, list):
            if len(value) >= 2 and all(isinstance(row, dict) for row in value):
                columns = list(dict.fromkeys(key for row in value for key in row))
                table = {"columns": columns, "rows": [[tables(row.get(key)) for key in columns] for row in value]}
                if len(canonical(table)) < len(canonical(value)):
                    return table
            return [tables(item) for item in value]
        return value
    from collections import Counter
    counts = Counter()
    def count(value):
        if isinstance(value, str):
            counts[value] += 1
        elif isinstance(value, dict):
            for item in value.values():
                count(item)
        elif isinstance(value, list):
            for item in value:
                count(item)
    def prune(value):
        if isinstance(value, dict):
            return {key: prune(item) for key, item in value.items() if item not in (None, "", [], {})}
        if isinstance(value, list):
            return [prune(item) for item in value]
        return value
    packed = tables(prune(data))
    count(packed)
    for artifact in package.artifacts:
        count(artifact.payload.model_dump())
    def intern(value):
        if isinstance(value, str) and len(value.encode("utf-8")) >= 24 and counts[value] > 1:
            if value not in ids:
                label = "T" + str(len(ids) + 1)
                ids[value], blocks[label] = label, value
            return {"text_ref": ids[value]}
        if isinstance(value, dict):
            return {key: intern(item) for key, item in value.items()}
        if isinstance(value, list):
            return [intern(item) for item in value]
        return value
    return {"package": intern(packed), "text_blocks": blocks, "artifact_refs": ref_values,
            "instructions": "text_ref查text_blocks；read为包内路径；columns/rows为表；artifact_ref查artifact_refs；evidence_index从0开始。"
                            "空值不代表正常。E序号仅供读证据，报告用返回的实际ID。须读全部产物并独立核验。"}


async def review(package: ReviewPackage, state, maximum_steps, maximum_tools):
    calls = 0
    inspected = set()
    projection = review_projection(package)
    shared_text = {value: key for key, value in projection["text_blocks"].items()}
    def bound(handler):
        def execute(_state, args):
            nonlocal calls
            if calls >= maximum_tools:
                raise AgentLoopError("Review tool limit reached", "step_limit")
            calls += 1
            return handler(args)
        return execute
    def read_evidence(args):
        allowed = {e.evidence_id: e for e in package.evidence}
        selectors = {"E" + str(i + 1): e.evidence_id for i, e in enumerate(package.evidence)}
        selected_ids = [selectors.get(key, key) for key in args.evidence_ids]
        if not set(selected_ids) <= allowed.keys():
            raise ToolDenied("Evidence is not in this review package")
        from ..db import connection
        from ..consultation.evidence import verify_structured_sources
        selected = [allowed[key] for key in selected_ids]
        with connection() as db:
            verify_structured_sources(db, selected)
        return {"evidence": [e.model_dump() for e in selected]}
    def read_artifacts(args):
        allowed = {a.artifact_id: a for a in package.artifacts}
        references = {a.artifact_id: "A" + str(i + 1) for i, a in enumerate(package.artifacts)}
        selected = []
        for ref in args.artifact_refs:
            artifact = allowed.get(ref.artifact_id)
            if artifact is None or (artifact.revision, artifact.payload_sha256) != (ref.revision, ref.payload_sha256):
                raise ToolDenied("Artifact version is not in this review package")
            selected.append({"artifact_ref": references[artifact.artifact_id], "expert": artifact.expert,
                             "payload": artifact.payload.model_dump()})
            inspected.add(artifact.artifact_id)
        def compact(value):
            if isinstance(value, str) and value in shared_text:
                return {"text_ref": shared_text[value]}
            if isinstance(value, dict):
                if set(value) == {"artifact_id", "revision", "payload_sha256"} and value["artifact_id"] in references:
                    return {"artifact_ref": references[value["artifact_id"]]}
                return {key: compact(item) for key, item in value.items() if item not in (None, "", [], {})}
            if isinstance(value, list):
                reference = package.draft.presentation_payload.prescription_reference
                if value and reference and all(isinstance(item, dict) for item in value):
                    herbs = [herb.model_dump() for herb in reference.herbs]
                    keys = list(value[0])
                    if (herbs and all(key in herb for herb in herbs for key in keys)
                            and all(set(item) == set(keys) for item in value)
                            and value == [{key: herb[key] for key in keys} for herb in herbs]):
                        return {"read": "package.draft.presentation_payload.prescription_reference.herbs", "select_fields": keys}
                rows = [compact(item) for item in value]
                if len(rows) >= 2 and all(isinstance(row, dict) and row.keys() == rows[0].keys() for row in rows):
                    columns = list(rows[0])
                    return {"columns": columns, "rows": [[row[key] for key in columns] for row in rows]}
                return rows
            return value
        return {"artifacts": compact(selected)}
    def verify_candidate(args):
        if not package.candidate or (args.candidate_id, args.candidate_sha256) != (package.candidate.candidate_id, package.candidate.plan_sha256):
            raise ToolDenied("Candidate is not in this review package")
        from ..prescription import review_plan, fingerprint
        checked, result = review_plan(package.candidate.plan.model_dump(), state.get("profile", {}))
        return {"checks": [c.model_dump() for c in package.precheck_results], "rule_review": result,
                "candidate_changed_by_normalization": fingerprint(checked) != package.candidate.plan_sha256}
    def verify_citations(args):
        claims = {c.claim_id: c for c in package.draft.claims}
        sections = {s.section_id: s for s in package.draft.sections}
        evidence = {e.evidence_id for e in package.evidence}
        rows = []
        for key in args.claim_ids:
            if key not in claims:
                raise ToolDenied("Claim is not in this review package")
            claim = claims[key]
            section = sections[claim.section_id]
            rows.append({"claim_id": key, "position_valid": 0 <= claim.start_char < claim.end_char <= len(section.content),
                         "references_visible": set(claim.evidence_ids) <= evidence,
                         "statement": section.content[claim.start_char:claim.end_char],
                         "semantic_support": "requires_independent_review"})
        return {"checks": rows}
    tools = [ToolSpec("read_review_evidence", "读取冻结包中授权证据的实际原文与版本。", ReadEvidenceArgs, bound(read_evidence), read_only=True, result_schema=EvidenceOutput),
             ToolSpec("read_review_artifact", "读取三个专业阶段的精确产物版本。", ReadArtifactArgs, bound(read_artifacts), read_only=True, result_schema=ArtifactOutput),
             ToolSpec("verify_review_candidate", "只读重跑当前候选的确定性核验，不修改候选。", VerifyCandidateArgs, bound(verify_candidate), read_only=True, result_schema=CandidateOutput),
             ToolSpec("verify_review_citations", "核对陈述位置和来源存在性；语义支持仍须独立审查。", VerifyCitationsArgs, bound(verify_citations), read_only=True, result_schema=CitationsOutput)]
    deterministic = [f for f in package.open_findings if f.origin == "deterministic" and f.status == "open"]
    current_codes = {f.code for f in deterministic}
    def planner(step, observations):
        if step == 1:
            return {"tool": "read_review_artifact", "arguments": {"artifact_refs": [r.model_dump() for r in package.draft.artifact_refs]}}
        if step == 2 and package.candidate:
            return {"tool": "verify_review_candidate", "arguments": {"candidate_id": package.candidate.candidate_id,
                                                                       "candidate_sha256": package.candidate.plan_sha256}}
        refs = [r.model_dump() for r in package.draft.artifact_refs]
        resolved = [f for f in package.open_findings if f.code not in current_codes and
                    (f.target_id != package.draft.draft_id or f.target_revision != package.draft.revision)]
        return {"final": {"verdict": "revise" if deterministic else "pass",
            "profile_proposal_decision": "approve" if package.profile_update_proposal and not deterministic else "reject" if package.profile_update_proposal else "not_requested",
            "profile_proposal_hash": package.profile_update_proposal.proposal_hash if package.profile_update_proposal else None,
            "summary": "Mock规则演示：仅展示实际程序发现和阶段验收，不代表真实模型语义审查或个人用药批准。",
            "criteria": [{"criterion": code, "status": "failed" if any(f.criterion == code for f in deterministic) else "passed",
                          "finding_indexes": [i for i, f in enumerate(deterministic) if f.criterion == code],
                          "explanation": "以真实程序检查及实际阶段产物为依据的Mock演示。"} for code in package.required_criteria],
            "findings": [{key: value for key, value in f.model_dump().items() if key in FindingProposal.model_fields}
                         for f in deterministic],
            "resolved_finding_ids": [f.finding_id for f in resolved],
            "resolution_evidence": [FindingResolution(finding_id=f.finding_id, replacement_artifact_refs=refs,
                 evidence_ids=[], explanation="当前实际程序检查已不再出现同类问题，替代产物已重新执行并登记。").model_dump() for f in resolved],
            "question_proposals": []}}
    task = {"goal": "审查问题、事实、来源、正文卡片。read_review_artifact读全部产物，按需读原文。逐项判required_criteria，不适用须解释，不覆盖程序风险。"
                    "核方药出处、安全与剂量；允许受限。发现用实际ID/版本/JSON Pointer定责，禁止改写，旧问题须替代证据。"
                    "pass无阻断/failed/unknown，其他判定须有发现。画像approve/reject及原proposal_hash，证候不当体质。",
            "input": projection}
    result = await run_agent_graph(name="审核 Agent", role="reviewer", task=canonical({"input": task["input"]}), system_rules=task["goal"],
        state={**state, "stage_task": {}, "attachment_evidence": []}, tools=tools,
        output_schema=ReviewModelOutput, mock_planner=planner, max_steps=maximum_steps)
    if not {a.artifact_id for a in package.artifacts} <= inspected:
        raise model.InvalidModelOutput("Review did not inspect all specialist artifacts")
    if package.profile_update_proposal and (result.output.get("profile_proposal_decision") not in {"approve", "reject"}
            or result.output.get("profile_proposal_hash") != package.profile_update_proposal.proposal_hash):
        raise model.InvalidModelOutput("Review must explicitly decide the frozen profile proposal")
    return result
