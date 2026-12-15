"""Freeze exactly the content that is later checked and committed."""
from __future__ import annotations

import re
from uuid import uuid4
from pydantic import ValidationError

from .. import model
from ..db import now
from ..consultation.contracts import *
from ..consultation.artifacts import active_artifacts, artifact_ref


def artifact_manifest(data):
    return digest(sorted([{"ref": artifact_ref(a).model_dump(), "inputs": [r.model_dump() for r in a.input_artifact_refs],
                           "receipt": a.acceptance_receipt_id} for a in active_artifacts(data)], key=lambda a: a["ref"]["artifact_id"]))


def evidence_manifest(data):
    return digest(sorted([{key: e[key] for key in ("evidence_id", "kind", "source_id", "source_version", "source_sha256",
                           "excerpt_sha256", "provenance_refs", "visibility")} for e in data["evidence"]], key=lambda e: e["evidence_id"]))


def sections_for(body, refs, kind):
    sections = []
    matches = list(re.finditer(r"^## ([^\n]+)\n", body, re.M))
    intervals = [("", 0, matches[0].start())] if matches and matches[0].start() else []
    intervals += [(m.group(1), m.end(), matches[i + 1].start() if i + 1 < len(matches) else len(body)) for i, m in enumerate(matches)]
    if not intervals:
        intervals = [("", 0, len(body))]
    for title, start, end in intervals:
        content = body[start:end].strip()
        if not content:
            continue
        section_kind = ("assessment" if "辨证" in title else "formula" if "处方" in title or "方剂" in title else "herb" if "本草" in title
                        else "non_drug" if "非药物" in title else "guidance" if "就医" in title else "limitations" if "尚待确认" in title
                        else "citations" if "出处" in title else "notice" if "安全" in title else "question" if kind == "clarification"
                        else "requirements" if kind == "requirements" else "knowledge" if kind == "knowledge" else "notice")
        sections.append(AnswerSection(section_id="section_" + str(len(sections) + 1), kind=section_kind,
            title=title, content=content, artifact_refs=refs))
    return sections


def render_sections(sections):
    return "\n\n".join(("## " + s.title + "\n\n" if s.title else "") + s.content for s in sections)


def _validated_presentation(**fields):
    try:
        return FrozenPresentation(**fields)
    except ValidationError as exc:
        info = model.validation_summary(exc, FrozenPresentation)
        from ..failure_trace import contract
        info.update(contract(FrozenPresentation)[0])
        raise model.InvalidModelOutput("Invalid frozen presentation", info) from exc


def comparison_rows(data):
    """Render only exact, source-verified lookups for the named comparison."""
    from ..consultation.evidence import structured_source
    from ..workflow import herb_reference_text
    from ..safety import contains_dosing
    payloads = {a.expert: a.payload for a in active_artifacts(data)}
    formula, herb = payloads.get("formula"), payloads.get("herb")
    if not formula or formula.candidate or len(formula.compared_formulas) != 1 or not herb:
        return
    registry = {e["evidence_id"]: e for e in data["evidence"]}
    for check in herb.herb_checks:
        if check.identity_status != "passed" or len(check.evidence_ids) != 1:
            continue
        evidence = registry.get(check.evidence_ids[0])
        if not evidence or evidence["kind"] != "herb" or evidence["source_id"] != check.name or evidence["verification_status"] != "source_verified":
            continue
        row = structured_source("herb", check.name)
        if not row or digest(row) != evidence["source_sha256"] or row["herb_id"] != check.herb_id:
            raise model.InvalidModelOutput("Herb comparison source changed")
        row["contraindications"] = row["contraindications"] or "条目未载，风险未知"
        line = "- " + herb_reference_text(row)
        if not contains_dosing(line):
            yield line, check.evidence_ids


def _claim_sources(data, partial_source=None, partial_assessment=None):
    """Index only complete, verbatim source blocks. Never infer support from keywords."""
    facts = {row["fact_id"] for row in data["facts"]}
    evidence = {row["evidence_id"] for row in data["evidence"]}
    sources = {}
    for artifact in active_artifacts(data):
        payload = artifact.payload.model_dump()
        def add(kind, text, row, citations=None):
            if not text:
                return
            ids = list(dict.fromkeys(row.get("supporting_fact_ids", []) + row.get("opposing_fact_ids", [])))
            refs = list(dict.fromkeys(row.get("evidence_ids", []) if citations is None else citations))
            if not set(ids) <= facts or not set(refs) <= evidence:
                raise model.InvalidModelOutput("Claim source outside frozen package")
            key = kind, text.strip()
            value = (ids, refs, [artifact_ref(artifact)])
            if sources.setdefault(key, value) != value:
                sources[key] = None
        if artifact.expert == "bianzheng":
            if partial_assessment:
                text, selected = partial_assessment
                basis = {row["basis_id"]: row for row in payload.get("clinical_basis", [])}
                if not set(selected) <= basis.keys():
                    raise model.InvalidModelOutput("Partial summary references unknown frozen basis")
                # The summary also consumes the frozen assessment/conclusion,
                # whose explicit references must survive selecting fewer bullets.
                # No identities are inferred from prose or supplied by the model.
                refs = {key: list(dict.fromkeys([*payload.get(key, []),
                        *(identifier for selected_id in selected for identifier in basis[selected_id].get(key, []))]))
                        for key in ("supporting_fact_ids", "opposing_fact_ids", "evidence_ids")}
                add("assessment", text, refs)
            for row in payload.get("clinical_basis", []):
                add("assessment", "- " + row["statement"], row)
            for row in payload.get("differentials", []):
                add("assessment", "- " + row["name"] + "：" + row["explanation"], row)
            for row in payload.get("knowledge_answers", []):
                add("assessment", row["answer"], row)
            add("assessment", payload.get("conclusion"), payload)
        if artifact.expert == "formula":
            if partial_source:
                text, identifier = partial_source
                add("formula", text, {}, [identifier])
            candidate = payload["candidate"]
            if candidate:
                add("formula", "**参考方：" + candidate["plan"]["name"] + "**", {}, candidate["formula_evidence_ids"])
            for row in payload["compared_formulas"]:
                if row["fit_explanation"] == payload["comparison"]:
                    add("formula", payload["comparison"], row, [row["formula_evidence_id"]])
        if artifact.expert == "herb":
            add("herb", payload.get("clinical_review"), {})
            for line, ids in comparison_rows(data):
                add("herb", line, {}, ids)
            if partial_source:
                from .partial import knowledge_rows
                for line, ids in knowledge_rows(data, partial_source):
                    add("herb", line, {}, ids)
    return sources


def freeze(state, data, *, template_id=None):
    from ..workflow_presentation import build_presentation
    refs = [artifact_ref(a) for a in active_artifacts(data)]
    candidate = None if state.get("partial_answer") else data.get("candidate")
    if template_id:
        kind = ("requirements" if state.get("intent_type") == "requirements"
                else "clinical_analysis" if template_id == "limited_v1"
                else "clarification" if state.get("intent_type") in {"consult", "safety_advisory"} else "risk_notice")
    else:
        kind = "knowledge" if state.get("identity_mode") == "knowledge" else "formula_reference"
    presentation = build_presentation(state, {"mode": "multi", "events": []})
    if state.get("partial_answer") and presentation.get("prescription_reference"):
        raise model.InvalidModelOutput("Partial answer cannot include a prescription")
    if not template_id and kind == "formula_reference" and not presentation.get("prescription_reference"):
        kind = "clinical_analysis"
    body_source = state.get("response", "")
    if not template_id and state.get("identity_mode") == "clinical":
        from ..workflow_retrieval import disclosure
        notice = disclosure(state)
        if notice and notice not in body_source:
            body_source += "\n\n## 古籍检索说明\n\n" + notice
    if presentation.get("prescription_reference") and not template_id:
        from ..prescription_reference import render_reference
        body_source = body_source.replace(render_reference(presentation["prescription_reference"]), "")
    sections = sections_for(body_source, refs, kind)
    if not sections:
        raise model.InvalidModelOutput("Empty final answer")
    body = render_sections(sections)
    notes = [] if template_id else [{**note, "summary": note.get("summary") or note.get("content", "")} for note in state.get("consultation_notes", [])]
    warnings = presentation.get("safety_warnings", [])
    if template_id == "limited_v1" and not warnings:
        from ..workflow import public_safety_warnings
        warnings = public_safety_warnings(state)
    view = _validated_presentation(sections=sections, diagnosis_details=presentation.get("diagnosis_details"),
        prescription_reference=presentation.get("prescription_reference") if not template_id else None,
        safety_warnings=([] if template_id and template_id != "limited_v1" else warnings),
        compatibility=CompatibilityView.model_validate(presentation.get("compatibility") or {"status": "not_checked"}) if not template_id else CompatibilityView(status="not_checked"),
        notes=[ClinicalNote.model_validate(note) for note in notes])
    claims = []
    summary = (state["partial_answer_text"], state.get("partial_basis_ids", [])) if state.get("partial_answer_text") else None
    sources = {} if template_id else _claim_sources(data, state.get("partial_source"), summary)
    for section in sections:
        # Every sentence is visible to terminal review, including sentences the
        # generating model never volunteered as claims.
        for match in re.finditer(r"[^。！？\n]+[。！？]?", section.content):
            if not match.group().strip():
                continue
            begin = section.content.rfind("\n", 0, match.start()) + 1
            end = section.content.find("\n", match.end())
            line = section.content[begin:end if end >= 0 else None].strip()
            fact_ids, evidence_ids, origins = sources.get((section.kind, line)) or ([], [], refs)
            claims.append(ClaimRecord(claim_id="claim_" + str(len(claims) + 1), section_id=section.section_id, start_char=match.start(), end_char=match.end(),
                kind=("source_statement" if state.get("partial_source") else "formula_composition") if section.kind == "formula" else "safety_statement" if section.kind == "notice"
                else "source_statement" if section.kind == "citations" else "clinical_inference",
                fact_ids=fact_ids, evidence_ids=evidence_ids, artifact_refs=origins))
    context = model.invocation.get()
    answer_id = getattr(context, "answer_candidate_id", None)
    if not answer_id:
        raise ValueError("Answer generation record is not registered")
    prior = data.get("draft")
    draft = AnswerDraft(draft_id=str(uuid4()), answer_candidate_id=answer_id, revision=prior["revision"] + 1 if prior else 1,
        supersedes_draft_id=prior["draft_id"] if prior else None, run_id=state["run_id"], scope_sha256=data["scope"]["scope_sha256"],
        result_kind=kind, content_origin="deterministic_template" if template_id else "model", template_id=template_id,
        template_version="1" if template_id else None, sections=sections, claims=claims, artifact_refs=refs,
        candidate_id=candidate["candidate_id"] if candidate and not template_id else None,
        candidate_sha256=candidate["plan_sha256"] if candidate and not template_id else None,
        question_ids=[q["question_id"] for q in data.get("pending_questions", []) if q["status"] == "pending"],
        evidence_ids=[e["evidence_id"] for e in data["evidence"]], presentation_payload=view, body_markdown=body,
        content_sha256="0" * 64, created_at=now())
    draft.content_sha256 = draft_hash(draft)
    return draft


def required_criteria(state, draft):
    if draft.content_origin == "deterministic_template":
        return ["scope_integrity", "answer_fidelity", "goal_completion"]
    return list(CRITERIA)


def build_package(state, data, draft, checks):
    package = ReviewPackage(package_id=str(uuid4()), run_id=state["run_id"], original_query=state["message"],
        profile_update_proposal=state.get("profile_update_proposal"),
        goal=ConsultationGoal.model_validate(data["goal"]), workflow_cursor=WorkflowCursor.model_validate(data["cursor"]),
        scope=ScopeSnapshot.model_validate(data["scope"]), facts=[FactRecord.model_validate(f) for f in data["facts"]],
        pending_questions=[PendingQuestion.model_validate(q) for q in data.get("pending_questions", [])],
        artifacts=active_artifacts(data), evidence=[EvidenceRecord.model_validate(e) for e in data["evidence"]],
        candidate=CandidateEnvelope.model_validate(data["candidate"]) if data.get("candidate") and draft.content_origin == "model" else None,
        draft=draft, precheck_results=checks, open_findings=[ReviewFinding.model_validate(f) for f in data["findings"] if f["status"] != "resolved"],
        required_criteria=required_criteria(state, draft), package_sha256="0" * 64, created_at=now())
    package.package_sha256 = package_hash(package)
    return package
