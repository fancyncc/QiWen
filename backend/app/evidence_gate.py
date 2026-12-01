"""Final evidence freshness checks run inside the answer commit transaction."""
import json

from .knowledge_ingestion.store import active_chunk_ids, provenance
from .attachment_evidence import verify_attachment_evidence


def verify_evidence(db, state, context):
    linked = {r[0] for r in db.execute("SELECT DISTINCT chunk_id FROM chunk_sources")}
    active = active_chunk_ids(db)
    for doc in state.get("docs", []):
        row = db.execute("SELECT title,chapter,body FROM corpus WHERE id=?", (doc["id"],)).fetchone()
        # Conceptual sources have their own source-verified immutable registry.
        if row is None:
            from .evidence_sources import source_lookup
            concept = source_lookup([]).get(doc["id"])
            if concept and all(doc.get(k) == concept[k] for k in ("title", "chapter", "body")):
                continue
        if not row or any(doc.get(k) != row[k] for k in ("title", "chapter", "body")):
            raise RuntimeError("Public evidence changed before commit")
        if doc["id"] in linked and doc["id"] not in active:
            raise RuntimeError("Public source disabled before commit")
        expected = doc.get("retrieval", {}).get("source_revisions")
        if expected is not None and expected != provenance(db, doc["id"]):
            raise RuntimeError("Public source revision changed before commit")
    verify_attachment_evidence(db, state, list(getattr(context, "attachment_evidence", {}).values()))
