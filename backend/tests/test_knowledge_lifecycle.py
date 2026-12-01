from concurrent.futures import ThreadPoolExecutor
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import db, retrieval, classics, model
from app.knowledge_ingestion import service, jobs, store
from app.knowledge_ingestion.policy import policy_for

TEXT_A = "桂枝汤是古籍方剂知识示例，资料原文需要保留准确出处。"
TEXT_B = "酸枣仁汤是另一条古籍方剂知识示例，修订版本应分别保存。"


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "catalog.sqlite3")
    monkeypatch.setenv("QIWEN_KNOWLEDGE_WORKER", "false")
    db.init_db()
    with db.connection() as conn:
        conn.execute("DELETE FROM corpus")
        conn.execute("DELETE FROM knowledge_revisions")
        conn.execute("DELETE FROM knowledge_sources")
    return tmp_path


def ingest(text=TEXT_A, key="test:source", approved=True, title="测试公开资料"):
    return service.ingest_text(text, title, external_key=key, approved=approved)


def bodies():
    with db.connection() as conn:
        return [row["body"] for row in store.current_rows(conn)]


def test_unknown_and_patient_sources_are_not_public_rag(catalog):
    assert policy_for("new_unknown").route == "denied"
    for kind in ("attachment", "patient_fact", "chat", "candidate", "new_unknown"):
        with pytest.raises(ValueError):
            service.preflight(TEXT_A, "测试资料", source_type=kind)


def test_preflight_rejects_secret_material_before_catalog_or_embedding(catalog):
    with pytest.raises(ValueError, match="Sensitive"):
        service.preflight("公开文档误含凭据 api_key=" + "a" * 30, "测试资料")
    assert not db.all_rows("SELECT * FROM knowledge_sources")


def test_concurrent_registration_is_idempotent_and_does_not_embed(catalog, monkeypatch):
    monkeypatch.setattr(retrieval, "_embed", lambda _: pytest.fail("Registration must not embed"))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: ingest(), range(8)))
    assert len({r["revision_id"] for r in results}) == 1
    assert len(db.all_rows("SELECT * FROM knowledge_sources")) == 1
    assert len(db.all_rows("SELECT * FROM corpus")) == 1
    assert len(db.all_rows("SELECT * FROM knowledge_jobs")) == 1


def test_draft_is_not_retrieved_and_cannot_be_restored_as_verified(catalog):
    draft = ingest(approved=False)
    assert TEXT_A not in bodies() and draft["job_id"] is None
    with pytest.raises(ValueError):
        service.change_source(draft["source_id"], revision_id=draft["revision_id"])
    approved = ingest()
    assert approved["revision_id"] == draft["revision_id"] and TEXT_A in bodies()


def test_duplicate_body_preserves_multiple_sources_and_disabling_one_keeps_other(catalog):
    a, b = ingest(), ingest(key="test:second", title="另一份资料")
    assert b["added_chunks"] == 0
    chunk = db.one("SELECT id FROM corpus")
    with db.connection() as conn:
        assert len(store.provenance(conn, chunk["id"])) == 2
    service.change_source(a["source_id"], status="disabled")
    assert TEXT_A in bodies()
    service.change_source(b["source_id"], status="disabled")
    assert TEXT_A not in bodies()


def test_revision_update_and_restore_keep_old_ids(catalog):
    a = ingest()
    original = db.one("SELECT id FROM corpus")["id"]
    b = ingest(TEXT_B)
    assert a["revision_id"] != b["revision_id"] and TEXT_A not in bodies()
    service.change_source(a["source_id"], revision_id=a["revision_id"])
    assert TEXT_A in bodies() and TEXT_B not in bodies()
    assert db.one("SELECT id FROM corpus WHERE body=?", (TEXT_A,))["id"] == original


class Collection:
    def __init__(self):
        self.rows = {}

    def get(self, ids=None, include=None):
        keys = [key for key in (ids if ids is not None else self.rows) if key in self.rows]
        return {"ids": keys, "embeddings": [self.rows[key][0] for key in keys], "documents": [self.rows[key][2] for key in keys]}

    def update(self, ids, metadatas):
        for key, meta in zip(ids, metadatas):
            self.rows[key] = (self.rows[key][0], meta, self.rows[key][2])

    def upsert(self, ids, embeddings, documents, metadatas):
        self.rows.update({key: (vector, meta, text) for key, vector, meta, text in zip(ids, embeddings, metadatas, documents)})


@pytest.fixture
def vectors(catalog, monkeypatch):
    collections = {}
    monkeypatch.setattr(retrieval, "RAG_MODE", "hybrid")
    monkeypatch.setattr(retrieval, "embedding_configured", lambda: True)
    monkeypatch.setattr(retrieval, "named_collection", lambda name: collections.setdefault(name, Collection()))
    monkeypatch.setattr(retrieval, "_embed", lambda texts: [[1., 0.] for _ in texts])
    return collections


def test_build_publishes_only_complete_generation_and_failed_rebuild_keeps_head(vectors, monkeypatch):
    first = ingest()
    assert jobs.process_one(first["job_id"])
    assert jobs.index_state()["status"] == "ready"
    head = db.one("SELECT build_id FROM knowledge_index_heads")["build_id"]
    second = ingest(TEXT_B)
    monkeypatch.setattr(retrieval, "_embed", lambda _: (_ for _ in ()).throw(RuntimeError("do not expose upstream")))
    jobs.process_one(second["job_id"])
    failed = db.one("SELECT * FROM knowledge_jobs WHERE id=?", (second["job_id"],))
    assert failed["status"] == "failed" and failed["error_code"] == "index_dependency_failed"
    assert db.one("SELECT build_id FROM knowledge_index_heads")["build_id"] == head
    assert jobs.index_state()["status"] == "stale"
    assert "upstream" not in json.dumps(failed)


def test_obsolete_job_does_not_publish_newer_sources(vectors):
    a = ingest()
    ingest(TEXT_B)
    jobs.process_one(a["job_id"])
    assert db.one("SELECT status FROM knowledge_jobs WHERE id=?", (a["job_id"],))["status"] == "stale"
    assert not db.one("SELECT * FROM knowledge_index_heads")


def test_restoring_revision_reuses_completed_generation_without_embedding(vectors, monkeypatch):
    a = ingest()
    jobs.process_one(a["job_id"])
    old_head = db.one("SELECT build_id FROM knowledge_index_heads")["build_id"]
    b = ingest(TEXT_B)
    jobs.process_one(b["job_id"])
    restored = service.change_source(a["source_id"], revision_id=a["revision_id"])
    assert db.one("SELECT status FROM knowledge_jobs WHERE id=?", (restored["job_id"],))["status"] == "queued"
    monkeypatch.setattr(retrieval, "_embed", lambda _: pytest.fail("Restored generation should be reused"))
    jobs.process_one(restored["job_id"])
    assert db.one("SELECT build_id FROM knowledge_index_heads")["build_id"] == old_head


def test_new_generation_copies_unchanged_vectors_instead_of_embedding(vectors, monkeypatch):
    a = ingest()
    jobs.process_one(a["job_id"])
    b = ingest(key="test:another-origin", title="重复正文的其他来源")
    monkeypatch.setattr(retrieval, "_embed", lambda _: pytest.fail("Unchanged content should reuse vectors"))
    jobs.process_one(b["job_id"])
    assert jobs.index_state()["status"] == "ready"


def test_repeated_published_registration_reports_actual_readiness(vectors):
    a = ingest()
    jobs.process_one(a["job_id"])
    repeated = ingest(approved=False)
    assert repeated["bm25_ready"] and repeated["vector_status"] == "completed"
    assert repeated["job_id"] == a["job_id"]


def test_interrupted_lease_is_reclaimed_and_partial_vectors_resume(vectors, monkeypatch):
    a = ingest(TEXT_A + "\n\n" + TEXT_B)
    job = jobs.claim_job(a["job_id"])
    assert job and jobs.claim_job(a["job_id"]) is None
    with db.connection() as conn:
        conn.execute("UPDATE knowledge_jobs SET heartbeat=? WHERE id=?", (time.time() - 130, job["id"]))
    calls = []
    def fail_second(texts):
        calls.append(texts)
        if len(calls) == 2:
            raise RuntimeError("temporary")
        return [[1., 0.] for _ in texts]
    monkeypatch.setattr(retrieval, "_embed", fail_second)
    jobs.process_one(a["job_id"], batch_size=1)
    assert len(calls) == 2
    with db.connection() as conn:
        service.enqueue_index(conn, force=True)
    calls.clear()
    monkeypatch.setattr(retrieval, "_embed", lambda texts: calls.append(texts) or [[1., 0.] for _ in texts])
    jobs.process_one(a["job_id"], batch_size=1)
    assert len(calls) == 1 and jobs.index_state()["status"] == "ready"


def test_vector_filter_is_applied_before_top_k(catalog, monkeypatch):
    ingest()
    target = db.one("SELECT * FROM corpus")
    captured = {}
    class Filtered:
        def count(self): return 100
        def query(self, **kwargs):
            captured.update(kwargs)
            return {"ids": [[target["id"]]], "distances": [[0.1]]}
    monkeypatch.setattr(retrieval, "RAG_MODE", "hybrid")
    monkeypatch.setattr(retrieval, "_collection", Filtered)
    monkeypatch.setattr(retrieval, "_embed", lambda _: [[1., 0.]])
    rows, trace = retrieval.retrieve_candidates({"keyword_query": "桂枝汤", "semantic_query": "桂枝汤", "source_hints": ["测试公开"]})
    assert captured["where"] == {"title": {"$in": ["测试公开资料"]}}
    assert captured["ids"] == [target["id"]]
    assert rows and trace["vector_status"] == "success"


def test_final_gate_rejects_disabled_or_changed_revision(catalog):
    from app.evidence_gate import verify_evidence
    from types import SimpleNamespace
    a = ingest()
    row = db.one("SELECT * FROM corpus")
    with db.connection() as conn:
        row["retrieval"] = {"source_revisions": store.provenance(conn, row["id"])}
        verify_evidence(conn, {"docs": [row]}, SimpleNamespace())
    service.change_source(a["source_id"], status="disabled")
    with db.connection() as conn, pytest.raises(RuntimeError):
        verify_evidence(conn, {"docs": [row]}, SimpleNamespace())


def test_importing_draft_does_not_stale_published_index(vectors):
    a = ingest()
    jobs.process_one(a["job_id"])
    ingest(TEXT_B, key="test:draft", approved=False)
    assert jobs.index_state()["status"] == "ready"


def test_management_routes_require_explicit_permission(catalog):
    from app.main import app
    from app.auth import make_token
    with TestClient(app) as client:
        registered = client.post("/api/register", json={"username": "catalog_manager", "password": "test-password-2026"})
        assert registered.status_code == 201
        user = db.one("SELECT id FROM users WHERE username='catalog_manager'")
        headers = {"Authorization": "Bearer " + make_token(user["id"])}
        assert client.get("/api/knowledge/index-state", headers=headers).status_code == 403
        with db.connection() as conn:
            conn.execute("INSERT INTO user_permissions VALUES(?,'knowledge:manage')", (user["id"],))
        payload = {"text": TEXT_A, "title": "管理资料", "external_key": "admin:test"}
        assert client.post("/api/knowledge/sources/preflight", json=payload, headers=headers).status_code == 200
        result = client.post("/api/knowledge/sources", json=payload, headers=headers)
        assert result.status_code == 202 and result.json()["vector_status"] == "not_requested"
        assert client.get("/api/knowledge/index-state").status_code == 401
