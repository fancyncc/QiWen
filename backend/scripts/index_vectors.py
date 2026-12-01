"""Build or resume the vector index for the bundled and imported corpus."""

from __future__ import annotations

import argparse
import json
import time

from app.config import API_BASE, API_KEY, RAG_MODE
from app.db import all_rows, init_db, connection, one
from app.retrieval import _collection
from app.knowledge_ingestion.service import enqueue_index
from app.knowledge_ingestion.jobs import process_one


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-size", type=int, default=32, help="Embedding inputs per request, 1 to 128")
    parser.add_argument("--prune-stale", action="store_true", help="Remove vector IDs absent from the current corpus, after indexing succeeds")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 128:
        parser.error("batch size must be between 1 and 128")
    if RAG_MODE != "hybrid":
        raise SystemExit("Set QIWEN_RAG_MODE=hybrid before indexing vectors.")
    if not API_BASE or not API_KEY:
        raise SystemExit("Configure the embedding-compatible API base and key first.")
    init_db()
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        job_id = enqueue_index(db, force=True)
    process_one(job_id, batch_size=args.batch_size)
    # If the service worker claimed this job first, observe its persisted outcome.
    deadline = time.monotonic() + 900
    job = one("SELECT status,progress,total,error_code FROM knowledge_jobs WHERE id=?", (job_id,))
    while job["status"] == "running" and time.monotonic() < deadline:
        time.sleep(1)
        job = one("SELECT status,progress,total,error_code FROM knowledge_jobs WHERE id=?", (job_id,))
    print(json.dumps({"job_id": job_id, **job}, ensure_ascii=False), flush=True)
    if job["status"] != "completed":
        return 1
    removed = 0
    if args.prune_stale:
        from app.knowledge_ingestion.store import current_rows
        with connection() as db:
            current_ids = {row["id"] for row in current_rows(db)}
        collection = _collection()
        stale = sorted(set(collection.get(include=[])["ids"]) - current_ids)
        for start in range(0, len(stale), 128):
            collection.delete(ids=stale[start:start + 128])
        removed = len(stale)
    print(f"Published vector coverage: {job['progress']}/{job['total']}; stale vectors removed: {removed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
