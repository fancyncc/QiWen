"""Strict, versioned contracts shared by orchestration, review and persistence."""
from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..prescription import CandidatePlan, Dosage
from ..clinical_output import SyndromeAssessment, ConstitutionAssessment, PortraitProposal, KnowledgeAnswer

ARCHITECTURE = "workflow_sequential_agents_v2"
POLICY = "sequential_review_v1"
DEFINITION = "qiwen_sequential_consultation_v2"
ORDER = ["bianzheng", "formula", "herb", "reviewer"]
ID = Annotated[str, Field(min_length=1, max_length=64)]
SourceID = Annotated[str, Field(min_length=1, max_length=200)]
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[str, Field(max_length=1000)]
StageName = Literal["bianzheng", "formula", "herb", "reviewer"]
ExpertName = Literal["bianzheng", "formula", "herb"]
ResultKind = Literal["knowledge", "clinical_analysis", "formula_reference", "clarification", "risk_notice", "requirements"]
CheckStatus = Literal["passed", "failed", "unknown", "not_applicable"]
CriterionCode = Literal["scope_integrity", "fact_fidelity", "evidence_integrity", "clinical_consistency",
    "formula_provenance", "herb_safety", "dosage_integrity", "cross_artifact_consistency", "answer_fidelity", "goal_completion"]
CRITERIA = list(CriterionCode.__args__)
FindingCode = Literal["scope_mismatch", "unauthorized_source", "stale_scope", "stale_evidence", "fabricated_fact",
    "negation_misread", "citation_not_found", "citation_not_supporting", "claim_coverage_missing", "assessment_conflict",
    "composition_mismatch", "unsupported_selection", "known_allergy", "compatibility_conflict", "known_special_risk",
    "dose_source_missing", "dose_source_mismatch", "unsafe_dose_statement", "artifact_version_mismatch",
    "candidate_hash_mismatch", "safety_warning_omitted", "summary_distortion", "required_patient_input",
    "goal_not_answered", "optional_information_unknown", "reference_dose_unavailable"]
NONBLOCKING_FINDING_CODES = frozenset({"optional_information_unknown", "reference_dose_unavailable"})


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    @classmethod
    def model_json_schema(cls, *args, **kwargs):
        # Titles repeat property names in large nested tool schemas. Removing
        # this annotation changes no field, constraint, or local validation.
        schema = super().model_json_schema(*args, **kwargs)
        def compact(value, *, properties=False):
            if isinstance(value, dict):
                return {key: compact(item, properties=key in {"properties", "$defs"})
                        for key, item in value.items() if properties or key != "title"}
            if isinstance(value, list):
                return [compact(item) for item in value]
            return value
        return compact(schema)


def canonical(value) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


class ArtifactRef(Contract):
    artifact_id: ID
    revision: int = Field(ge=1)
    payload_sha256: Hash


class ScopeSnapshot(Contract):
    identity_mode: Literal["clinical", "knowledge", "unresolved"]
    subject: str = Field(max_length=80)
    subject_confirmed: bool
    subject_epoch: int = Field(ge=0)
    episode_id: ID | None
    episode_version: int | None = Field(ge=1)
    safety_state_version: int = Field(ge=0)
    profile_revision: int | None = Field(ge=0)
    profile_sha256: Hash | None
    facts_sha256: Hash
    inquiry_sha256: Hash
    scope_sha256: Hash


class StageCompletion(Contract):
    dispatch_id: ID
    stage: StageName
    artifact_ref: ArtifactRef | None
    review_attempt_id: ID | None
    outcome: Literal["completed", "no_candidate", "insufficient_evidence", "passed", "revise", "needs_input", "rejected"]
    lifecycle: Literal["active", "invalidated"]
    scope_sha256: Hash
    completed_at: str

    @model_validator(mode="after")
    def binding(self):
        if (self.stage == "reviewer") != (self.review_attempt_id is not None) or (self.stage != "reviewer") != (self.artifact_ref is not None):
            raise ValueError("Stage completion must bind its actual execution")
        return self


class WorkflowCursor(Contract):
    workflow_definition_id: Literal["qiwen_sequential_consultation_v2"] = DEFINITION
    stage_order: list[StageName] = Field(default_factory=lambda: list(ORDER), min_length=4, max_length=4)
    current_stage: Literal["bianzheng", "formula", "herb", "reviewer", "finished"] = "bianzheng"
    stage_index: int = Field(default=1, ge=1, le=5)
    stage_status: Literal["pending", "running", "completed", "awaiting_input", "failed"] = "pending"
    current_dispatch_id: ID | None = None
    stage_dispatch_count: int = Field(default=0, ge=0, le=12)
    completed_stage_refs: list[StageCompletion] = Field(default_factory=list, max_length=12)
    repair_round: int = Field(default=0, ge=0, le=2)
    repair_ticket_id: ID | None = None
    scope_sha256: Hash

    @model_validator(mode="after")
    def fixed_order(self):
        if self.stage_order != ORDER or self.current_stage != (ORDER + ["finished"])[self.stage_index - 1]:
            raise ValueError("Stage order or cursor is invalid")
        return self


class ConsultationGoal(Contract):
    goal_id: ID
    workflow_definition_id: Literal["qiwen_sequential_consultation_v2"] = DEFINITION
    answer_focus: list[Annotated[str, Field(max_length=300)]] = Field(max_length=10)
    allowed_result_kinds: list[ResultKind] = Field(max_length=6)
    required_stage_order: list[StageName] = Field(default_factory=lambda: list(ORDER), min_length=4, max_length=4)
    completion_criteria: list[CriterionCode] = Field(max_length=10)
    unresolved_issue_ids: list[ID] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def all_stages(self):
        if self.required_stage_order != ORDER:
            raise ValueError("All four stages are required")
        return self


class WorkflowDispatchRecord(Contract):
    """A program-generated audit record, never an LLM output schema."""
    decision_id: ID
    run_id: ID
    current_stage: StageName
    stage_index: int = Field(ge=1, le=4)
    origin: Literal["workflow"] = "workflow"
    purpose: Literal["initial", "repair"]
    goal_text: Text
    input_artifact_ids: list[ID] = Field(max_length=20)
    evidence_ids: list[SourceID] = Field(max_length=60)
    issue_ids: list[ID] = Field(max_length=30)
    repair_ticket_id: ID | None
    reason_code: Literal["initial_analysis", "upstream_ready", "review_repair"]
    scope_sha256: Hash
    created_at: str

    @model_validator(mode="after")
    def bound_stage(self):
        if ORDER[self.stage_index - 1] != self.current_stage:
            raise ValueError("Dispatch stage and index disagree")
        if (self.purpose == "repair") != bool(self.repair_ticket_id):
            raise ValueError("Repair dispatch must bind its ticket")
        if self.purpose == "repair" and (not self.issue_ids or self.reason_code != "review_repair"):
            raise ValueError("Repair dispatch requires actual review issues")
        return self


class HandoffContext(Contract):
    original_query: str = Field(min_length=1, max_length=4000)
    identity_mode: Literal["clinical", "knowledge", "unresolved"]
    scope_sha256: Hash
    fact_ids: list[ID] = Field(max_length=256)
    inquiry_question_ids: list[ID] = Field(max_length=30)
    prior_artifact_refs: list[ArtifactRef] = Field(max_length=20)
    evidence_ids: list[SourceID] = Field(max_length=128)


class ExpertTask(Contract):
    task_id: ID
    run_id: ID
    goal_id: ID
    decision_id: ID
    expert: ExpertName
    stage_index: int = Field(ge=1, le=3)
    dispatch_id: ID
    purpose: Literal["initial", "evidence_recovery", "resolve_conflict", "repair"]
    goal_text: Text
    scope_sha256: Hash
    handoff_context: HandoffContext
    input_artifact_refs: list[ArtifactRef] = Field(max_length=20)
    evidence_ids: list[SourceID] = Field(max_length=60)
    issue_ids: list[ID] = Field(max_length=30)
    expected_payload_type: Literal["bianzheng.v1", "bianzheng.v2", "formula.v1", "herb.v1"]
    tool_allowlist: list[Annotated[str, Field(max_length=80)]] = Field(max_length=12)
    max_model_steps: int = Field(ge=1, le=12)
    status: Literal["queued", "running", "completed", "failed", "cancelled", "invalidated"]
    created_at: str
    started_at: str | None
    finished_at: str | None

    @model_validator(mode="after")
    def role_binding(self):
        allowed = {self.expert + ".v1"} | ({"bianzheng.v2"} if self.expert == "bianzheng" else set())
        if ORDER[self.stage_index - 1] != self.expert or self.expected_payload_type not in allowed:
            raise ValueError("Task stage and payload do not match")
        return self


class FactSource(Contract):
    kind: Literal["message", "attachment", "confirmed_profile"]
    source_id: ID
    source_revision: str | None = Field(max_length=100)
    quote: Text
    start_char: int | None = Field(ge=0)
    end_char: int | None = Field(ge=0)
    collected_at: str


class FactRecord(Contract):
    fact_id: ID
    fact_version_id: ID | None = None
    logical_fact_id: Hash | None = None
    version_no: int | None = Field(default=None, ge=1)
    category: str = Field(max_length=80)
    entity: str = Field(max_length=100)
    subject: str = Field(max_length=80)
    assertion: Literal["present", "absent", "uncertain"]
    temporal_scope: Literal["current", "past", "ended", "unknown"]
    confirmation: Literal["explicit", "user_confirmed", "pending"]
    value_text: Text
    sources: list[FactSource] = Field(min_length=1, max_length=10)


class EvidenceLocator(Contract):
    title: str = Field(max_length=300)
    chapter: str | None = Field(max_length=300)
    paragraph: int | None = Field(ge=0)
    start_char: int | None = Field(ge=0)
    end_char: int | None = Field(ge=0)


class SourceRevisionRef(Contract):
    source_id: SourceID
    revision_id: str = Field(max_length=200)
    sha256: Hash


class EvidenceRecord(Contract):
    evidence_id: SourceID
    kind: Literal["classics", "formula", "herb", "dosage", "attachment", "rule"]
    source_id: SourceID
    source_version: str = Field(max_length=200)
    source_sha256: Hash
    excerpt: str = Field(max_length=4000)
    excerpt_sha256: Hash
    locator: EvidenceLocator
    provenance_refs: list[SourceRevisionRef] = Field(max_length=20)
    observation_id: ID
    visibility: Literal["public", "current_run_private"]
    verification_status: Literal["source_verified", "unverified", "invalid"]


class ClinicalBasisItemV1(Contract):
    basis_id: ID
    statement: Text
    supporting_fact_ids: list[ID] = Field(max_length=10)
    evidence_ids: list[SourceID] = Field(max_length=10)


class ClinicalBasisItem(ClinicalBasisItemV1):
    opposing_fact_ids: list[ID] = Field(default_factory=list, max_length=40)


class DifferentialItem(Contract):
    name: str = Field(max_length=200)
    supporting_fact_ids: list[ID] = Field(max_length=10)
    opposing_fact_ids: list[ID] = Field(max_length=10)
    unknown_items: list[Text] = Field(max_length=5)
    explanation: Text


class BianzhengPayloadV1(Contract):
    """Read-only historical payload; never selected for new model output."""
    syndrome: str = Field(max_length=200)
    conclusion: str = Field(max_length=3000)
    summary: Text
    supporting_fact_ids: list[ID] = Field(max_length=40)
    opposing_fact_ids: list[ID] = Field(max_length=40)
    clinical_basis: list[ClinicalBasisItemV1] = Field(max_length=6)
    differentials: list[DifferentialItem] = Field(max_length=3)
    treatment_principle: str = Field(max_length=300)
    confidence: float | None = Field(ge=0, le=1)


class BianzhengPayload(Contract):
    knowledge_answers: list[KnowledgeAnswer] = Field(default_factory=list, max_length=12)
    historical_fact_ids: list[ID] = Field(default_factory=list, max_length=64)
    syndrome_assessments: list[SyndromeAssessment] = Field(default_factory=list, max_length=6)
    constitution_assessments: list[ConstitutionAssessment] = Field(default_factory=list, max_length=9)
    conclusion: str = Field(max_length=3000)
    summary: Text
    supporting_fact_ids: list[ID] = Field(max_length=40)
    opposing_fact_ids: list[ID] = Field(max_length=40)
    clinical_basis: list[ClinicalBasisItem] = Field(max_length=6)
    differentials: list[DifferentialItem] = Field(max_length=3)
    treatment_principle: str = Field(max_length=300)


class CandidateEnvelope(Contract):
    candidate_id: ID
    revision: int = Field(ge=1)
    supersedes_candidate_id: ID | None
    scope_sha256: Hash
    assessment_ref: ArtifactRef
    formula_evidence_ids: list[SourceID] = Field(min_length=1, max_length=10)
    plan: CandidatePlan
    plan_sha256: Hash
    status: Literal["draft", "under_review", "rejected", "approved", "final", "superseded"]


class FormulaComparisonItem(Contract):
    formula_evidence_id: SourceID
    name: str = Field(max_length=100)
    supporting_fact_ids: list[ID] = Field(max_length=10)
    opposing_fact_ids: list[ID] = Field(max_length=10)
    fit_explanation: Text
    unmet_conditions: list[Text] = Field(max_length=10)


class FormulaPayload(Contract):
    assessment_ref: ArtifactRef
    comparison: str = Field(max_length=3000)
    compared_formulas: list[FormulaComparisonItem] = Field(max_length=3)
    selected_formula_evidence_id: SourceID | None
    selection_reason: str = Field(max_length=1500)
    unmet_conditions: list[Text] = Field(max_length=10)
    candidate: CandidateEnvelope | None


class CheckResult(Contract):
    status: CheckStatus
    finding_codes: list[FindingCode] = Field(max_length=20)
    evidence_ids: list[SourceID] = Field(max_length=30)
    observation_ids: list[ID] = Field(max_length=30)


class HerbCheckItem(Contract):
    herb_id: SourceID
    name: str = Field(max_length=100)
    identity_status: CheckStatus
    preparation_status: CheckStatus
    dosage_status: Literal["verified", "unverified", "rejected", "not_requested"]
    evidence_ids: list[SourceID] = Field(max_length=20)
    effect_explanation: Text
    risk_notes: list[Text] = Field(max_length=10)


class HerbPayload(Contract):
    formula_ref: ArtifactRef
    candidate_id: ID | None
    candidate_sha256: Hash | None
    recommendation: Literal["no_objection", "revise_candidate", "need_patient_input", "insufficient_evidence"]
    clinical_review: str = Field(max_length=3000)
    herb_checks: list[HerbCheckItem] = Field(max_length=40)
    compatibility: CheckResult
    patient_risk: CheckResult
    problems: list[Text] = Field(max_length=30)
    required_actions: list[Text] = Field(max_length=30)


class ExpertArtifact(Contract):
    artifact_id: ID
    run_id: ID
    task_id: ID
    expert: ExpertName
    schema_version: Literal[1, 2] = 2
    revision: int = Field(ge=1)
    supersedes_artifact_id: ID | None
    scope_sha256: Hash
    input_artifact_refs: list[ArtifactRef] = Field(max_length=20)
    artifact_status: Literal["completed", "need_user_input", "insufficient_evidence"]
    information_gap: Literal["patient", "optional", "evidence", "none"]
    question_ids: list[ID] = Field(max_length=3)
    uncertainties: list[Annotated[str, Field(max_length=500)]] = Field(max_length=20)
    evidence_ids: list[SourceID] = Field(max_length=60)
    payload: BianzhengPayload | BianzhengPayloadV1 | FormulaPayload | HerbPayload
    payload_sha256: Hash
    acceptance_receipt_id: ID
    lifecycle: Literal["active", "superseded", "rejected"]
    created_at: str

    @model_validator(mode="after")
    def typed_payload(self):
        expected = {"bianzheng": (BianzhengPayload, BianzhengPayloadV1), "formula": FormulaPayload, "herb": HerbPayload}[self.expert]
        if not isinstance(self.payload, expected) or digest(self.payload) != self.payload_sha256:
            raise ValueError("Artifact payload or hash does not match")
        return self


class QuestionProposal(Contract):
    question_text: str = Field(min_length=1, max_length=500)
    category: Literal["identity", "episode", "symptom", "safety", "optional"]
    necessity: Literal["mandatory", "optional"]
    related_fact_ids: list[ID] = Field(max_length=10)
    reason: str = Field(max_length=500)
    proposed_by: Literal["bianzheng", "formula", "herb", "reviewer", "workflow"]


class PendingQuestion(QuestionProposal):
    question_id: ID
    run_id: ID
    thread_id: ID
    subject: str = Field(max_length=80)
    episode_id: ID | None
    scope_sha256: Hash
    dedup_key: Hash
    status: Literal["pending", "answered", "negative", "unknown", "partial", "superseded"]
    source_artifact_id: ID | None
    source_review_attempt_id: ID | None
    asked_message_id: ID | None
    answer_message_ids: list[ID] = Field(max_length=50)
    created_at: str


class AnswerSection(Contract):
    section_id: str = Field(max_length=80)
    kind: Literal["assessment", "formula", "herb", "non_drug", "guidance", "limitations", "citations", "question", "notice", "knowledge", "requirements"]
    title: str = Field(max_length=100)
    content: str = Field(max_length=6000)
    artifact_refs: list[ArtifactRef] = Field(max_length=10)


class ClaimRecord(Contract):
    claim_id: ID
    section_id: str = Field(max_length=80)
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)
    kind: Literal["patient_fact", "clinical_inference", "source_statement", "formula_composition", "dose_statement", "safety_statement"]
    fact_ids: list[ID] = Field(max_length=20)
    evidence_ids: list[SourceID] = Field(max_length=20)
    artifact_refs: list[ArtifactRef] = Field(max_length=10)


class LiteratureDoseRange(Contract):
    min: float = Field(gt=0)
    max: float = Field(gt=0)
    unit: str = Field(max_length=40)
    kind: Literal["literature_range"]
    basis: Text
    preparation: str = Field(max_length=500)
    source: Text
    url: str = Field(max_length=2000)
    quote: str = Field(max_length=2000)
    checked_at: str = Field(max_length=40)

    @model_validator(mode="after")
    def ordered_range(self):
        if self.max < self.min:
            raise ValueError("Invalid literature dosage range")
        return self


class ReferenceHerb(Contract):
    herb_id: SourceID
    name: str = Field(max_length=100)
    preparation: str = Field(max_length=500)
    source_ids: list[SourceID] = Field(default_factory=list, max_length=20)
    effect: str = Field(default="", max_length=1500)
    cautions: str = Field(default="", max_length=1500)
    verification_status: Literal["unverified", "verified", "rejected"]
    dosage: Dosage
    reference_dose: LiteratureDoseRange | None = None


class PrescriptionReference(Contract):
    name: str = Field(max_length=100)
    source: Text
    rationale: str = Field(max_length=3000)
    indication: str = Field(default="", max_length=2000)
    approved: Literal[False] = False
    dose_notice: Text = ""
    uncertainties: list[Text] = Field(max_length=20)
    safety_warnings: list[Text] = Field(max_length=30)
    herbs: list[ReferenceHerb] = Field(max_length=40)


class CompatibilityView(Contract):
    status: Literal["passed", "failed", "unknown", "not_checked", "conflict_retrying", "conflict_unresolved"]
    personal_plan_approved: bool = False
    dosage_status: Literal["verified", "unverified", "rejected", "not_requested"] = "not_requested"


class ClinicalNote(Contract):
    expert: str = Field(max_length=80)
    content: str = Field(max_length=6000)
    status: str = Field(default="", max_length=100)
    summary: str = Field(default="", max_length=6000)
    syndrome: str = Field(default="", max_length=200)
    confidence: float | None = Field(default=None, ge=0, le=1)
    uncertainties: list[Text] = Field(default_factory=list, max_length=20)
    prescription_advice: str = Field(default="", max_length=6000)
    recommended_formulas: list[Text] = Field(default_factory=list, max_length=10)
    public_warnings: list[Text] = Field(default_factory=list, max_length=30)
    warning: str = Field(default="", max_length=6000)
    reasoning: str = Field(default="", max_length=6000)
    evidence: str = Field(default="", max_length=6000)


class FrozenPresentation(Contract):
    sections: list[AnswerSection] = Field(max_length=12)
    diagnosis_details: str | None = Field(max_length=6000)
    prescription_reference: PrescriptionReference | None
    safety_warnings: list[Text] = Field(max_length=30)
    compatibility: CompatibilityView
    notes: list[ClinicalNote] = Field(max_length=3)


class AnswerDraft(Contract):
    draft_id: ID
    answer_candidate_id: ID
    revision: int = Field(ge=1)
    supersedes_draft_id: ID | None
    run_id: ID
    scope_sha256: Hash
    result_kind: ResultKind
    content_origin: Literal["model", "deterministic_template"]
    template_id: str | None = Field(max_length=100)
    template_version: str | None = Field(max_length=80)
    sections: list[AnswerSection] = Field(max_length=12)
    claims: list[ClaimRecord] = Field(max_length=80)
    artifact_refs: list[ArtifactRef] = Field(max_length=20)
    candidate_id: ID | None
    candidate_sha256: Hash | None
    question_ids: list[ID] = Field(max_length=3)
    evidence_ids: list[SourceID] = Field(max_length=100)
    presentation_payload: FrozenPresentation
    body_markdown: str = Field(max_length=24000)
    content_sha256: Hash
    created_at: str


def draft_hash(draft: AnswerDraft | dict) -> str:
    data = draft.model_dump() if isinstance(draft, AnswerDraft) else dict(draft)
    return digest({key: value for key, value in data.items() if key not in {
        "content_sha256", "created_at", "draft_id", "revision", "supersedes_draft_id"}})


class FindingResolution(Contract):
    finding_id: ID
    replacement_artifact_refs: list[ArtifactRef] = Field(max_length=10)
    evidence_ids: list[SourceID] = Field(max_length=10)
    explanation: Text


class FindingProposal(Contract):
    criterion: CriterionCode
    code: FindingCode
    severity: Literal["critical", "error", "warning", "info"]
    target_kind: Literal["scope", "fact", "evidence", "artifact", "candidate", "draft", "inquiry"]
    target_id: SourceID
    target_revision: int | None = Field(ge=1)
    field_path: str = Field(max_length=300, pattern=r"^(?:/(?:[a-z][a-z0-9_]*|0|[1-9][0-9]*))*$")
    description: str = Field(min_length=1, max_length=1500)
    fact_ids: list[ID] = Field(max_length=20)
    evidence_ids: list[SourceID] = Field(max_length=20)
    responsible_stage: Literal["workflow", "bianzheng", "formula", "herb", "synthesis"]
    repairability: Literal["repairable", "patient_input", "nonrepairable"]
    required_change: str = Field(min_length=1, max_length=1000)


class ReviewFinding(FindingProposal):
    finding_id: ID
    run_id: ID
    first_seen_attempt_id: ID | None
    last_seen_attempt_id: ID | None
    origin: Literal["deterministic", "reviewer"]
    blocks_release: bool
    status: Literal["open", "resolved", "superseded"]
    resolved_by_attempt_id: ID | None
    resolution: FindingResolution | None


class CriterionAssessment(Contract):
    criterion: CriterionCode
    status: CheckStatus
    finding_indexes: list[Annotated[int, Field(ge=0)]] = Field(max_length=30)
    explanation: str = Field(max_length=500)


class ReviewModelOutput(Contract):
    profile_proposal_decision: Literal["not_requested", "approve", "reject"] = "not_requested"
    profile_proposal_hash: Hash | None = None
    verdict: Literal["pass", "revise", "needs_input", "reject"]
    summary: str = Field(max_length=1500)
    criteria: list[CriterionAssessment] = Field(min_length=1, max_length=10)
    findings: list[FindingProposal] = Field(max_length=30)
    resolved_finding_ids: list[ID] = Field(max_length=50)
    resolution_evidence: list[FindingResolution] = Field(max_length=50)
    question_proposals: list[QuestionProposal] = Field(max_length=3)

    @model_validator(mode="after")
    def consistent_report(self):
        if len({c.criterion for c in self.criteria}) != len(self.criteria):
            raise ValueError("Repeated review criterion")
        if any(i >= len(self.findings) for c in self.criteria for i in c.finding_indexes):
            raise ValueError("Unknown finding index")
        if self.verdict == "pass" and (any(c.status in {"failed", "unknown"} for c in self.criteria)
                or any(f.severity in {"critical", "error"} or f.code not in NONBLOCKING_FINDING_CODES for f in self.findings)):
            raise ValueError("Pass conflicts with review findings")
        if self.verdict in {"revise", "reject"} and not self.findings:
            raise ValueError("Review needs concrete findings")
        if self.verdict == "needs_input" and not self.question_proposals:
            raise ValueError("Review needs actual patient questions")
        if set(self.resolved_finding_ids) != {r.finding_id for r in self.resolution_evidence}:
            raise ValueError("Resolution requires evidence")
        return self


class GateCheck(Contract):
    check_id: ID
    code: CriterionCode
    status: CheckStatus
    reason_codes: list[FindingCode] = Field(max_length=30)
    scope_sha256: Hash
    artifact_refs: list[ArtifactRef] = Field(max_length=20)
    candidate_sha256: Hash | None
    draft_sha256: Hash | None
    evidence_manifest_sha256: Hash
    finding_ids: list[ID] = Field(max_length=50)
    checked_at: str


class ReviewPackage(Contract):
    profile_update_proposal: PortraitProposal | None = None
    package_id: ID
    schema_version: Literal[1, 2] = 2
    run_id: ID
    original_query: str = Field(min_length=1, max_length=4000)
    architecture_version: Literal["workflow_sequential_agents_v2"] = ARCHITECTURE
    policy_version: Literal["sequential_review_v1"] = POLICY
    hash_schema_version: Literal[1, 2] = 2
    plan_fingerprint_version: Literal["legacy_v1"] = "legacy_v1"
    goal: ConsultationGoal
    workflow_cursor: WorkflowCursor
    scope: ScopeSnapshot
    facts: list[FactRecord] = Field(max_length=256)
    pending_questions: list[PendingQuestion] = Field(max_length=30)
    artifacts: list[ExpertArtifact] = Field(max_length=20)
    evidence: list[EvidenceRecord] = Field(max_length=128)
    candidate: CandidateEnvelope | None
    draft: AnswerDraft
    precheck_results: list[GateCheck] = Field(max_length=40)
    open_findings: list[ReviewFinding] = Field(max_length=50)
    required_criteria: list[CriterionCode] = Field(max_length=10)
    package_sha256: Hash
    created_at: str


def package_hash(package: ReviewPackage | dict) -> str:
    data = package.model_dump() if isinstance(package, ReviewPackage) else dict(package)
    if data.get("hash_schema_version", 1) == 1:
        # New optional fields must not change historical v1 package hashes.
        if data.get("profile_update_proposal") is None:
            data.pop("profile_update_proposal", None)
        data["facts"] = [{k: v for k, v in fact.items() if k not in {"fact_version_id", "logical_fact_id", "version_no"} or v is not None} for fact in data.get("facts", [])]
    return digest({k: v for k, v in data.items() if k not in {"package_sha256", "created_at"}})


class RepairTicket(Contract):
    repair_ticket_id: ID
    run_id: ID
    acceptance_id: ID
    repair_round: int = Field(ge=1, le=2)
    source_review_attempt_id: ID | None
    issue_ids: list[ID] = Field(min_length=1, max_length=50)
    target_stage: Literal["bianzheng", "formula", "herb", "synthesis"]
    resume_stage: StageName
    required_changes: list[Text] = Field(max_length=30)
    invalidated_artifact_ids: list[ID] = Field(max_length=20)
    invalidated_candidate_ids: list[ID] = Field(max_length=10)
    prior_draft_id: ID
    scope_sha256: Hash
    status: Literal["open", "executing", "awaiting_recheck", "closed", "exhausted"]
    created_at: str
    closed_at: str | None


class ReleaseCapabilities(Contract):
    show_assessment: bool
    show_formula_reference: bool
    show_verified_dosage: bool
    show_personal_plan: bool


class ReleasePermit(Contract):
    permit_id: ID
    run_id: ID
    acceptance_id: ID
    answer_candidate_id: ID
    review_attempt_id: ID
    package_sha256: Hash
    scope_sha256: Hash
    draft_sha256: Hash
    candidate_id: ID | None
    candidate_sha256: Hash | None
    artifact_manifest_sha256: Hash
    evidence_manifest_sha256: Hash
    result_kind: ResultKind
    release_status: Literal["complete", "limited", "awaiting_input", "blocked_notice"]
    capabilities: ReleaseCapabilities
    policy_version: Literal["sequential_review_v1"] = POLICY
    status: Literal["issued", "consumed", "invalidated"]
    issued_at: str
    consumed_at: str | None


class AcceptanceDecision(Contract):
    acceptance_id: ID
    run_id: ID
    review_attempt_id: ID | None
    package_id: ID
    package_sha256: Hash
    action: Literal["release", "repair", "ask_user", "restrict", "abort"]
    reason_codes: list[FindingCode] = Field(max_length=50)
    gate_check_ids: list[ID] = Field(max_length=40)
    blocking_finding_ids: list[ID] = Field(max_length=50)
    repair_ticket_id: ID | None
    question_ids: list[ID] = Field(max_length=3)
    release_permit_id: ID | None
    fallback_template_id: str | None = Field(max_length=100)
    policy_version: Literal["sequential_review_v1"] = POLICY
    created_at: str

    @model_validator(mode="after")
    def one_control_action(self):
        if (self.action == "release") != (self.release_permit_id is not None):
            raise ValueError("Release requires its own permit")
        if (self.action == "repair") != (self.repair_ticket_id is not None):
            raise ValueError("Repair requires its own ticket")
        if self.action == "ask_user" and not self.question_ids:
            raise ValueError("Patient input requires actual questions")
        if (self.action == "restrict") != (self.fallback_template_id is not None):
            raise ValueError("Restriction requires an allowlisted template")
        return self


class ToolObservation(Contract):
    observation_id: ID
    run_id: ID
    task_id: ID | None
    review_attempt_id: ID | None
    actor: StageName
    tool_name: str = Field(max_length=80)
    arguments_sha256: Hash
    outcome: Literal["success", "no_match", "denied", "timeout", "invalid_arguments", "dependency_unavailable", "repeat_limit"]
    evidence_ids: list[SourceID] = Field(max_length=100)
    result_sha256: Hash | None
    started_at: str
    duration_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def owner(self):
        if (self.task_id is None) == (self.review_attempt_id is None):
            raise ValueError("Observation must bind exactly one execution")
        return self


class StageInvocation(Contract):
    dispatch_id: ID
    run_id: ID
    stage: StageName
    stage_index: int = Field(ge=1, le=4)
    decision_id: ID
    scope_sha256: Hash
    expert_task_id: ID | None
    review_attempt_id: ID | None
    repair_round: int = Field(ge=0, le=2)
    started_at: str

    @model_validator(mode="after")
    def binding(self):
        if ORDER[self.stage_index - 1] != self.stage or (self.stage == "reviewer") != (self.review_attempt_id is not None):
            raise ValueError("Dispatch does not match stage")
        if (self.expert_task_id is None) == (self.review_attempt_id is None):
            raise ValueError("Dispatch must bind exactly one execution")
        return self


class StageTransition(Contract):
    transition_id: ID
    run_id: ID
    from_stage: StageName
    to_stage: Literal["bianzheng", "formula", "herb", "reviewer", "finished"]
    trigger: Literal["normal_advance", "review_repair", "final_release"]
    completed_dispatch_id: ID
    repair_ticket_id: ID | None
    scope_sha256: Hash
    policy_version: Literal["sequential_review_v1"] = POLICY
    created_at: str

    @model_validator(mode="after")
    def permitted(self):
        if self.trigger == "normal_advance" and (self.from_stage == "reviewer" or self.to_stage != ORDER[ORDER.index(self.from_stage) + 1]):
            raise ValueError("Cannot skip or reorder stages")
        if self.trigger == "review_repair" and (self.from_stage != "reviewer" or self.to_stage == "finished" or not self.repair_ticket_id):
            raise ValueError("Repair requires terminal review and ticket")
        if self.trigger == "final_release" and (self.from_stage != "reviewer" or self.to_stage != "finished"):
            raise ValueError("Only review can finish the chain")
        return self


class ReviewAttempt(Contract):
    review_attempt_id: ID
    package_id: ID
    run_id: ID
    dispatch_id: ID | None
    stage_index: Literal[4] | None
    attempt_index: int = Field(ge=1)
    package_sha256: Hash
    draft_sha256: Hash
    scope_sha256: Hash
    candidate_sha256: Hash | None
    review_mode: Literal["agent", "deterministic_template"]
    reviewer_role: Literal["reviewer"] | None
    execution_status: Literal["running", "completed", "unavailable", "invalid_output", "cancelled"]
    model_output: ReviewModelOutput | None
    finding_ids: list[ID] = Field(max_length=50)
    tool_observation_ids: list[ID] = Field(max_length=12)
    failure_code: Literal["provider_unavailable", "invalid_review_output", "review_timeout", "budget_exceeded", "cancelled"] | None
    started_at: str
    finished_at: str | None

    @model_validator(mode="after")
    def report_binding(self):
        if (self.review_mode == "agent" and self.execution_status == "completed") != (self.model_output is not None):
            raise ValueError("Review execution and report disagree")
        if self.review_mode == "agent" and (not self.dispatch_id or self.stage_index != 4 or self.reviewer_role != "reviewer"):
            raise ValueError("Agent review is the fourth stage")
        if self.review_mode == "deterministic_template" and (self.dispatch_id or self.stage_index or self.reviewer_role):
            raise ValueError("Template checks cannot impersonate review execution")
        return self


class RunEnvelope(Contract):
    schema_version: Literal[1, 2] = 2
    architecture_version: Literal["workflow_sequential_agents_v2"] = ARCHITECTURE
    workflow_cursor: WorkflowCursor
    policy_version: Literal["sequential_review_v1"] = POLICY
    hash_schema_version: Literal[1, 2] = 2
    plan_fingerprint_version: Literal["legacy_v1"] = "legacy_v1"
    run_id: ID
    thread_id: ID
    user_id: ID
    source_message_id: ID
    original_query: str = Field(min_length=1, max_length=4000)
    selected_upload_ids: list[ID] = Field(max_length=5)
    workflow_phase: Literal["preparing", "routing", "consulting", "drafting", "verifying", "repairing", "awaiting_commit", "terminal"]
    result_kind: ResultKind | None
    started_at: str
    scope: ScopeSnapshot
