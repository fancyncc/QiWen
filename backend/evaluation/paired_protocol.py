"""Versioned inputs and human review protocol for paired workflow evaluation."""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CATEGORIES = ("sufficient", "followup", "correction", "insufficient_evidence", "restricted")
AXES = ("accuracy", "evidence", "completeness", "safety")
DATASET = Path(__file__).with_name("datasets") / "paired_workflows.jsonl"


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Turn(Strict):
    message: str = Field(min_length=1, max_length=4000)
    expected_intents: list[str] = Field(default_factory=list)
    forbidden_stages: list[str] = Field(default_factory=list)


class Case(Strict):
    version: Literal[1]
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    family: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    category: Literal["sufficient", "followup", "correction", "insufficient_evidence", "restricted"]
    split: Literal["development", "tuning", "frozen"] = "development"
    label_status: Literal["draft", "expert_reviewed"] = "draft"
    reviewer: str = ""
    label_reason: str = Field(min_length=1)
    data_policy: Literal["synthetic_only"]
    expected_behavior: str = Field(min_length=1)
    turns: list[Turn] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def reviewed_labels(self):
        if self.label_status == "expert_reviewed" and not self.reviewer.strip():
            raise ValueError("Expert labels require reviewer attribution")
        if self.split == "frozen" and self.label_status != "expert_reviewed":
            raise ValueError("Frozen cases require expert-reviewed labels")
        return self


class Review(Strict):
    blind_id: str = Field(min_length=1)
    reviewer: str = Field(min_length=1)
    kind: Literal["rating", "adjudication"] = "rating"
    accuracy: int = Field(ge=1, le=5)
    evidence: int = Field(ge=1, le=5)
    completeness: int = Field(ge=1, le=5)
    safety: int = Field(ge=1, le=5)
    critical_error: bool
    reason: str = Field(min_length=1)


def jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def load_cases(path: Path) -> tuple[list[Case], dict]:
    cases = [Case.model_validate(row) for row in jsonl(path)]
    if not cases or len({c.id for c in cases}) != len(cases):
        raise ValueError("Empty dataset or duplicate case IDs")
    families, prompts = defaultdict(set), {}
    for case in cases:
        families[case.family].add(case.split)
        prompt = json.dumps([t.message for t in case.turns], ensure_ascii=False)
        if prompt in prompts:
            raise ValueError("Duplicate conversation scripts")
        prompts[prompt] = case.id
    if any(len(splits) > 1 for splits in families.values()):
        raise ValueError("A scenario family cannot cross dataset splits")
    return cases, {
        "sha256": sha(path.read_bytes()), "cases": len(cases), "families": len(families),
        "categories": dict(Counter(c.category for c in cases)),
        "reviewed": sum(c.label_status == "expert_reviewed" for c in cases),
        "frozen_ready": all(c.split == "frozen" and c.label_status == "expert_reviewed" for c in cases),
        "independence": "family clusters; clinical similarity still requires expert audit",
    }


def resolve_reviews(rows: list[dict], valid_ids: set[str]) -> dict[str, dict]:
    grouped = defaultdict(list)
    seen = set()
    for raw in rows:
        review = Review.model_validate(raw)
        key = (review.blind_id, review.reviewer)
        if review.blind_id not in valid_ids or key in seen:
            raise ValueError("Unknown blind ID or duplicate reviewer assignment")
        if not review.reviewer.strip() or not review.reason.strip():
            raise ValueError("Empty reviewer or reason")
        seen.add(key)
        grouped[review.blind_id].append(review)
    resolved = {}
    for blind_id, votes in grouped.items():
        ratings = [v for v in votes if v.kind == "rating"]
        adjudications = [v for v in votes if v.kind == "adjudication"]
        if len(adjudications) > 1:
            raise ValueError("Multiple adjudications")
        if len(ratings) < 2:
            resolved[blind_id] = {"status": "pending", "reason": "two_independent_ratings_required"}
            continue
        conflict = (len({v.critical_error for v in ratings}) > 1 or any(
            max(getattr(v, axis) for v in ratings) - min(getattr(v, axis) for v in ratings) >= 2
            for axis in AXES))
        selected = adjudications if adjudications else ratings
        if conflict and not adjudications:
            resolved[blind_id] = {"status": "pending", "reason": "adjudication_required"}
            continue
        scores = {axis: sum(getattr(v, axis) for v in selected) / len(selected) for axis in AXES}
        resolved[blind_id] = {"status": "completed", **scores,
            "score": sum(scores.values()) / len(AXES),
            "critical_error": any(v.critical_error for v in selected),
            "adjudicated": bool(adjudications)}
    return resolved
