"""ورود مجاز اطلاعات و مشاهده وضعیت بدون افشای متن پروفایل."""

import json
import re
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import ValidationError
from sqlalchemy import text
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartParser, MultiPartException

from app.core import sourcing
from app.core import linkedin_api
from app.core.candidate_merge import MergeRequest, merge, recheck
from app.core.talent_pools import transaction
from app.core.limiter import limiter
from app.routers.talent_pools import DB, Manager
from app.schemas.linkedin_import import Submission, ProfileInput

router = APIRouter(tags=["ورود پروفایل لینکدین"])
BASE = "/sourcing/import/linkedin/"
PDF_LIMIT = 5 * 1024 * 1024
JSON_LIMIT = 128 * 1024


class InMemoryParts(MultiPartParser):
    max_file_size = PDF_LIMIT + 16384


async def limited(request, limit):
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(413, "حجم ورودی بیش از حد مجاز است.")
        yield chunk


def distinct(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError()
    return data


async def read(request):
    media = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media == "application/json":
        body = b"".join([part async for part in limited(request, JSON_LIMIT)])
        payload = Submission.model_validate(json.loads(body.decode("utf8"), object_pairs_hook=distinct))
        return payload.pool_id, "json", payload.profile.model_dump_json(exclude_none=True).encode()
    if media != "multipart/form-data":
        raise HTTPException(415, "ورودی باید JSON یا فرم حاوی فایل PDF باشد.")
    parser = InMemoryParts(request.headers, limited(request, PDF_LIMIT + 16384), max_files=1, max_fields=1)
    form = await parser.parse()
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile) or not isinstance(form.get("pool_id"), str):
            raise ValueError()
        pool = UUID(str(form["pool_id"]))
        if (
            upload.content_type != "application/pdf"
            or not upload.filename
            or not upload.filename.lower().endswith(".pdf")
        ):
            raise HTTPException(415, "فقط فایل PDF پذیرفته می‌شود.")
        data = await upload.read(PDF_LIMIT + 1)
        if len(data) > PDF_LIMIT:
            raise HTTPException(413, "حجم پی‌دی‌اف نباید بیشتر از پنج مگابایت باشد.")
        if not re.match(rb"%PDF-(?:1\.[0-7]|2\.0)[\r\n]", data) or not data.rstrip().endswith(b"%%EOF"):
            raise ValueError()
        return pool, "pdf", data
    finally:
        await form.close()


@router.post(BASE, status_code=202)
@limiter.limit("15/minute")
async def create(request: Request, response: Response, db: DB, actor: Manager):
    """ارسال pool_id همراه profile در JSON یا همراه file در فرم چندبخشی."""
    try:
        pool, kind, data = await read(request)
    except (ValidationError, ValueError, MultiPartException, RecursionError, KeyError):
        raise HTTPException(422, "ساختار ورودی یا فایل نامعتبر است.") from None
    result = await sourcing.submit(db, actor, pool, kind, data)
    if result["state"] == "conflict":
        response.status_code = 409
    response.headers["Location"] = request.url.path + str(result["job_id"]) + "/"
    return result


@router.get(BASE)
async def recent(pool_id: UUID, db: DB, actor: Manager, before: UUID | None = None):
    await sourcing.lock_pools(db, actor, [pool_id])
    rows = await db.execute(
        text(
            sourcing.SUMMARY
            + """ AND i.pool_id=:p AND i.state<>'erased'
        AND i.expires_at>now() AND (CAST(:before AS uuid) IS NULL OR (i.created_at,i.id) <
        (SELECT created_at,id FROM sourcing_imports WHERE tenant_id=:t AND pool_id=:p AND id=:before))
        ORDER BY i.created_at DESC,i.id DESC LIMIT 21"""
        ),
        dict(t=actor.tenant, p=pool_id, before=before),
    )
    items = [dict(r) for r in rows.mappings()]
    return {"items": items[:20], "next": items[19]["job_id"] if len(items) > 20 else None}


@router.post(BASE + "from-api/", status_code=202)
@limiter.limit("15/minute")
async def from_api(request: Request, response: Response, pool_id: UUID, db: DB, actor: Manager):
    async with transaction(db):
        await sourcing.lock_pools(db, actor, [pool_id])
    profile = await linkedin_api.profile(db, actor, request.app.state.linkedin_http)
    try:
        data = ProfileInput(
            full_name=profile.name, first_name=profile.first_name, last_name=profile.last_name, email=profile.email
        )
    except ValidationError:
        raise HTTPException(422, "اطلاعات قابل ورود در حساب متصل وجود ندارد.") from None
    result = await sourcing.submit(db, actor, pool_id, "api", data.model_dump_json(exclude_none=True).encode())
    response.headers["Location"] = request.url.path.removesuffix("from-api/") + str(result["job_id"]) + "/"
    if result["state"] == "conflict":
        response.status_code = 409
    return result


@router.post("/candidates/merge/")
async def confirm_merge(body: MergeRequest, db: DB, actor: Manager):
    return await merge(db, actor, body)


@router.post(BASE + "{job_id}/review/")
async def review_existing(job_id: UUID, response: Response, db: DB, actor: Manager):
    result = await recheck(db, actor, job_id)
    if result["state"] == "conflict":
        response.status_code = 409
    return result


@router.get(BASE + "{job_id}/")
async def get_status(job_id: UUID, response: Response, db: DB, actor: Manager):
    async with transaction(db):
        result = await sourcing.status(db, actor, job_id)
        if result["state"] == "conflict":
            response.status_code = 409
        return result


@router.post(BASE + "{job_id}/cancel/", status_code=204)
async def cancel(job_id: UUID, db: DB, actor: Manager):
    await sourcing.erase(db, actor, job_id, pending_only=True)


@router.delete(BASE + "{job_id}/", status_code=204)
async def remove(job_id: UUID, db: DB, actor: Manager):
    await sourcing.erase(db, actor, job_id)


@router.get("/talent-pools/{pool_id}/sourced/")
async def sourced(pool_id: UUID, db: DB, actor: Manager, after: UUID | None = None):
    """فقط شناسه و وضعیت عضویت در انتظار رضایت برگردانده می‌شود."""
    await sourcing.lock_pools(db, actor, [pool_id])
    rows = await db.execute(
        text(
            sourcing.SUMMARY
            + """ AND i.pool_id=:p AND s.id IS NOT NULL AND i.state IN ('completed','conflict','merged')
        AND i.expires_at>now() AND (CAST(:after AS uuid) IS NULL OR s.id>:after)
        ORDER BY s.id LIMIT 51"""
        ),
        dict(t=actor.tenant, p=pool_id, after=after),
    )
    items = [dict(r) for r in rows.mappings()]
    return {"items": items[:50], "next": items[49]["sourced_candidate_id"] if len(items) > 50 else None}
