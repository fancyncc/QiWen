"""Versioned tool result envelopes; variable diagnostic maps are explicitly JSON."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from ..prescription import Herb, Dosage


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Document(Output):
    id: str
    title: str
    chapter: str
    excerpt: str
    retrieval: dict[str, JsonValue] = Field(default_factory=dict)


class ClassicsOutput(Output):
    documents: list[Document]
    status: str
    warning: str
    retrieval_trace: dict[str, JsonValue] = Field(default_factory=dict)


class ProfileOutput(Output):
    subject: str
    status: Literal["available", "not_applicable"]
    profile: dict[str, JsonValue]
    confirmed_facts: list[dict[str, JsonValue]]


class FormulaRow(Output):
    name: str
    indication: str
    source: str
    contraindications: str
    matched_terms: list[str]
    matched_findings: list[str]
    selection_status: str
    herbs: list[Herb]


class FormulaOutput(Output):
    matched_terms: list[str]
    symptom_fallback: bool
    status: str
    warning: str
    formulas: list[FormulaRow]


class HerbOutput(Output):
    found: bool
    name: str
    herb_id: str | None = None
    properties: str | None = None
    effects: str | None = None
    indications: str | None = None
    dosage: str | None = None
    processing: str | None = None
    contraindications: str | None = None
    source: str | None = None
    structured_dosage: Dosage | None = None
    source_ids: list[str] = Field(default_factory=list)
    verification_status: str | None = None


class DosageRecord(Output):
    id: str
    herb_id: str
    herb_name: str
    min_dose: float | None
    max_dose: float | None
    unit: str
    raw_dosage: str
    preparation: str
    source: str
    source_locator: str
    population: str
    verification_status: str
    reviewed_at: str | None


class DosageOutput(Output):
    herb: str
    evidence: list[DosageRecord]


class CompatibilityOutput(Output):
    status: Literal["passed", "failed"]
    violations: list[str]
    warning: str


class RiskOutput(Output):
    allergy_risks: list[str]
    special_risks: list[str]
    uncovered_allergens: list[str]
    requires_human_review: bool
    medication_interaction_status: Literal["requires_human_review", "unknown"]
    safe: bool
    warning: str


class AttachmentLocator(Output):
    paragraph: int
    start: int
    end: int


class AttachmentDocument(Output):
    id: str
    evidence_id: str
    source_type: Literal["attachment"]
    source_id: str
    revision_id: str
    title: str
    chapter: str
    locator: AttachmentLocator
    quote: str
    excerpt: str
    content_hash: str
    verification_status: Literal["unconfirmed_attachment"]


class AttachmentOutput(Output):
    status: Literal["success", "no_match"]
    documents: list[AttachmentDocument]
    warning: str = ""
