"""مسیرهای داخلی پروندهٔ کارجو برای مدیران سازمان و منابع انسانی."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import delete, select

from app.core.candidate_crm import applicant, create_note, edit_note, note_row, tag_row, view, visible_notes
from app.core.talent_pools import transaction
from app.models import (
    CandidateNote as Note,
    CandidateNoteMention as Mention,
    CandidateTag as Tag,
    CandidateTagLink as Link,
)
from app.routers.talent_pools import DB, Manager, page
from app.schemas.candidate_crm import (
    AssignTag,
    LinkFilters,
    LinkView,
    NoteCreate,
    NoteFilters,
    NotePatch,
    NoteView,
    TagCreate,
    TagFilters,
    TagPatch,
    TagView,
)
from app.schemas.talent_pools import Page

router = APIRouter(tags=["یادداشت و برچسب داخلی کارجو"])
NOTES = "/candidates/{candidate_id}/notes/"
TAGS = "/candidate-tags/"
ASSIGNED = "/candidates/{candidate_id}/tags/"


@router.post(NOTES, response_model=NoteView, status_code=201)
async def add_note(candidate_id: UUID, data: NoteCreate, db: DB, actor: Manager):
    """پیش‌فرض خصوصی است. منشن با شناسهٔ همکار فقط در یادداشت مشترک مجاز است."""
    async with transaction(db):
        return await create_note(db, actor, candidate_id, data)


@router.get(NOTES, response_model=Page[NoteView])
async def list_notes(candidate_id: UUID, db: DB, actor: Manager, filters: Annotated[NoteFilters, Query()]):
    await applicant(db, actor, candidate_id)
    query = visible_notes(actor, candidate_id)
    if filters.author_id:
        query = query.where(Note.author_id == filters.author_id)
    if filters.is_private is not None:
        query = query.where(Note.is_private == filters.is_private)
    if filters.mentioned_me:
        query = query.where(Note.mentions.any(Mention.user_id == actor.user))
    result = await page(db, actor, filters, query, Note.created_at, Note.id, candidate_id)
    rows = result["items"]
    if not isinstance(rows, list):
        raise TypeError("invalid_note_page")
    result["items"] = [view(n) for n in rows]
    return result


@router.get(NOTES + "{note_id}/", response_model=NoteView)
async def get_note(candidate_id: UUID, note_id: UUID, db: DB, actor: Manager):
    return view(await note_row(db, actor, candidate_id, note_id))


@router.patch(NOTES + "{note_id}/", response_model=NoteView)
async def patch_note(candidate_id: UUID, note_id: UUID, data: NotePatch, db: DB, actor: Manager):
    """فقط نویسنده. فهرست منشن‌ها جایگزین می‌شود. خصوصی‌کردن همهٔ منشن‌ها را حذف می‌کند."""
    async with transaction(db):
        note = await note_row(db, actor, candidate_id, note_id, edit=True)
        return await edit_note(db, actor, note, data)


@router.delete(NOTES + "{note_id}/", status_code=204)
async def delete_note(candidate_id: UUID, note_id: UUID, db: DB, actor: Manager):
    async with transaction(db):
        await db.delete(await note_row(db, actor, candidate_id, note_id, edit=True))


@router.post(TAGS, response_model=TagView, status_code=201)
async def add_tag(data: TagCreate, db: DB, actor: Manager):
    async with transaction(db):
        tag = Tag(tenant_id=actor.tenant, created_by=actor.user, **data.model_dump())
        db.add(tag)
        await db.flush()
        return TagView.model_validate(tag)


@router.get(TAGS, response_model=Page[TagView])
async def available_tags(db: DB, actor: Manager, filters: Annotated[TagFilters, Query()]):
    return await tag_page(db, actor, filters)


@router.get(ASSIGNED, response_model=Page[TagView])
async def list_tags(candidate_id: UUID, db: DB, actor: Manager, filters: Annotated[TagFilters, Query()]):
    return await tag_page(db, actor, filters, candidate_id)


async def tag_page(db: DB, actor: Manager, filters: TagFilters, candidate_id: UUID | None = None):
    query = select(Tag).where(Tag.tenant_id == actor.tenant)
    if candidate_id:
        await applicant(db, actor, candidate_id)
        query = query.join(Link, Link.tag_id == Tag.id).where(
            Link.tenant_id == actor.tenant, Link.candidate_id == candidate_id
        )
    if filters.name:
        query = query.where(Tag.name.icontains(filters.name, autoescape=True))
    if filters.created_by:
        query = query.where(Tag.created_by == filters.created_by)
    return await page(db, actor, filters, query, Tag.created_at, Tag.id, candidate_id)


@router.get(TAGS + "{tag_id}/", response_model=TagView)
async def get_tag(tag_id: UUID, db: DB, actor: Manager):
    return await tag_row(db, actor, tag_id)


@router.patch(TAGS + "{tag_id}/", response_model=TagView)
async def patch_tag(tag_id: UUID, data: TagPatch, db: DB, actor: Manager):
    async with transaction(db):
        tag = await tag_row(db, actor, tag_id, edit=True)
        for key, value in data.model_dump(exclude_unset=True).items():
            setattr(tag, key, value)
        await db.flush()
        return TagView.model_validate(tag)


@router.delete(TAGS + "{tag_id}/", status_code=204)
async def delete_tag(tag_id: UUID, db: DB, actor: Manager):
    """حذف برچسب تا وقتی به کارجویی متصل است مجاز نیست."""
    async with transaction(db):
        tag = await tag_row(db, actor, tag_id, edit=True)
        if await db.scalar(select(Link.id).where(Link.tenant_id == actor.tenant, Link.tag_id == tag_id).limit(1)):
            raise HTTPException(409, "ابتدا برچسب را از کارجویان جدا کنید.")
        await db.delete(tag)


@router.post(ASSIGNED, response_model=LinkView, status_code=201)
async def assign_tag(candidate_id: UUID, data: AssignTag, db: DB, actor: Manager):
    async with transaction(db):
        await applicant(db, actor, candidate_id, data.application_id)
        await tag_row(db, actor, data.tag_id)
        link = Link(candidate_id=candidate_id, tenant_id=actor.tenant, added_by=actor.user, **data.model_dump())
        db.add(link)
        await db.flush()
        return LinkView.model_validate(link)


@router.delete(ASSIGNED + "{tag_id}/", status_code=204)
async def unassign_tag(candidate_id: UUID, tag_id: UUID, db: DB, actor: Manager):
    async with transaction(db):
        await applicant(db, actor, candidate_id)
        link = await db.scalar(
            delete(Link)
            .where(Link.tenant_id == actor.tenant, Link.tag_id == tag_id, Link.candidate_id == candidate_id)
            .returning(Link.id)
        )
        if link is None:
            raise HTTPException(404, "ارتباط برچسب با کارجو پیدا نشد.")


@router.get(TAGS + "{tag_id}/candidates/", response_model=Page[LinkView])
async def list_tag_candidates(tag_id: UUID, db: DB, actor: Manager, filters: Annotated[LinkFilters, Query()]):
    await tag_row(db, actor, tag_id)
    query = select(Link).where(Link.tenant_id == actor.tenant, Link.tag_id == tag_id)
    if filters.candidate_id:
        query = query.where(Link.candidate_id == filters.candidate_id)
    if filters.added_by:
        query = query.where(Link.added_by == filters.added_by)
    return await page(db, actor, filters, query, Link.created_at, Link.id, tag_id)
