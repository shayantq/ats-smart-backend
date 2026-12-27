"""مرز دسترسی پرونده و قواعد ویرایش یادداشت‌های داخلی."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import flag_modified

from app.core.talent_pools import Actor
from app.models import (
    Application,
    Candidate,
    CandidateNote as Note,
    CandidateNoteMention as Mention,
    CandidateTag,
    User,
)
from app.schemas.candidate_crm import NoteCreate, NotePatch, NoteView


async def applicant(db: AsyncSession, actor: Actor, candidate_id: UUID, application_id: UUID | None = None):
    query = (
        select(Application.id)
        .join(Candidate, Candidate.id == Application.candidate_id)
        .join(User, User.id == Candidate.user_id)
        .where(
            Application.tenant_id == actor.tenant,
            Application.candidate_id == candidate_id,
            User.role == "Candidate",
            User.is_active.is_(True),
            User.anonymized_at.is_(None),
        )
    )
    if application_id:
        query = query.where(Application.id == application_id)
    if await db.scalar(query.limit(1)) is None:
        raise HTTPException(404, "کارجو یا درخواست استخدام پیدا نشد.")


def visible_notes(actor: Actor, candidate_id: UUID):
    return (
        select(Note)
        .where(
            Note.tenant_id == actor.tenant,
            Note.candidate_id == candidate_id,
            or_(Note.is_private.is_(False), Note.author_id == actor.user),
        )
        .options(selectinload(Note.mentions))
    )


async def note_row(db: AsyncSession, actor: Actor, candidate_id: UUID, note_id: UUID, *, edit: bool = False) -> Note:
    await applicant(db, actor, candidate_id)
    query = visible_notes(actor, candidate_id).where(Note.id == note_id)
    if edit:
        query = query.where(Note.author_id == actor.user).with_for_update()
    note = await db.scalar(query.execution_options(populate_existing=True))
    if note is None:
        raise HTTPException(404, "یادداشت پیدا نشد.")
    return note


def view(note: Note) -> NoteView:
    return NoteView(
        id=note.id,
        candidate_id=note.candidate_id,
        application_id=note.application_id,
        content=note.content,
        author_id=note.author_id,
        is_private=note.is_private,
        mentions=sorted(m.user_id for m in note.mentions),
        created_at=note.created_at,
        updated_at=note.updated_at,
    )


async def validate_mentions(db: AsyncSession, actor: Actor, ids: set[UUID], private: bool):
    if not ids:
        return
    if private or actor.user in ids:
        raise HTTPException(422, "فقط همکاران را در یادداشت مشترک می‌توان منشن کرد.")
    found = await db.scalars(
        select(User.id).where(
            User.id.in_(ids),
            User.tenant_id == actor.tenant,
            User.role.in_(("Admin", "HR_Manager")),
            User.is_active.is_(True),
            User.anonymized_at.is_(None),
        )
    )
    if set(found) != ids:
        raise HTTPException(422, "یک یا چند همکار قابل انتخاب نیستند.")


async def create_note(db: AsyncSession, actor: Actor, candidate_id: UUID, data: NoteCreate):
    await applicant(db, actor, candidate_id, data.application_id)
    await validate_mentions(db, actor, set(data.mentions), data.is_private)
    note = Note(
        tenant_id=actor.tenant,
        candidate_id=candidate_id,
        author_id=actor.user,
        **data.model_dump(exclude={"mentions"}),
        mentions=[Mention(user_id=u) for u in data.mentions],
    )
    db.add(note)
    await db.flush()
    return view(note)


async def edit_note(db: AsyncSession, actor: Actor, note: Note, data: NotePatch):
    if data.expected_updated_at is not None and note.updated_at != data.expected_updated_at:
        raise HTTPException(409, "یادداشت تغییر کرده است. نسخهٔ جدید را دریافت کنید.")
    private = note.is_private if data.is_private is None else data.is_private
    current = {m.user_id: m for m in note.mentions}
    wanted = set(data.mentions) if data.mentions is not None else (set() if private else set(current))
    await validate_mentions(db, actor, wanted, private)
    if data.content is not None:
        note.content = data.content
    note.is_private = private
    if wanted != set(current):
        note.mentions = [current[u] if u in current else Mention(user_id=u) for u in sorted(wanted)]
        # تغییر منشن هم نسخهٔ زمانی یادداشت را تغییر می‌دهد.
        flag_modified(note, "content")
    await db.flush()
    await db.refresh(note, attribute_names=["updated_at"])
    return view(note)


async def tag_row(db: AsyncSession, actor: Actor, tag_id: UUID, *, edit: bool = False) -> CandidateTag:
    query = select(CandidateTag).where(CandidateTag.id == tag_id, CandidateTag.tenant_id == actor.tenant)
    if edit:
        query = query.with_for_update()
    row = await db.scalar(query)
    if row is None:
        raise HTTPException(404, "برچسب پیدا نشد.")
    return row
