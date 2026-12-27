"""پاک‌سازی محدود به CRM یک سازمان. حساب و پروندهٔ مستقل استخدام هرگز حذف نمی‌شوند."""

import re
from datetime import timedelta

from app.core.crypto import decrypt_text, encrypt_text
from app.core.pool_consent import event, execute, schedule, state
from app.core.storage import LocalStorageBackend, get_storage_backend, resolve_local_media_path


async def review(db, r, reason):
    if r["consent_state"] != "manual_review" or reason != r["reason"]:
        await state(db, r, "manual_review")
        await event(db, r, "manual_review", reason=reason)
    await schedule(db, r, r["now"] + timedelta(days=1), reason)


async def cleanup(db, r):
    if not r["policy"] or not r["policy"]["allow_cleanup"]:
        return await review(db, r, "policy")
    if not r["erase_after"] or r["erase_after"] > r["now"]:
        return await review(db, r, "missing_decision")
    # قفل کارجو در locked مانع ایجاد همزمان ارجاع وابسته است.
    if (
        await execute(
            db,
            r,
            """SELECT bool_or(current_status<>'Rejected') FROM
            (SELECT current_status FROM applications WHERE tenant_id=:t AND candidate_id=:c FOR UPDATE) a""",
        )
    ).scalar():
        return await review(db, r, "application")
    blockers = (
        await execute(
            db,
            r,
            """SELECT bool_or(legal_hold OR independent_basis) AS held,
        bool_or(id<>:m AND (erase_after IS NULL OR erase_after>clock_timestamp()
          OR consent_state NOT IN ('expired','withdrawn','manual_review'))) AS shared
        FROM (SELECT m.id,m.consent_state,w.legal_hold,w.independent_basis,w.erase_after
        FROM talent_pool_members m JOIN pool_consent_work w ON w.member_id=m.id AND w.tenant_id=m.tenant_id
        WHERE m.tenant_id=:t AND m.candidate_id=:c FOR SHARE OF w,m NOWAIT) siblings""",
        )
    ).one()
    if blockers.held or blockers.shared:
        return await review(db, r, "hold" if blockers.held else "other_membership")
    key = None
    if r["exclusive_resume"]:
        args = {"resume": r["exclusive_resume"]}
        url = (
            await execute(
                db,
                r,
                """SELECT file_url FROM resumes WHERE id=:resume AND candidate_id=:c
            AND tenant_id=:t FOR UPDATE""",
                **args,
            )
        ).scalar()
        if not url or not re.search(r"/" + str(r["candidate_id"]) + r"/[a-f0-9]{32}_[^/\\]+$", url):
            return await review(db, r, "storage_scope")
        if (
            await execute(
                db,
                r,
                """SELECT EXISTS(SELECT FROM applications WHERE resume_id=:resume)
            OR EXISTS(SELECT FROM dossier_review_events WHERE resume_id=:resume)
            OR EXISTS(SELECT FROM dossier_analysis_versions WHERE resume_id=:resume)
            OR EXISTS(SELECT FROM resumes WHERE file_url=:url AND id<>:resume)""",
                url=url,
                **args,
            )
        ).scalar():
            return await review(db, r, "shared_resume")
        key = encrypt_text(url)
        await execute(db, r, "DELETE FROM resumes WHERE tenant_id=:t AND candidate_id=:c AND id=:resume", **args)
    for table in ("notifications", "recommendation_outbox"):
        await execute(
            db,
            r,
            f"""DELETE FROM {table} WHERE recommendation_id IN
            (SELECT id FROM talent_recommendations WHERE tenant_id=:t AND candidate_id=:c)""",
        )
    for table in ("talent_recommendations", "candidate_notes", "candidate_tag_links"):
        await execute(db, r, f"DELETE FROM {table} WHERE tenant_id=:t AND candidate_id=:c")
    await execute(
        db,
        r,
        """UPDATE talent_pool_members SET candidate_id=NULL,application_id=NULL,source='redacted',
        consent_state='anonymized',consent_granted_at=NULL,consent_expires_at=NULL,consent_version=NULL,
        removed_at=coalesce(removed_at,clock_timestamp()) WHERE tenant_id=:t AND id=:m""",
    )
    await execute(
        db,
        r,
        """UPDATE pool_consent_work SET storage_key=:key,exclusive_resume=NULL,
        token_hash=NULL,exit_hash=NULL,address_hash=NULL,exit_address=NULL,offer=NULL,accepted=NULL
        WHERE tenant_id=:t AND member_id=:m""",
        key=key,
    )
    await event(db, r, "storage_scheduled" if key else "anonymized")
    await schedule(db, r, r["now"] if key else None)


async def delete_object(db, r):
    try:
        url = decrypt_text(r["storage_key"])
        if not url:
            raise ValueError()
        backend = get_storage_backend()
        deleted = await backend.delete_file(url)
        if not deleted:
            path = resolve_local_media_path(url)
            if not isinstance(backend, LocalStorageBackend) or not path or path.exists() or not path.parent.is_dir():
                raise RuntimeError()
    except Exception:
        await event(db, r, "storage_failed")
        await schedule(db, r, r["now"] + timedelta(minutes=15), "storage")
        return
    await execute(db, r, "UPDATE pool_consent_work SET storage_key=NULL WHERE tenant_id=:t AND member_id=:m")
    await event(db, r, "anonymized")
    await schedule(db, r, None)
