"""Explicit data routes. Unrecognized sources are denied by default."""
from dataclasses import dataclass


@dataclass(frozen=True)
class SourcePolicy:
    route: str
    scope: str
    public_rag: bool = False


POLICIES = {
    "bundled_classic": SourcePolicy("rag", "public", True),
    "public_document": SourcePolicy("rag", "public", True),
    "concept_definition": SourcePolicy("rag", "public", True),
    "formula": SourcePolicy("structured", "public"),
    "herb": SourcePolicy("structured", "public"),
    "dosage": SourcePolicy("structured", "public"),
    "patient_fact": SourcePolicy("structured", "patient"),
    "attachment": SourcePolicy("direct", "run"),
    "chat": SourcePolicy("direct", "thread"),
    "candidate": SourcePolicy("direct", "run"),
}


def policy_for(source_type: str) -> SourcePolicy:
    return POLICIES.get(source_type, SourcePolicy("denied", "none"))


def require_public_source(source_type: str):
    if not policy_for(source_type).public_rag:
        raise ValueError("Source type is not allowed in public RAG")
