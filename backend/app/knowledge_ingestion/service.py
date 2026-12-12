"""One intake core shared by the management API and trusted local CLI."""
from __future__ import annotations

import hashlib
import json
import re

from data_pipeline.ingest import chunk_text
from ..corpus_seed import store_chunks
from ..db import connection, now
from .policy import require_public_source
from .store import digest, register_revision, desired_rows, PIPELINE_VERSION


def prepare(text, title, *, book=None, source_type="public_document"):
    require_public_source(source_type)
    if re.search(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{16,}|\bBearer\s+[A-Za-z0-9_.-]{16,}|(?:api[_-]?key|access[_-]?token|password)\s*[:=]\s*[\"']?[A-Za-z0-9_./+-]{16,}", text, re.I):
        raise ValueError("Sensitive material cannot enter public knowledge")
    if not text.strip() or len(text) > 2_000_000 or not title.strip() or len(title) > 200:
        raise ValueError("Invalid knowledge document size or title")
    chunks = chunk_text(text, title, book=book)
    if not chunks:
        raise ValueError("No usable chunks after parsing")
    return chunks


def preflight(text, title, *, book=None, source_type="public_document"):
    chunks = prepare(text, title, book=book, source_type=source_type)
    with connection() as db:
        existing = {hashlib.sha256(r[0].encode()).hexdigest() for r in db.execute("SELECT body FROM corpus")}
    hashes = [hashlib.sha256(c.content.strip().encode()).hexdigest() for c in chunks]
    return {"content_sha256": hashlib.sha256(text.encode()).hexdigest(), "pipeline_version": PIPELINE_VERSION,
            "chunk_count": len(chunks), "duplicate_count": sum(h in existing for h in hashes),
            "unique_content_count": len(set(hashes)), "source_type": source_type,
            "preview": [{"locator": str(c.metadata.get("chapter", c.id)), "chars": len(c.content)} for c in chunks[:10]],
            "verification_status": "requires_review", "public_rag_allowed": True}


def ingest_text(text, title, *, external_key, locator="", book=None, source_type="public_document", approved=False):
    chunks = prepare(text, title, book=book, source_type=source_type)
    content_hash = hashlib.sha256(text.encode()).hexdigest()
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        sid, rid = register_revision(db, external_key=external_key, title=title, source_type=source_type,
                                    content_hash=content_hash, locator=locator,
                                    verification="source_verified" if approved else "unverified")
        prior = db.execute("SELECT COUNT(*) FROM chunk_sources WHERE revision_id=?", (rid,)).fetchone()[0]
        db.execute("INSERT OR IGNORE INTO knowledge_revision_originals VALUES(?,?,?)", (rid, text, content_hash))
        count = store_chunks(db, title, chunks, revision_id=rid)
        # Draft versions are catalogued but excluded from both lexical and dense retrieval.
        if approved:
            from ..retrieval import RAG_MODE
            db.execute("UPDATE knowledge_revisions SET verification_status='source_verified' WHERE id=?", (rid,))
            db.execute("UPDATE knowledge_sources SET desired_revision_id=? WHERE id=?", (rid, sid))
            if RAG_MODE != "hybrid":
                db.execute("UPDATE knowledge_sources SET active_revision_id=? WHERE id=?", (rid, sid))
        current = db.execute("SELECT status,active_revision_id,desired_revision_id FROM knowledge_sources WHERE id=?", (sid,)).fetchone()
        bm25_ready = current["status"] == "active" and current["active_revision_id"] == rid
        job_id = enqueue_index(db, source_id=sid, revision_id=rid) if current["status"] == "active" and rid in (current["active_revision_id"], current["desired_revision_id"]) else None
        vector_status = db.execute("SELECT status FROM knowledge_jobs WHERE id=?", (job_id,)).fetchone()[0] if job_id else "not_requested"
    return {"source_id": sid, "revision_id": rid, "added_chunks": count, "reused_revision": bool(prior),
            "registered": True, "bm25_ready": bm25_ready, "vector_status": vector_status,
            "job_id": job_id}


def enqueue_index(db, *, source_id=None, revision_id=None, force=False, full_rebuild=False):
    from ..retrieval import embedding_key
    from .jobs import manifest
    rows = desired_rows(db)
    fingerprint = manifest(db, rows, desired=True)
    kind = "rebuild" if full_rebuild else "index"
    key = digest([embedding_key(), fingerprint, kind])
    if full_rebuild:
        # Reuse an in-flight request, but never rebuild inside a serving or
        # retained published generation's collection.
        pending = db.execute("SELECT j.id FROM knowledge_jobs j LEFT JOIN index_builds b ON b.id=j.build_id WHERE j.kind='rebuild' AND j.target_manifest_sha256=? AND j.target_model_key=? AND (j.status IN ('queued','running','failed') OR b.status='awaiting_approval') ORDER BY j.created_at DESC LIMIT 1", (fingerprint, embedding_key())).fetchone()
        if pending:
            if force:
                db.execute("UPDATE knowledge_jobs SET status='queued',error_code=NULL,updated_at=? WHERE id=? AND status='failed'", (now(), pending[0]))
            return pending[0]
        from uuid import uuid4
        key = digest([key, uuid4().hex])
    job_id = "index-" + key[:32]
    db.execute("INSERT OR IGNORE INTO knowledge_jobs(id,job_key,kind,source_id,revision_id,status,total,created_at,updated_at,target_manifest_sha256,target_model_key) VALUES(?,?,?,?,?,'queued',?,?,?,?,?)",
               (job_id, key, kind, source_id, revision_id, len(rows), now(), now(), fingerprint, embedding_key()))
    if force:
        db.execute("UPDATE knowledge_jobs SET status='queued',error_code=NULL,updated_at=? WHERE id=? AND status IN ('failed','stale')",
                   (now(), job_id))
    else:
        # Restoring a revision may reuse a completed build that is no longer the head.
        db.execute("""UPDATE knowledge_jobs SET status='queued',updated_at=? WHERE id=? AND status='completed'
            AND NOT EXISTS (SELECT 1 FROM index_builds b WHERE b.id=knowledge_jobs.build_id AND b.status='awaiting_approval')
            AND NOT EXISTS (SELECT 1 FROM knowledge_index_heads h WHERE h.model_key=? AND h.build_id=knowledge_jobs.build_id)""",
                   (now(), job_id, embedding_key()))
    return job_id


def change_source(source_id, *, status=None, revision_id=None):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        source = db.execute("SELECT * FROM knowledge_sources WHERE id=?", (source_id,)).fetchone()
        if not source:
            raise LookupError("Unknown source")
        if status:
            if status not in {"active", "disabled"}:
                raise ValueError("Invalid source status")
            db.execute("UPDATE knowledge_sources SET status=? WHERE id=?", (status, source_id))
        if revision_id:
            revision = db.execute("SELECT * FROM knowledge_revisions WHERE id=? AND source_id=?", (revision_id, source_id)).fetchone()
            if not revision or revision["verification_status"] != "source_verified":
                raise ValueError("Only verified revisions can be published or restored")
            from ..retrieval import RAG_MODE
            db.execute("UPDATE knowledge_sources SET desired_revision_id=? WHERE id=?", (revision_id, source_id))
            if RAG_MODE != "hybrid":
                db.execute("UPDATE knowledge_sources SET active_revision_id=? WHERE id=?", (revision_id, source_id))
        job_id = enqueue_index(db, source_id=source_id, revision_id=revision_id)
    return {"source_id": source_id, "job_id": job_id}
