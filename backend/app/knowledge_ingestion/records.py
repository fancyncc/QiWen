"""Reviewed structured fields with exact original-text and chunk provenance."""
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..db import connection, now
from .store import digest

FIELDS = {
    "formula": {"name", "composition", "indication", "modifications", "contraindications", "dosage_original"},
    "herb": {"name", "properties", "effects", "indications", "processing", "contraindications", "dosage_original"},
    "syndrome": {"name", "manifestations", "supporting_clues", "opposing_clues", "differentials"},
    "constitution": {"name", "characteristics", "assessment_method", "exclusions"},
}


class SourceField(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    field: str = Field(min_length=1, max_length=40)
    value: str = Field(min_length=1, max_length=2000)
    quote: str = Field(min_length=1, max_length=3000)
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)
    chunk_id: str = Field(min_length=1, max_length=64)


class RecordInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    kind: Literal["formula", "herb", "syndrome", "constitution"]
    fields: list[SourceField] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def check_fields(self):
        names = [f.field for f in self.fields]
        if "name" not in names or len(set(names)) != len(names) or not set(names) <= FIELDS[self.kind]:
            raise ValueError("Structured record fields do not match its kind")
        return self


def init_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS knowledge_records(
      record_id TEXT PRIMARY KEY, revision_id TEXT NOT NULL REFERENCES knowledge_revisions(id) ON DELETE CASCADE,
      kind TEXT NOT NULL, payload_json TEXT NOT NULL, verified_by TEXT NOT NULL, created_at TEXT NOT NULL)""")


def register(body: RecordInput, actor_id):
    payload = body.model_dump()
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        source = db.execute("SELECT o.original_text FROM knowledge_revision_originals o JOIN knowledge_revisions r ON r.id=o.revision_id WHERE r.id=? AND r.verification_status='source_verified'", (body.revision_id,)).fetchone()
        if not source:
            raise ValueError("A verified original revision is required")
        for item in body.fields:
            linked = db.execute("SELECT c.body FROM corpus c JOIN chunk_sources cs ON cs.chunk_id=c.id WHERE cs.revision_id=? AND c.id=?", (body.revision_id, item.chunk_id)).fetchone()
            if (not linked or item.end_char <= item.start_char or source[0][item.start_char:item.end_char] != item.quote
                    or item.quote not in linked[0] or item.value not in item.quote):
                raise ValueError("A structured field must retain exact supporting original text")
        identifier = digest(payload)
        db.execute("INSERT OR IGNORE INTO knowledge_records VALUES(?,?,?,?,?,?)",
                   (identifier, body.revision_id, body.kind, json.dumps(payload, ensure_ascii=False), actor_id, now()))
    return {"record_id": identifier, "revision_id": body.revision_id, "status": "verified"}


def for_chunks(chunk_ids):
    if not chunk_ids:
        return {}
    wanted = set(chunk_ids)
    result = {}
    with connection() as db:
        records = db.execute("""SELECT k.* FROM knowledge_records k JOIN knowledge_revisions r ON r.id=k.revision_id
          JOIN knowledge_sources s ON s.id=r.source_id WHERE s.status='active' AND s.active_revision_id=r.id AND s.scope='public'""")
        for row in records:
            payload = json.loads(row["payload_json"])
            for key in {field["chunk_id"] for field in payload["fields"]} & wanted:
                result.setdefault(key, []).append({"record_id": row["record_id"], "revision_id": row["revision_id"], "kind": row["kind"],
                    "fields": [field for field in payload["fields"] if field["chunk_id"] == key]})
    return result
