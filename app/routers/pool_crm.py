"""پروندهٔ استخر؛ شناسهٔ عضویت در هر خواندن و نوشتن دوباره مجوزسنجی می‌شود."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime, Field, StrictBool
from sqlalchemy import delete, func, select, text

from app.core import candidate_crm as crm
from app.core.sourcing import status as import_status
from app.core.talent_pools import lock_pools, transaction
from app.models import (
    Application,
    Candidate,
    CandidateNote,
    CandidateTag,
    CandidateTagLink,
    Job,
    Resume,
    StatusHistory,
    TalentPoolMember,
    User,
)
from app.routers.talent_pools import DB, Manager, page
from app.schemas.candidate_crm import Content, Mentions, NoteCreate, NotePatch, TagName
from app.schemas.talent_pools import Filters, Input

router = APIRouter(prefix="/{pool_id}/crm/{member_id}", tags=["پرونده استخر"])


async def membership(db, actor, pool, key, *, write=False):
    await lock_pools(db, actor, [pool])
    m = TalentPoolMember
    query = select(m).where(m.tenant_id == actor.tenant, m.pool_id == pool, m.id == key, m.removed_at.is_(None))
    return await db.scalar(query.with_for_update(read=not write))


async def valid(db, member):
    if not member or member.consent_state not in ("granted", "expiring"):
        return False
    now = await db.scalar(select(func.clock_timestamp()))
    return member.consent_granted_at <= now < member.consent_expires_at


async def authorized(db, actor, pool, key, *, write=False):
    m = await membership(db, actor, pool, key, write=write)
    if not m:
        raise HTTPException(404, "عضویت فعال پیدا نشد.")
    if not await valid(db, m):
        raise HTTPException(403, "رضایت معتبر برای دسترسی به پرونده لازم است.")
    await crm.applicant(db, actor, m.candidate_id, m.application_id)
    if not await db.scalar(
        select(Application.id).where(
            Application.id == m.application_id,
            Application.tenant_id == actor.tenant,
            Application.candidate_id == m.candidate_id,
            Application.current_status != "Draft",
        )
    ):
        raise HTTPException(403, "دسترسی به پیش‌نویس مجاز نیست.")
    return m


async def external(db, actor, pool, key):
    row = (
        (
            await db.execute(
                text(
                    """
    SELECT s.import_id,s.added_at,s.source,s.consent_state,i.expires_at,i.kind
    FROM sourced_candidates s JOIN sourcing_imports i ON
    (i.id,i.tenant_id,i.pool_id)=(s.import_id,s.tenant_id,s.pool_id)
    WHERE s.tenant_id=:t AND s.id=:k AND s.pool_id=:p AND i.state='completed'
    AND i.expires_at>clock_timestamp()"""
                ),
                dict(t=actor.tenant, k=key, p=pool),
            )
        )
        .mappings()
        .one_or_none()
    )
    if not row:
        raise HTTPException(404, "عضویت فعال پیدا نشد.")
    info = await import_status(db, actor, row["import_id"])
    if info["state"] != "completed" or info["sourced_candidate_id"] != key:
        raise HTTPException(409, "وضعیت ورودی تغییر کرده است.")
    return dict(external=True, visible=False, preview=info.get("preview"), **row)


def background(parsed, field, keys):
    rows = parsed.get(field)
    if not isinstance(rows, list):
        return []
    return [
        clean
        for row in rows
        if isinstance(row, dict)
        if (clean := {k: row[k] for k in keys if isinstance(row.get(k), str) and row[k].strip()})
    ]


@router.get("/")
async def profile(pool_id: UUID, member_id: UUID, db: DB, actor: Manager):
    m = await membership(db, actor, pool_id, member_id)
    if not m:
        return await external(db, actor, pool_id, member_id)
    summary: dict[str, object] = dict(
        external=False,
        source=m.source,
        added_at=m.added_at,
        consent_state=m.consent_state,
        expires_at=m.consent_expires_at,
        granted_at=m.consent_granted_at,
        visible=False,
    )
    if not await valid(db, m):
        return summary
    person = (
        await db.execute(
            select(Candidate, User.email)
            .join(User, User.id == Candidate.user_id)
            .where(
                Candidate.id == m.candidate_id,
                User.is_active.is_(True),
                User.anonymized_at.is_(None),
                User.role == "Candidate",
            )
        )
    ).one_or_none()
    if not person:
        raise HTTPException(404, "حساب فعال پیدا نشد.")
    c, email = person
    apps = (
        (
            await db.execute(
                select(
                    Application.id.label("application_id"),
                    Application.current_status,
                    Application.updated_at,
                    Application.created_at,
                    Application.score_ai,
                    Job.title,
                    Application.resume_id,
                )
                .join(Job, (Job.id == Application.job_id) & (Job.tenant_id == actor.tenant))
                .where(
                    Application.tenant_id == actor.tenant,
                    Application.candidate_id == c.id,
                    Application.current_status != "Draft",
                )
                .order_by(Application.created_at.desc(), Application.id.desc())
            )
        )
        .mappings()
        .all()
    )
    bound = next((a for a in apps if a["application_id"] == m.application_id), None)
    if not bound:
        return summary
    parsed, analysis = {}, {}
    if bound["resume_id"]:
        row = (
            await db.execute(
                select(Resume.parsed_data, Resume.skill_analysis).where(
                    Resume.tenant_id == actor.tenant, Resume.candidate_id == c.id, Resume.id == bound["resume_id"]
                )
            )
        ).one_or_none()
        if row:
            parsed = row[0] if isinstance(row[0], dict) else {}
            analysis = row[1] if isinstance(row[1], dict) else {}
    h = StatusHistory
    history = (
        (
            await db.execute(
                select(h.application_id, h.old_status, h.new_status, h.changed_at)
                .where(h.tenant_id == actor.tenant, h.application_id.in_([a["application_id"] for a in apps]))
                .order_by(h.changed_at.desc(), h.id.desc())
            )
        )
        .mappings()
        .all()
    )
    link = CandidateTagLink
    tags = (
        (
            await db.execute(
                select(link.id.label("link_id"), CandidateTag.id, CandidateTag.name)
                .join(CandidateTag, (CandidateTag.id == link.tag_id) & (CandidateTag.tenant_id == actor.tenant))
                .where(link.tenant_id == actor.tenant, link.candidate_id == c.id)
                .order_by(CandidateTag.name)
            )
        )
        .mappings()
        .all()
    )
    skills = analysis.get("skills")
    if not await valid(db, m):
        raise HTTPException(403, "اعتبار رضایت به پایان رسیده است.")
    summary.update(
        visible=True,
        name=f"{c.first_name} {c.last_name}".strip(),
        email=email,
        phone=c.phone,
        skills=list(
            dict.fromkeys(
                x
                for x in [*(c.skills or []), *(skills if isinstance(skills, list) else [])]
                if isinstance(x, str) and x.strip()
            )
        ),
        work=background(parsed, "work_experience", ("company", "job_title", "duration")),
        education=background(parsed, "education", ("degree", "university")),
        applications=apps,
        history=history,
        tags=tags,
        candidate_id=c.id,
        application_id=m.application_id,
    )
    return summary


@router.get("/notes/")
async def notes(pool_id: UUID, member_id: UUID, db: DB, actor: Manager, filters: Annotated[Filters, Query()]):
    m = await authorized(db, actor, pool_id, member_id)
    query = crm.visible_notes(actor, m.candidate_id)
    result = await page(db, actor, filters, query, CandidateNote.created_at, CandidateNote.id, m.id)
    rows = result["items"]
    if not isinstance(rows, list):
        raise TypeError("invalid_note_page")
    items = [crm.view(n) for n in rows]
    return dict(items=items, next_cursor=result["next_cursor"])


@router.get("/colleagues/")
async def colleagues(pool_id: UUID, member_id: UUID, db: DB, actor: Manager):
    await authorized(db, actor, pool_id, member_id)
    return (
        (
            await db.execute(
                select(User.id, User.email)
                .where(
                    User.tenant_id == actor.tenant,
                    User.role.in_(("Admin", "HR_Manager")),
                    User.is_active.is_(True),
                    User.anonymized_at.is_(None),
                )
                .order_by(User.email)
            )
        )
        .mappings()
        .all()
    )


class NoteFields(Input):
    content: Content
    is_private: StrictBool
    mentions: Mentions


class Save(NoteFields):
    action: Literal["note"]


class Edit(NoteFields):
    action: Literal["edit"]
    id: UUID
    expected_updated_at: AwareDatetime


class Remove(Input):
    action: Literal["delete"]
    id: UUID
    expected_updated_at: AwareDatetime


class Create(Input):
    action: Literal["create"]
    name: TagName


class Assign(Input):
    action: Literal["assign"]
    tag_id: UUID


class Detach(Input):
    action: Literal["detach"]
    link_id: UUID


Change = Annotated[Save | Edit | Remove | Create | Assign | Detach, Field(discriminator="action")]


@router.post("/")
async def update(pool_id: UUID, member_id: UUID, db: DB, actor: Manager, data: Change):
    async with transaction(db):
        m = await authorized(db, actor, pool_id, member_id, write=True)
        if isinstance(data, (Save, Edit)):
            if (data.is_private and data.mentions) or len(set(data.mentions)) != len(data.mentions):
                raise HTTPException(422, "فهرست همکاران معتبر نیست.")
            values = data.model_dump(include={"content", "is_private", "mentions"})
            if isinstance(data, Edit):
                note = await crm.note_row(db, actor, m.candidate_id, data.id, edit=True)
                await crm.edit_note(db, actor, note, NotePatch(expected_updated_at=data.expected_updated_at, **values))
            else:
                await crm.create_note(db, actor, m.candidate_id, NoteCreate(application_id=m.application_id, **values))
        elif isinstance(data, Remove):
            note = await crm.note_row(db, actor, m.candidate_id, data.id, edit=True)
            if note.updated_at != data.expected_updated_at:
                raise HTTPException(409, "یادداشت تغییر کرده است. ابتدا نسخه تازه را بررسی کنید.")
            await db.delete(note)
        elif isinstance(data, Detach):
            key = await db.scalar(
                delete(CandidateTagLink)
                .where(
                    CandidateTagLink.tenant_id == actor.tenant,
                    CandidateTagLink.candidate_id == m.candidate_id,
                    CandidateTagLink.id == data.link_id,
                )
                .returning(CandidateTagLink.id)
            )
            if key is None:
                raise HTTPException(409, "برچسب قبلاً تغییر کرده است.")
        else:
            if isinstance(data, Create):
                tag = CandidateTag(tenant_id=actor.tenant, created_by=actor.user, name=data.name)
                db.add(tag)
                await db.flush()
            else:
                tag = await crm.tag_row(db, actor, data.tag_id, edit=True)
            db.add(
                CandidateTagLink(
                    tenant_id=actor.tenant,
                    candidate_id=m.candidate_id,
                    application_id=m.application_id,
                    tag_id=tag.id,
                    added_by=actor.user,
                )
            )
        await db.flush()
        if not await valid(db, m):
            raise HTTPException(403, "اعتبار رضایت به پایان رسیده است.")
        return {"ok": True}
