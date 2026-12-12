"""Database-backed single-process worker, leases, resume and generation publish."""
from __future__ import annotations

import asyncio
import json
import os
import time
from uuid import uuid4

from ..db import connection, now, one, all_rows
from .store import digest, current_rows, desired_rows, desired_sources

LEASE_SECONDS = 120


def manifest(db, rows, *, desired=False):
    sources = [(r["id"], r["status"], r["revision_id"]) for r in desired_sources(db) if r["revision_id"]] if desired else [tuple(r) for r in db.execute("SELECT id,status,active_revision_id FROM knowledge_sources WHERE active_revision_id IS NOT NULL ORDER BY id")]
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
            rows = desired_rows(db)
            fingerprint = manifest(db, rows, desired=True)
            key = retrieval.embedding_key()
            stale = (job.get("target_manifest_sha256") != fingerprint or job.get("target_model_key") != key) if job.get("target_manifest_sha256") else digest([key, fingerprint, job["kind"]]) != job["job_key"]
            if stale:
                raise SourceChanged()
            collection_name = "classics_build_" + job["job_key"][:32]
            db.execute("INSERT OR IGNORE INTO index_builds(id,model_key,manifest_sha256,collection_name,status,expected_count,created_at) VALUES(?,?,?,?,'building',?,?)",
                       (build_id, key, fingerprint, collection_name, len(rows), now()))
            db.execute("UPDATE index_builds SET status='building' WHERE id=? AND status!='ready'", (build_id,))
            active = retrieval.active_build(db)
            head = (active["id"],) if active else None
            db.execute("UPDATE index_builds SET base_build_id=?,source_manifest_json=?,embedding_config_json=? WHERE id=? AND status!='ready'",
                       (head[0] if head else None, json.dumps(desired_sources(db)), json.dumps(retrieval.embedding_config()), build_id))
            db.execute("UPDATE knowledge_jobs SET build_id=? WHERE id=?", (build_id, job["id"]))
        target = retrieval.named_collection(collection_name)
        existing = one("SELECT * FROM index_builds WHERE id=? AND status='ready'", (build_id,))
        if existing:
            # Restoring an already published generation never writes its vector
            # collection. Validate it, then switch only the SQLite pointer.
            known = {r["chunk_id"]: r for r in all_rows("SELECT * FROM knowledge_index_vectors WHERE build_id=?", (build_id,))}
            if set(target.get(include=[])["ids"]) != {r["id"] for r in rows}:
                raise ValueError("Published vector generation is incomplete")
            for start in range(0, len(rows), 128):
                batch = rows[start:start+128]
                saved = target.get(ids=[r["id"] for r in batch], include=["embeddings", "documents"])
                expected = {r["id"]: r["body"] for r in batch}
                vectors = retrieval.validate_vectors([list(v) for v in saved["embeddings"]], len(saved["ids"]))
                if any(saved["documents"][i] != expected[identifier] or identifier not in known
                       or digest(vectors[i]) != known[identifier]["embedding_sha256"] for i, identifier in enumerate(saved["ids"])):
                    raise ValueError("Published vector generation changed")
            with connection() as db:
                db.execute("BEGIN IMMEDIATE")
                _publish(db, build_id, existing["approval_hash"], head[0] if head else None, actor_id=None)
                changed = db.execute("UPDATE knowledge_jobs SET status='completed',error_code=NULL,progress=?,updated_at=? WHERE id=? AND owner=? AND status='running'",
                                     (len(rows), now(), job["id"], job["owner"])).rowcount
                if not changed:
                    raise RuntimeError("Index lease lost")
            return True
        previous = retrieval._collection()
        with connection() as db:
            known_hashes = {r["chunk_id"]: r["embedding_sha256"] for r in db.execute("SELECT v.* FROM knowledge_index_vectors v JOIN knowledge_index_heads h ON h.build_id=v.build_id WHERE h.model_key=?", (key,))}
        expected_ids = {r["id"] for r in rows}
        present_ids = set(target.get(include=[])["ids"])
        orphan_ids = present_ids - expected_ids
        if orphan_ids:
            target.delete(ids=sorted(orphan_ids))
        # A resumed partial generation may contain an acknowledged ID whose
        # content is corrupt. Repair only this unpublished target generation.
        for start in range(0, len(rows), 128):
            batch = rows[start:start+128]
            saved = target.get(ids=[r["id"] for r in batch], include=["embeddings", "documents"])
            bodies = {r["id"]: r["body"] for r in batch}
            broken = []
            for i, identifier in enumerate(saved["ids"]):
                try:
                    retrieval.validate_vectors([list(saved["embeddings"][i])], 1)
                    if saved["documents"][i] != bodies[identifier]:
                        broken.append(identifier)
                except (ValueError, TypeError, IndexError):
                    broken.append(identifier)
            if broken:
                target.delete(ids=broken)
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
                if (documents is not None and embeddings is not None and documents[i] == bodies[identifier]["body"]
                        and (identifier not in known_hashes or digest([float(value) for value in embeddings[i]]) == known_hashes[identifier])):
                    vector = retrieval.validate_vectors([[float(value) for value in embeddings[i]]], 1)[0]
                    reusable.append((bodies[identifier], vector))
            if reusable:
                target.upsert(ids=[r[0]["id"] for r in reusable], embeddings=[r[1] for r in reusable],
                    documents=[r[0]["body"] for r in reusable],
                    metadatas=[{"title": r[0]["title"], "chapter": r[0]["chapter"], "chunk_metadata": r[0].get("metadata", "{}")} for r in reusable])
        retrieval.index_vectors(rows, collection=target, progress=progress, batch_size=batch_size)
        covered = set()
        dimensions = None
        vector_manifest = []
        for start in range(0, len(rows), 128):
            progress(start, len(rows))
            batch = rows[start:start + 128]
            saved = target.get(ids=[r["id"] for r in batch], include=["embeddings", "documents"])
            expected = {r["id"]: r["body"] for r in batch}
            if saved["ids"]:
                vectors = retrieval.validate_vectors([list(v) for v in saved["embeddings"]], len(saved["ids"]))
                if dimensions is not None and len(vectors[0]) != dimensions:
                    raise ValueError("Mixed vector dimensions")
                dimensions = len(vectors[0])
                if any(saved["documents"][i] != expected[key] for i, key in enumerate(saved["ids"])):
                    raise ValueError("Vector content mismatch")
                vector_manifest.extend((identifier, digest(expected[identifier]), digest(vectors[i]), len(vectors[i])) for i, identifier in enumerate(saved["ids"]))
            covered.update(saved["ids"])
        if covered != {r["id"] for r in rows} or not rows:
            raise RuntimeError("Incomplete vector coverage")
        with connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if manifest(db, desired_rows(db), desired=True) != fingerprint or retrieval.embedding_key() != key:
                raise SourceChanged()
            changed = db.execute("UPDATE knowledge_jobs SET status='completed',progress=?,total=?,heartbeat=?,error_code=NULL,updated_at=? WHERE id=? AND owner=? AND status='running'",
                                 (len(rows), len(rows), time.time(), now(), job["id"], job["owner"])).rowcount
            if not changed:
                raise RuntimeError("Index lease lost")
            validation = {"coverage_complete": True, "content_verified": True, "dimensions": dimensions, "count": len(covered),
                          "id_set_hash": digest(sorted(covered)), "vector_manifest_hash": digest(sorted(vector_manifest)), "evaluation_mode": "deterministic_engineering"}
            db.executemany("INSERT OR REPLACE INTO knowledge_index_vectors VALUES(?,?,?,?,?)", [(build_id, *item) for item in vector_manifest])
            build = dict(db.execute("SELECT * FROM index_builds WHERE id=?", (build_id,)).fetchone())
            config = json.loads(build["embedding_config_json"])
            config["vector_dimensions"] = dimensions
            requires_approval = job["kind"] == "rebuild" or bool(active and active["model_key"] != key)
            approval = digest({"build_id": build_id, "model_key": key, "manifest": fingerprint,
                               "collection": collection_name, "base_build_id": build["base_build_id"], "embedding_config": config, "validation": validation})
            db.execute("UPDATE index_builds SET status=?,covered_count=?,dimensions=?,validation_json=?,approval_hash=?,embedding_config_json=?,finished_at=? WHERE id=?",
                       ("awaiting_approval" if requires_approval else "ready", len(covered), dimensions, json.dumps(validation), approval, json.dumps(config), now(), build_id))
            if not requires_approval:
                _publish(db, build_id, approval, build["base_build_id"], actor_id=None)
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


def _publish(db, build_id, approval_hash, expected_head, *, actor_id, rollback=False):
    from ..retrieval import embedding_key, embedding_config, active_build
    build = db.execute("SELECT * FROM index_builds WHERE id=?", (build_id,)).fetchone()
    if not build or build["status"] not in {"ready", "awaiting_approval"} or build["approval_hash"] != approval_hash:
        raise ValueError("Build approval is missing or changed")
    config = json.loads(build["embedding_config_json"])
    if build["model_key"] != embedding_key() and (not rollback or config.get("endpoint_fingerprint") != embedding_config()["endpoint_fingerprint"]):
        raise ValueError("Embedding configuration does not match this build")
    head = active_build(db)
    actual_head = head["id"] if head else None
    if actual_head != expected_head:
        raise SourceChanged("Index head changed before publication")
    if not rollback and manifest(db, desired_rows(db), desired=True) != build["manifest_sha256"]:
        raise SourceChanged("Sources changed before publication")
    sources = json.loads(build["source_manifest_json"])
    if rollback:
        # Sources added after the selected generation must not leak through BM25.
        db.execute("UPDATE knowledge_sources SET status='disabled'")
    for source in sources:
        db.execute("UPDATE knowledge_sources SET active_revision_id=?,desired_revision_id=?,status=? WHERE id=?",
                   (source["revision_id"], source["revision_id"], source["status"], source["id"]))
    db.execute("UPDATE index_builds SET status='ready' WHERE id=?", (build_id,))
    db.execute("INSERT INTO knowledge_index_heads VALUES(?,?) ON CONFLICT(model_key) DO UPDATE SET build_id=excluded.build_id", (build["model_key"], build_id))
    db.execute("INSERT INTO knowledge_active_index VALUES(1,?) ON CONFLICT(singleton) DO UPDATE SET build_id=excluded.build_id", (build_id,))
    db.execute("INSERT INTO knowledge_index_publications(build_id,previous_build_id,approval_hash,actor_id,action,created_at) VALUES(?,?,?,?,?,?)",
               (build_id, actual_head, approval_hash, actor_id, "rollback" if rollback else "activate", now()))


def activate(build_id, approval_hash, expected_head, actor_id, *, rollback=False):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _publish(db, build_id, approval_hash, expected_head, actor_id=actor_id, rollback=rollback)
    return {"build_id": build_id, "status": "ready", "action": "rollback" if rollback else "activate"}


def reconcile(*, compensate=True):
    from .. import retrieval
    if retrieval.RAG_MODE != "hybrid" or not retrieval.embedding_configured():
        return {"status": "not_configured"}
    with connection() as db:
        build = retrieval.active_build(db)
        rows = current_rows(db)
        expected_manifest = manifest(db, rows)
    if not build:
        return {"status": "missing_index"}
    if build["manifest_sha256"] != expected_manifest:
        return {"status": "source_changed", "build_id": build["id"]}
    collection = retrieval.named_collection(build["collection_name"])
    with connection() as db:
        known_hashes = {r["chunk_id"]: r["embedding_sha256"] for r in db.execute("SELECT * FROM knowledge_index_vectors WHERE build_id=?", (build["id"],))}
    expected = {r["id"]: r["body"] for r in rows}
    actual = set(collection.get(include=[])["ids"])
    bad = []
    for start in range(0, len(rows), 128):
        saved = collection.get(ids=[r["id"] for r in rows[start:start+128]], include=["embeddings", "documents"])
        for index, key in enumerate(saved["ids"]):
            try:
                vectors = retrieval.validate_vectors([list(saved["embeddings"][index])], 1)
                if (saved["documents"][index] != expected[key] or len(vectors[0]) != build["dimensions"]
                        or key in known_hashes and digest(vectors[0]) != known_hashes[key]):
                    bad.append(key)
            except (ValueError, TypeError, IndexError):
                bad.append(key)
    report = {"status": "inconsistent" if set(expected)-actual or actual-set(expected) or bad else "consistent", "build_id": build["id"],
              "missing_ids": sorted(set(expected)-actual), "orphan_ids": sorted(actual-set(expected)), "mismatched_ids": bad}
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        head = retrieval.active_build(db)
        if not head or head["id"] != build["id"] or manifest(db, current_rows(db)) != expected_manifest:
            return {"status": "superseded"}
        job_id = None
        if report["status"] == "inconsistent" and compensate:
            from .service import enqueue_index
            # Serving generations remain immutable. Repair creates a fresh
            # candidate and follows the full-rebuild approval boundary.
            job_id = enqueue_index(db, full_rebuild=True, force=True)
        db.execute("INSERT INTO knowledge_index_checks(build_id,report_json,compensation_job_id,created_at) VALUES(?,?,?,?)",
                   (build["id"], json.dumps(report), job_id, now()))
    return {**report, "compensation_job_id": job_id}


async def worker(stop: asyncio.Event):
    # A worker only receives job IDs. It never borrows a request-scoped connection.
    next_check = time.monotonic()
    while not stop.is_set():
        handled = await asyncio.to_thread(process_one)
        if time.monotonic() >= next_check:
            try:
                await asyncio.to_thread(reconcile)
            except Exception:
                pass  # Failed checks retry at the next interval; never publish on an error.
            next_check = time.monotonic() + max(60, int(os.getenv("QIWEN_INDEX_RECONCILE_SECONDS", "3600")))
        if not handled:
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except TimeoutError:
                pass


def index_state():
    from ..retrieval import embedding_key, active_build
    with connection() as db:
        rows = current_rows(db)
        fingerprint = manifest(db, desired_rows(db), desired=True)
        head = active_build(db)
    pending = one("SELECT id,status,progress,total,error_code,attempts FROM knowledge_jobs WHERE status IN ('queued','running') ORDER BY created_at LIMIT 1")
    last = one("SELECT id,status,progress,total,error_code,attempts FROM knowledge_jobs ORDER BY updated_at DESC LIMIT 1")
    state = ("building" if pending else "failed" if not head and last and last["status"] == "failed" else "missing" if not head else
             "model_change_pending" if head["model_key"] != embedding_key() else "ready" if head["manifest_sha256"] == fingerprint else "stale")
    approvals = all_rows("SELECT id,model_key,manifest_sha256,base_build_id,approval_hash,validation_json FROM index_builds WHERE status='awaiting_approval'")
    return {"status": state, "bm25_ready": bool(rows), "corpus_count": len(rows), "awaiting_approval": approvals,
            "manifest_sha256": fingerprint, "active_build": dict(head) if head else None, "pending_job": pending,
            "last_job": last}
