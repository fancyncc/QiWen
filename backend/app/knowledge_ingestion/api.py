"""Permission-gated management APIs; ordinary uploads are never public intake."""
from contextlib import asynccontextmanager
import asyncio
import os

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..auth import current_user
from ..db import all_rows, one, connection
from . import service, jobs


@asynccontextmanager
async def lifespan(_app):
    stop = asyncio.Event()
    task = asyncio.create_task(jobs.worker(stop)) if os.getenv("QIWEN_KNOWLEDGE_WORKER", "true").lower() == "true" else None
    try:
        yield
    finally:
        stop.set()
        if task:
            await task


router = APIRouter(prefix="/api/knowledge", tags=["knowledge-management"], lifespan=lifespan)


def manager(user=Depends(current_user)):
    if not one("SELECT 1 FROM user_permissions WHERE user_id=? AND scope='knowledge:manage'", (user["id"],)):
        raise HTTPException(403, "需要知识管理权限")
    return user


def administrator(user=Depends(manager)):
    if not one("SELECT 1 FROM user_permissions WHERE user_id=? AND scope='knowledge:admin'", (user["id"],)):
        raise HTTPException(403, "需要索引发布管理员权限")
    return user


class SourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=2_000_000)
    external_key: str = Field(min_length=1, max_length=300)
    locator: str = Field(default="", max_length=500)
    source_type: str = Field(default="public_document", pattern="^(public_document|bundled_classic)$")
    book: str | None = Field(default=None, max_length=100)
    approved: bool = False


class SourceChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str | None = Field(default=None, pattern="^(active|disabled)$")
    revision_id: str | None = Field(default=None, max_length=64)


@router.post("/sources/preflight")
def preflight(body: SourceInput, _user=Depends(manager)):
    try:
        return service.preflight(body.text, body.title, book=body.book, source_type=body.source_type)
    except ValueError:
        raise HTTPException(400, "资料预检失败，请检查类型、长度、敏感内容和切片结构") from None


@router.post("/sources", status_code=202)
def create_source(body: SourceInput, _user=Depends(manager)):
    try:
        return service.ingest_text(body.text, body.title, external_key=body.external_key, locator=body.locator,
                                   book=body.book, source_type=body.source_type, approved=body.approved)
    except ValueError:
        raise HTTPException(400, "资料登记失败，请检查来源身份与预检结果") from None


@router.get("/sources")
def sources(_user=Depends(manager)):
    return {"sources": all_rows("SELECT * FROM knowledge_sources ORDER BY created_at DESC"),
            "revisions": all_rows("SELECT * FROM knowledge_revisions ORDER BY created_at DESC")}


@router.patch("/sources/{source_id}")
def update_source(source_id: str, body: SourceChange, _user=Depends(manager)):
    try:
        return service.change_source(source_id, status=body.status, revision_id=body.revision_id)
    except LookupError:
        raise HTTPException(404, "资料不存在") from None
    except ValueError:
        raise HTTPException(400, "只能发布或恢复已核验版本") from None


@router.post("/sources/{source_id}/reindex", status_code=202)
def reindex(source_id: str, _user=Depends(manager)):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        source = db.execute("SELECT * FROM knowledge_sources WHERE id=?", (source_id,)).fetchone()
        if not source:
            raise HTTPException(404, "资料不存在")
        job = service.enqueue_index(db, source_id=source_id, revision_id=source["active_revision_id"], force=True)
    return {"job_id": job, "status": one("SELECT status FROM knowledge_jobs WHERE id=?", (job,))["status"]}


@router.get("/jobs/{job_id}")
def job(job_id: str, _user=Depends(manager)):
    result = one("SELECT id,kind,source_id,revision_id,status,progress,total,attempts,error_code,build_id,created_at,updated_at FROM knowledge_jobs WHERE id=?", (job_id,))
    if not result:
        raise HTTPException(404, "任务不存在")
    return result


@router.get("/index-state")
def index_state(_user=Depends(manager)):
    return jobs.index_state()


from .records import RecordInput


@router.post("/records", status_code=201)
def structured_record(body: RecordInput, user=Depends(manager)):
    from .records import register
    try:
        return register(body, user["id"])
    except ValueError:
        raise HTTPException(422, "结构化字段必须绑定已核验版本、原文字符位置和对应Chunk，不得扩写无依据内容") from None


class IndexPublication(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approval_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_head: str | None


@router.post("/index-rebuild", status_code=202)
def rebuild(_user=Depends(manager)):
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        job_id = service.enqueue_index(db, full_rebuild=True, force=True)
    return {"job_id": job_id}


@router.post("/index-reconcile")
def reconcile_index(_user=Depends(manager)):
    try:
        return jobs.reconcile()
    except Exception:
        raise HTTPException(503, "索引对账依赖暂不可用，未修改当前发布索引") from None


@router.post("/index-builds/{build_id}/activate")
def activate_index(build_id: str, body: IndexPublication, user=Depends(administrator)):
    return publish_index(build_id, body, user)


@router.post("/index-builds/{build_id}/rollback")
def rollback_index(build_id: str, body: IndexPublication, user=Depends(administrator)):
    return publish_index(build_id, body, user, rollback=True)


def publish_index(build_id, body, user, *, rollback=False):
    try:
        return jobs.activate(build_id, body.approval_hash, body.expected_head, user["id"], rollback=rollback)
    except (ValueError, jobs.SourceChanged):
        raise HTTPException(409, "构建、来源、模型配置或当前索引已变化，请重新核验具体构建后发布") from None
