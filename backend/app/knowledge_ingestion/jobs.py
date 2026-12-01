"""Database-backed single-process worker, leases, resume and generation publish."""
from __future__ import annotations

import asyncio
import json
import time
from uuid import uuid4

from ..db import connection, now, one, all_rows
from .store import digest, current_rows

LEASE_SECONDS = 120


def manifest(db, rows):
    sources = [tuple(r) for r in db.execute("SELECT id,status,active_revision_id FROM knowledge_sources WHERE active_revision_id IS NOT NULL ORDER BY id")]
    return digest({"sources": sources, "rows": [(r["id"], r["title"], r["chapter"], r["body"], r.get("metadata", "{}")) for r in rows]})


def recover_jobs():
    with connection() as db:
        db.execute("UPDATE knowledge_jobs SET status='queued',owner=NULL,error_code='worker_interrupted',updated_at=? WHERE status='running' AND (heartbeat IS NULL OR heartbeat<?)",
                   (now(), time.time() - LEASE_SECONDS))


def claim_job(job_id=None):
    recover_jobs()
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT id FROM knowledge_jobs WHERE status='queued' AND (? IS NULL OR id=?) ORDER BY created_at LIMIT 1", (job_id, job_id)).fetchone()
        if not row:
            return None
        owner = str(uuid4())
        db.execute("UPDATE knowledge_jobs SET status='running',owner=?,heartbeat=?,attempts=attempts+1,updated_at=? WHERE id=? AND status='queued'",
                   (owner, time.time(), now(), row["id"]))
        return dict(db.execute("SELECT * FROM knowledge_jobs WHERE id=?", (row["id"],)).fetchone())


def process_one(job_id=None, *, batch_size=32):
    from .. import retrieval
    job = claim_job(job_id)
    if not job:
        return False
    build_id = "build-" + job["job_key"][:32]

    def progress(done, total):
        with connection() as db:
            changed = db.execute("UPDATE knowledge_jobs SET progress=?,total=?,heartbeat=?,updated_at=? WHERE id=? AND owner=? AND status='running'",
                                 (done, total, time.time(), now(), job["id"], job["owner"])).rowcount
            if not changed:
                raise RuntimeError("Index lease lost")

    try:
        if retrieval.RAG_MODE != "hybrid" or not retrieval.embedding_configured():
            raise MissingEmbeddingConfiguration()
        with connection() as db:
            rows = current_rows(db)
            fingerprint = manifest(db, rows)
            key = retrieval.embedding_key()
            if digest([key, fingerprint]) != job["job_key"]:
                raise SourceChanged()
            collection_name = "classics_build_" + job["job_key"][:32]
            db.execute("INSERT OR IGNORE INTO index_builds(id,model_key,manifest_sha256,collection_name,status,expected_count,created_at) VALUES(?,?,?,?,'building',?,?)",
                       (build_id, key, fingerprint, collection_name, len(rows), now()))
            db.execute("UPDATE index_builds SET status='building' WHERE id=? AND status!='ready'", (build_id,))
            db.execute("UPDATE knowledge_jobs SET build_id=? WHERE id=?", (build_id, job["id"]))
        target = retrieval.named_collection(collection_name)
        previous = retrieval._collection()
        # Reuse only the same model space and byte-identical source bodies.
        # A new generation must not re-embed the unchanged corpus.
        for start in range(0, len(rows), 128):
            batch = rows[start:start + 128]
            progress(start, len(rows))
            saved = previous.get(ids=[r["id"] for r in batch], include=["embeddings", "documents"])
            bodies = {r["id"]: r for r in batch}
            reusable = []
            for i, identifier in enumerate(saved["ids"]):
                documents = saved.get("documents")
                embeddings = saved.get("embeddings")
                if documents is not None and embeddings is not None and documents[i] == bodies[identifier]["body"]:
                    vector = retrieval.validate_vectors([[float(value) for value in embeddings[i]]], 1)[0]
                    reusable.append((bodies[identifier], vector))
            if reusable:
                target.upsert(ids=[r[0]["id"] for r in reusable], embeddings=[r[1] for r in reusable],
                    documents=[r[0]["body"] for r in reusable],
                    metadatas=[{"title": r[0]["title"], "chapter": r[0]["chapter"], "chunk_metadata": r[0].get("metadata", "{}")} for r in reusable])
        retrieval.index_vectors(rows, collection=target, progress=progress, batch_size=batch_size)
        covered = set()
        for start in range(0, len(rows), 128):
            progress(start, len(rows))
            covered.update(target.get(ids=[r["id"] for r in rows[start:start + 128]], include=[])["ids"])
        if covered != {r["id"] for r in rows} or not rows:
            raise RuntimeError("Incomplete vector coverage")
        sample = target.get(ids=[rows[0]["id"]], include=["embeddings"])["embeddings"]
        dimensions = len(sample[0])
        with connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if manifest(db, current_rows(db)) != fingerprint or retrieval.embedding_key() != key:
                raise SourceChanged()
            changed = db.execute("UPDATE knowledge_jobs SET status='completed',progress=?,total=?,heartbeat=?,error_code=NULL,updated_at=? WHERE id=? AND owner=? AND status='running'",
                                 (len(rows), len(rows), time.time(), now(), job["id"], job["owner"])).rowcount
            if not changed:
                raise RuntimeError("Index lease lost")
            db.execute("UPDATE index_builds SET status='ready',covered_count=?,dimensions=?,finished_at=? WHERE id=?",
                       (len(covered), dimensions, now(), build_id))
            db.execute("INSERT INTO knowledge_index_heads VALUES(?,?) ON CONFLICT(model_key) DO UPDATE SET build_id=excluded.build_id", (key, build_id))
    except Exception as exc:
        code = ("embedding_not_configured" if isinstance(exc, MissingEmbeddingConfiguration) else
                "source_changed" if isinstance(exc, SourceChanged) else "index_dependency_failed")
        with connection() as db:
            db.execute("UPDATE knowledge_jobs SET status=?,error_code=?,updated_at=? WHERE id=? AND owner=?",
                       ("stale" if isinstance(exc, SourceChanged) else "failed", code, now(), job["id"], job["owner"]))
            db.execute("UPDATE index_builds SET status=? WHERE id=? AND status='building'", ("failed", build_id))
    return True


class MissingEmbeddingConfiguration(RuntimeError):
    pass


class SourceChanged(RuntimeError):
    pass


async def worker(stop: asyncio.Event):
    # A worker only receives job IDs. It never borrows a request-scoped connection.
    while not stop.is_set():
        handled = await asyncio.to_thread(process_one)
        if not handled:
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except TimeoutError:
                pass


def index_state():
    from ..retrieval import embedding_key
    with connection() as db:
        rows = current_rows(db)
        fingerprint = manifest(db, rows)
        head = db.execute("SELECT b.* FROM index_builds b JOIN knowledge_index_heads h ON h.build_id=b.id WHERE h.model_key=?", (embedding_key(),)).fetchone()
    pending = one("SELECT id,status,progress,total,error_code,attempts FROM knowledge_jobs WHERE status IN ('queued','running') ORDER BY created_at LIMIT 1")
    last = one("SELECT id,status,progress,total,error_code,attempts FROM knowledge_jobs ORDER BY updated_at DESC LIMIT 1")
    state = ("building" if pending else "failed" if not head and last and last["status"] == "failed" else "missing" if not head else
             "ready" if head["manifest_sha256"] == fingerprint else "stale")
    return {"status": state, "bm25_ready": bool(rows), "corpus_count": len(rows),
            "manifest_sha256": fingerprint, "active_build": dict(head) if head else None, "pending_job": pending,
            "last_job": last}
