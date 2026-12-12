import json
from types import SimpleNamespace

import pytest

from app import db, model
from app.attachment_evidence import (SearchAttachmentsArgs, ReadAttachmentArgs, AttachmentAccessDenied,
    search_current_attachments, read_attachment_excerpt, verify_attachment_evidence)


@pytest.fixture
def attached(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "attachments.sqlite3")
    db.init_db()
    with db.connection() as conn:
        for uid in ("a", "b"):
            conn.execute("INSERT INTO users VALUES(?,?,?,?)", (uid, uid, "unused", "now"))
            conn.execute("INSERT INTO threads VALUES(?,?,?,?,?,?)", (uid, uid, "测试", "fixed", "now", "now"))
        for fid, uid, body in (("selected", "a", "无关内容。" * 1500 + "\n末尾记录：桂枝汤相关出处。"),
                               ("unselected", "a", "桂枝汤未选择资料。"), ("foreign", "b", "桂枝汤他人资料。")):
            conn.execute("INSERT INTO uploads(id,user_id,original_name,storage_name,media_type,extracted_text,created_at,thread_id) VALUES(?,?,?,?,?,?,?,?)", (fid, uid, fid + ".txt", fid, "text/plain", body, "now", uid))
        conn.execute("INSERT INTO chat_runs(id,thread_id,user_id,status,created_at,updated_at,source_files) VALUES('run','a','a','running','now','now',?)", (json.dumps(["selected"]),))
    return {"user_id": "a", "thread_id": "a", "run_id": "run"}


def test_tail_search_returns_exact_quote_and_locator(attached):
    result = search_current_attachments(attached, SearchAttachmentsArgs(query="桂枝汤"))
    row = result["documents"][0]
    assert row["source_id"] == "selected" and row["locator"]["paragraph"] == 2
    assert row["quote"] == "末尾记录：桂枝汤相关出处。"
    assert read_attachment_excerpt(attached, ReadAttachmentArgs(evidence_id=row["id"]))["documents"] == [row]
    assert row["verification_status"] == "unconfirmed_attachment"


def test_unselected_foreign_and_other_run_excerpts_are_denied(attached):
    from app.attachment_evidence import segments
    for fid in ("unselected", "foreign"):
        upload = db.one("SELECT id,original_name,extracted_text FROM uploads WHERE id=?", (fid,))
        with pytest.raises(AttachmentAccessDenied):
            read_attachment_excerpt(attached, ReadAttachmentArgs(evidence_id=next(segments(upload))["id"]))
    assert search_current_attachments({**attached, "run_id": "different"}, SearchAttachmentsArgs(query="桂枝汤"))["status"] == "no_match"
    assert search_current_attachments({**attached, "user_id": "b"}, SearchAttachmentsArgs(query="桂枝汤"))["documents"] == []


def test_attachment_delete_or_edit_blocks_commit(attached):
    context = model.InvocationContext()
    token = model.invocation.set(context)
    try:
        rows = search_current_attachments(attached, SearchAttachmentsArgs(query="桂枝汤"))["documents"]
    finally:
        model.invocation.reset(token)
    assert len(context.attachment_evidence) == 1
    with db.connection() as conn:
        verify_attachment_evidence(conn, attached, rows)
        conn.execute("UPDATE uploads SET extracted_text='已修改' WHERE id='selected'")
        with pytest.raises(RuntimeError):
            verify_attachment_evidence(conn, attached, rows)
