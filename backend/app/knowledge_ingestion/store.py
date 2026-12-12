"""SQLite catalog, immutable revisions, and many-to-many citation provenance."""
from __future__ import annotations

import hashlib
import json

from ..db import now

PIPELINE_VERSION = "structural-v2"


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def init_schema(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS knowledge_sources (
      id TEXT PRIMARY KEY, external_key TEXT UNIQUE NOT NULL, source_type TEXT NOT NULL,
      title TEXT NOT NULL, locator TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL DEFAULT 'public',
      status TEXT NOT NULL DEFAULT 'active', active_revision_id TEXT, created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS knowledge_revisions (
      id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
      content_sha256 TEXT NOT NULL, pipeline_version TEXT NOT NULL, verification_status TEXT NOT NULL,
      created_at TEXT NOT NULL, UNIQUE(source_id,content_sha256,pipeline_version)
    );
    CREATE TABLE IF NOT EXISTS chunk_sources (
      chunk_id TEXT NOT NULL REFERENCES corpus(id) ON DELETE CASCADE,
      revision_id TEXT NOT NULL REFERENCES knowledge_revisions(id), locator TEXT NOT NULL,
      metadata TEXT NOT NULL DEFAULT '{}', PRIMARY KEY(chunk_id,revision_id,locator)
    );
    CREATE INDEX IF NOT EXISTS chunk_sources_revision ON chunk_sources(revision_id);
    CREATE TABLE IF NOT EXISTS index_builds (
      id TEXT PRIMARY KEY, model_key TEXT NOT NULL, manifest_sha256 TEXT NOT NULL,
      collection_name TEXT NOT NULL, status TEXT NOT NULL, expected_count INTEGER NOT NULL,
      covered_count INTEGER NOT NULL DEFAULT 0, dimensions INTEGER,
      created_at TEXT NOT NULL, finished_at TEXT
    );
    CREATE TABLE IF NOT EXISTS knowledge_jobs (
      id TEXT PRIMARY KEY, job_key TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
      source_id TEXT REFERENCES knowledge_sources(id), revision_id TEXT,
      status TEXT NOT NULL, progress INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
      attempts INTEGER NOT NULL DEFAULT 0, heartbeat REAL, owner TEXT, error_code TEXT,
      build_id TEXT REFERENCES index_builds(id), created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS knowledge_jobs_queue ON knowledge_jobs(status,created_at);
    CREATE TABLE IF NOT EXISTS knowledge_index_heads (
      model_key TEXT PRIMARY KEY, build_id TEXT NOT NULL REFERENCES index_builds(id)
    );
    """)
    additions = {
        "knowledge_sources": {"desired_revision_id": "TEXT"},
        "index_builds": {"source_manifest_json": "TEXT NOT NULL DEFAULT '[]'", "base_build_id": "TEXT",
                         "approval_hash": "TEXT", "validation_json": "TEXT NOT NULL DEFAULT '{}'", "embedding_config_json": "TEXT NOT NULL DEFAULT '{}'"},
        "knowledge_jobs": {"target_manifest_sha256": "TEXT", "target_model_key": "TEXT"},
    }
    for table, fields in additions.items():
        columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        for name, definition in fields.items():
            if name not in columns:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    db.executescript("""
      CREATE TABLE IF NOT EXISTS knowledge_revision_originals(
        revision_id TEXT PRIMARY KEY REFERENCES knowledge_revisions(id) ON DELETE CASCADE,
        original_text TEXT NOT NULL, content_sha256 TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS knowledge_index_publications(
        id INTEGER PRIMARY KEY AUTOINCREMENT, build_id TEXT NOT NULL REFERENCES index_builds(id),
        previous_build_id TEXT, approval_hash TEXT NOT NULL, actor_id TEXT, action TEXT NOT NULL, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS knowledge_index_checks(
        id INTEGER PRIMARY KEY AUTOINCREMENT, build_id TEXT NOT NULL REFERENCES index_builds(id),
        report_json TEXT NOT NULL, compensation_job_id TEXT, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS knowledge_index_vectors(
        build_id TEXT NOT NULL REFERENCES index_builds(id), chunk_id TEXT NOT NULL,
        body_sha256 TEXT NOT NULL, embedding_sha256 TEXT NOT NULL, dimensions INTEGER NOT NULL,
        PRIMARY KEY(build_id,chunk_id));
      CREATE TABLE IF NOT EXISTS knowledge_active_index(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), build_id TEXT NOT NULL REFERENCES index_builds(id));
    """)
    from .records import init_schema as init_records
    init_records(db)


def register_revision(db, *, external_key, title, source_type, content_hash, locator="", verification="legacy_unreviewed"):
    from .policy import require_public_source
    require_public_source(source_type)
    source_id = digest([source_type, external_key])
    revision_id = digest([source_id, content_hash, PIPELINE_VERSION])
    db.execute("INSERT OR IGNORE INTO knowledge_sources(id,external_key,source_type,title,locator,created_at) VALUES(?,?,?,?,?,?)",
               (source_id, external_key, source_type, title, locator, now()))
    existing = db.execute("SELECT id,source_type FROM knowledge_sources WHERE external_key=?", (external_key,)).fetchone()
    if existing["id"] != source_id or existing["source_type"] != source_type:
        raise ValueError("Source identity cannot change its type")
    db.execute("INSERT OR IGNORE INTO knowledge_revisions(id,source_id,content_sha256,pipeline_version,verification_status,created_at) VALUES(?,?,?,?,?,?)",
               (revision_id, source_id, content_hash, PIPELINE_VERSION, verification, now()))
    return source_id, revision_id


def link_chunk(db, chunk_id, revision_id, metadata):
    locator = str(metadata.get("chapter") or metadata.get("category") or metadata.get("clause_number") or metadata.get("source_chunk_id") or "未标章节")
    db.execute("INSERT OR IGNORE INTO chunk_sources VALUES(?,?,?,?)",
               (chunk_id, revision_id, locator, json.dumps(metadata, ensure_ascii=False)))


def backfill_catalog(db):
    """Retain every existing ID, including user imports with unknown provenance."""
    titles = db.execute("SELECT DISTINCT title FROM corpus c WHERE NOT EXISTS (SELECT 1 FROM chunk_sources cs WHERE cs.chunk_id=c.id)").fetchall()
    for (title,) in titles:
        rows = db.execute("SELECT id,body,chapter,metadata FROM corpus WHERE title=? ORDER BY id", (title,)).fetchall()
        sid, rid = register_revision(db, external_key="legacy:" + title, title=title, source_type="public_document",
                                    content_hash=digest([(r["id"], r["body"]) for r in rows]))
        for row in rows:
            link_chunk(db, row["id"], rid, {**json.loads(row["metadata"]), "chapter": row["chapter"]})
        db.execute("UPDATE knowledge_sources SET active_revision_id=? WHERE id=?", (rid, sid))


def active_chunk_ids(db) -> set[str]:
    return {row[0] for row in db.execute("""SELECT DISTINCT cs.chunk_id FROM chunk_sources cs
        JOIN knowledge_revisions r ON r.id=cs.revision_id JOIN knowledge_sources s ON s.id=r.source_id
        WHERE s.status='active' AND s.scope='public' AND s.active_revision_id=r.id""")}


def current_rows(db):
    return [dict(row) for row in db.execute("""SELECT c.* FROM corpus c WHERE EXISTS (
        SELECT 1 FROM chunk_sources cs JOIN knowledge_revisions r ON r.id=cs.revision_id
        JOIN knowledge_sources s ON s.id=r.source_id WHERE cs.chunk_id=c.id
        AND s.status='active' AND s.scope='public' AND s.active_revision_id=r.id)
        OR NOT EXISTS (SELECT 1 FROM chunk_sources cs WHERE cs.chunk_id=c.id) ORDER BY c.id""")]


def desired_sources(db):
    return [dict(row) for row in db.execute("SELECT id,status,COALESCE(desired_revision_id,active_revision_id) AS revision_id FROM knowledge_sources ORDER BY id")]


def desired_rows(db):
    return [dict(row) for row in db.execute("""SELECT c.* FROM corpus c WHERE EXISTS (
        SELECT 1 FROM chunk_sources cs JOIN knowledge_revisions r ON r.id=cs.revision_id
        JOIN knowledge_sources s ON s.id=r.source_id WHERE cs.chunk_id=c.id
        AND s.status='active' AND s.scope='public' AND COALESCE(s.desired_revision_id,s.active_revision_id)=r.id)
        OR NOT EXISTS (SELECT 1 FROM chunk_sources cs WHERE cs.chunk_id=c.id) ORDER BY c.id""")]


def provenance(db, chunk_id):
    return [dict(row) for row in db.execute("""SELECT s.id AS source_id,s.title,s.source_type,r.id AS revision_id,
        r.verification_status,cs.locator FROM chunk_sources cs JOIN knowledge_revisions r ON r.id=cs.revision_id
        JOIN knowledge_sources s ON s.id=r.source_id WHERE cs.chunk_id=? AND s.status='active'
        AND s.active_revision_id=r.id AND s.scope='public' ORDER BY s.id,cs.locator""", (chunk_id,))]


def filter_active(rows):
    # Uncatalogued legacy/test rows remain readable during compatible migration.
    from ..db import connection
    if not rows:
        return rows
    with connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='chunk_sources'").fetchone():
            return rows
        linked = {r[0] for r in db.execute("SELECT DISTINCT chunk_id FROM chunk_sources")}
        active = active_chunk_ids(db)
    return [row for row in rows if row["id"] not in linked or row["id"] in active]


def provenance_map(ids):
    from ..db import connection
    wanted = set(ids)
    result = {identifier: [] for identifier in wanted}
    with connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='chunk_sources'").fetchone():
            return {}
        rows = db.execute("""SELECT cs.chunk_id,s.id AS source_id,s.title,s.source_type,r.id AS revision_id,
            r.verification_status,cs.locator FROM chunk_sources cs JOIN knowledge_revisions r ON r.id=cs.revision_id
            JOIN knowledge_sources s ON s.id=r.source_id WHERE s.status='active' AND s.active_revision_id=r.id
            AND s.scope='public' ORDER BY s.id,cs.locator""")
        for row in rows:
            if row["chunk_id"] in wanted:
                result[row["chunk_id"]].append({key: row[key] for key in row.keys() if key != "chunk_id"})
    return result
