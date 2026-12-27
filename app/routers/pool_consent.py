"""مدیریت رضایت فقط با قابلیت یک‌بارمصرف ارسالی به نشانی کارجو."""

import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import text

from app.core.limiter import limiter
from app.core.pool_consent import ACTIVE, close, digest, grant, locked
from app.core.talent_pools import transaction
from app.core.tenancy import get_tenant_context, system_scope
from app.routers.talent_pools import DB

router = APIRouter(tags=["رضایت استخر استعداد"])


def invalid():
    return HTTPException(400, "پیوند نامعتبر است یا اعتبار آن پایان یافته است.", headers={"Cache-Control": "no-store"})


@router.post("/{action}/")
@limiter.limit("12/minute")
async def confirm(action: Literal["review", "confirm", "withdraw"], request: Request, response: Response, db: DB):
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
            )
        if action == "withdraw":
            await close(db, r, "withdrawn")
        elif can_confirm:
            await grant(db, r)
        else:
            raise invalid()
        return {"ok": True}
