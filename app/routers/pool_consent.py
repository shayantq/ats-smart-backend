"""مدیریت رضایت فقط با قابلیت یک‌بارمصرف ارسالی به نشانی کارجو."""

import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import text

from app.core.limiter import limiter
from app.core.campaigns import address_key, grant_member, suppress
from app.core.pool_consent import ACTIVE, close, digest, event, execute, grant, locked
from app.core.talent_pools import transaction
from app.core.tenancy import get_tenant_context, system_scope
from app.routers.talent_pools import DB

router = APIRouter(tags=["رضایت استخر استعداد"])


def invalid():
    return HTTPException(400, "پیوند نامعتبر است یا اعتبار آن پایان یافته است.", headers={"Cache-Control": "no-store"})


@router.post("/{action}/")
@limiter.limit("12/minute")
async def confirm(
    action: Literal[
        "review", "confirm", "confirm-matching", "stop-matching", "stop-campaigns", "stop-tracking", "withdraw"
    ],
    request: Request,
    response: Response,
    db: DB,
    invitations: bool = False,
    campaigns: bool = False,
    tracking: bool = False,
):
    response.headers["Cache-Control"] = "no-store"
    # خواندن محدود بدنه بدون انعکاس توکن در خطای اعتبارسنجی
    if request.headers.get("content-type", "").split(";")[0] != "text/plain":
        raise invalid()
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 43:
            raise invalid()
        body.extend(chunk)
    if not re.fullmatch(rb"[A-Za-z0-9_-]{43}", body):
        raise invalid()
    key = digest(body.decode("ascii"))
    context = get_tenant_context()
    if context.scope == "tenant":
        raise invalid()
    async with transaction(db), system_scope(db):
        pair = (
            await db.execute(
                text(
                    """SELECT tenant_id,member_id FROM pool_consent_work
            WHERE token_hash=:key OR exit_hash=:key"""
                ),
                {"key": key},
            )
        ).one_or_none()
        if not pair:
            raise invalid()
        r = await locked(db, *pair)
        if not r or not r["eligible"] or r["removed_at"] or (context.user_id and context.user_id != r["account"]):
            raise invalid()
        now = r["now"]
        exit_only = r["exit_hash"] == key
        if not exit_only and r["token_hash"] != key:
            raise invalid()
        end = r["exit_until"] if exit_only else r["token_until"]
        address = r["exit_address"] if exit_only else r["address_hash"]
        active = r["consent_state"] in ACTIVE
        deadline = r["consent_expires_at"] if active else r["deadline"]
        if (
            not end
            or now >= end
            or not deadline
            or now >= deadline
            or address != digest(r["email"])
            or not (active or r["consent_state"] == "pending")
        ):
            raise invalid()
        policy = r["policy"]
        can_confirm = bool(not exit_only and policy and policy == r["offer"] and not r["archived_at"])
        if action == "review":
            if not can_confirm:
                policy = r["accepted"] or r["offer"]
            return dict(
                organization=r["organization"],
                purpose=policy["purpose"] if policy else None,
                version=policy["version"] if policy else None,
                duration=policy["duration_days"] if policy else None,
                renewal=active,
                expires_at=deadline,
                can_confirm=can_confirm,
                tracking=bool(
                    (
                        await execute(
                            db,
                            r,
                            """SELECT 1 FROM campaign_permissions
                    WHERE tenant_id=:t AND address=:a AND tracking AND expires_at>clock_timestamp()""",
                            a=address_key(r["tenant_id"], r["email"]),
                        )
                    ).scalar()
                ),
                campaigns=bool(
                    (
                        await execute(db, r, "SELECT 1 FROM campaign_permissions WHERE tenant_id=:t AND member_id=:m")
                    ).scalar()
                ),
                suppressed=bool(
                    (
                        await execute(
                            db,
                            r,
                            "SELECT 1 FROM campaign_suppressions WHERE tenant_id=:t AND address=:a",
                            a=address_key(r["tenant_id"], r["email"]),
                        )
                    ).scalar()
                ),
                matching=bool(
                    (
                        await execute(db, r, "SELECT 1 FROM talent_matching_grants WHERE tenant_id=:t AND member_id=:m")
                    ).scalar()
                ),
            )
        if action == "withdraw":
            await close(db, r, "withdrawn")
        elif action == "stop-tracking" and active:
            changed = await execute(
                db,
                r,
                """UPDATE campaign_permissions SET tracking=false
                WHERE tenant_id=:t AND address=:a AND tracking RETURNING id""",
                a=address_key(r["tenant_id"], r["email"]),
            )
            if changed.first():
                await event(db, r, "tracking_stopped")
        elif action == "stop-campaigns" and active:
            await suppress(db, r["tenant_id"], r["email"])
            await event(db, r, "campaigns_stopped")
        elif action == "stop-matching" and active:
            removed = await execute(
                db, r, "DELETE FROM talent_matching_grants WHERE tenant_id=:t AND member_id=:m RETURNING 1"
            )
            if removed.scalar():
                await event(db, r, "matching_withdrawn")
        elif can_confirm and action in ("confirm", "confirm-matching"):
            await grant(db, r)
            if campaigns:
                if not await grant_member(db, r):
                    raise invalid()
                await event(db, r, "campaigns_granted", version="campaigns-v1")
                if tracking:
                    await execute(
                        db, r, "UPDATE campaign_permissions SET tracking=true WHERE tenant_id=:t AND member_id=:m"
                    )
                    await event(db, r, "tracking_granted", version="tracking-v1")
            if action == "confirm-matching":
                await execute(
                    db,
                    r,
                    """INSERT INTO talent_matching_grants
                    (tenant_id,member_id,candidate_id,application_id,granted_at,invitations)
                    SELECT tenant_id,id,candidate_id,application_id,consent_granted_at,:invite
                    FROM talent_pool_members WHERE tenant_id=:t AND id=:m""",
                    invite=invitations,
                )
                await event(
                    db, r, "matching_granted", version="job-match-v2", method="email_post", invitations=invitations
                )
        else:
            raise invalid()
        return {"ok": True}
