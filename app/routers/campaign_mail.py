import base64
import hashlib
import hmac
import time
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import AwareDatetime, BaseModel, ValidationError
from sqlalchemy import text

from app.core import campaigns, invitations
from app.core.campaign_mail import decode, origin
from app.core.config import settings
from app.core.talent_pools import transaction
from app.core.tenancy import system_scope
from app.routers.talent_pools import DB

router = APIRouter(prefix="/campaign-mail")
HEADERS = {
    "Cache-Control": "no-store, private",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; form-action 'self'; frame-ancestors 'none'",
}
PIXEL = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


async def limited(request):
    body = bytearray()
    async for part in request.stream():
        if len(part) + len(body) > 2048:
            raise HTTPException(413)
        body.extend(part)
    return bytes(body)


async def event(db, args, kind, at: datetime | None = None):
    return await db.scalar(
        text(
            """INSERT INTO campaign_events(tenant_id,campaign_id,recipient,kind,occurred_at)
        VALUES(:t,:c,:r,:kind,coalesce(:at,clock_timestamp())) ON CONFLICT DO NOTHING RETURNING 1"""
        ),
        dict(args, kind=kind, at=at),
    )


class Receipt(BaseModel):
    attempt: UUID
    kind: Literal["delivered", "bounce"]
    occurred_at: AwareDatetime


@router.post("/receipt/")
async def receipt(request: Request, db: DB):
    key = settings.CAMPAIGN_WEBHOOK_KEY
    body = await limited(request)
    stamp = request.headers.get("x-campaign-time", "")
    signature = request.headers.get("x-campaign-signature", "")
    if (
        len(key) < 32
        or not stamp.isascii()
        or not stamp.isdigit()
        or len(stamp) > 12
        or abs(time.time() - int(stamp)) > 300
    ):
        raise HTTPException(403)
    expected = hmac.new(key.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    if not signature.isascii() or not hmac.compare_digest(signature, expected):
        raise HTTPException(403)
    try:
        data = Receipt.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422) from None
    async with transaction(db), system_scope(db):
        item = await campaigns.row(
            db,
            """SELECT tenant_id AS t,campaign_id AS c,id AS r FROM campaign_recipients
            WHERE attempt=:a AND (state IN ('uncertain','sent','delivered') OR failure='bounce')
            AND :at<=now()+interval '1 minute'
            FOR UPDATE""",
            a=data.attempt,
            at=data.occurred_at,
        )
        if not item:
            raise HTTPException(409)
        if await event(db, item, data.kind, data.occurred_at):
            await db.execute(
                text(
                    """WITH last_event AS (
                    SELECT kind,occurred_at FROM campaign_events WHERE tenant_id=:t AND campaign_id=:c
                    AND recipient=:r AND kind IN ('delivered','bounce')
                    ORDER BY occurred_at DESC,kind ASC LIMIT 1)
                    UPDATE campaign_recipients SET
                    state=CASE WHEN last_event.kind='delivered' THEN 'delivered' ELSE 'failed' END,
                    updated_at=clock_timestamp(),
                    delivered_at=CASE WHEN :s='delivered' THEN :at ELSE delivered_at END,
                    failure=CASE WHEN last_event.kind='bounce' THEN 'bounce' END FROM last_event WHERE id=:r"""
                ),
                dict(item, s="delivered" if data.kind == "delivered" else "failed", at=data.occurred_at),
            )
    return Response(status_code=204)


@router.get("/unsubscribe/")
async def review(token: str = ""):
    if not decode("unsubscribe", token):
        raise HTTPException(404)
    return HTMLResponse(
        '<html lang="fa" dir="rtl"><meta charset="utf-8"><h1>توقف پیام‌های کمپین این سازمان</h1>'
        '<form method="post"><button name="List-Unsubscribe" value="One-Click">تأیید لغو اشتراک</button></form></html>',
        headers=HEADERS,
    )


@router.post("/unsubscribe/")
async def stop(request: Request, db: DB, token: str = ""):
    link = decode("unsubscribe", token)
    body = await limited(request)
    if not link or not (
        body == b"List-Unsubscribe=One-Click"
        or (
            request.headers.get("content-type", "").startswith("multipart/form-data;")
            and b'name="List-Unsubscribe"\r\n\r\nOne-Click\r\n' in body
        )
    ):
        raise HTTPException(400)
    rid, attempt, address = link
    async with transaction(db), system_scope(db):
        item = await campaigns.row(
            db,
            """SELECT tenant_id AS t,campaign_id AS c,id AS r FROM campaign_recipients
            WHERE id=:r AND attempt=:a""",
            r=rid,
            a=attempt,
        )
        if not item:
            raise HTTPException(404)
        await campaigns.suppress_key(db, item["t"], address)
        if await event(db, item, "unsubscribe"):
            await campaigns.audit(db, item["t"], None, rid, "unsubscribed")
    return HTMLResponse(
        '<html dir="rtl" lang="fa"><meta charset="utf-8">دریافت پیام‌های کمپین متوقف شد.</html>', headers=HEADERS
    )


@router.get("/{kind}/")
async def observe(kind: Literal["open", "click"], db: DB, token: str = ""):
    link = decode(kind, token)
    if not link:
        raise HTTPException(404)
    rid, attempt, _ = link
    dest = origin() + "/"
    async with transaction(db), system_scope(db):
        item = await campaigns.row(
            db,
            """SELECT r.tenant_id AS t,r.campaign_id AS c,r.id AS r,r.invitation
          FROM campaign_recipients r JOIN campaign_permissions g ON g.id=r.permission_id AND g.tenant_id=r.tenant_id
          WHERE r.id=:r AND r.attempt=:a AND r.tracked AND g.tracking AND g.expires_at>clock_timestamp()
          AND r.state IN ('sent','delivered','uncertain') AND NOT EXISTS(SELECT FROM campaign_suppressions s
          WHERE s.tenant_id=r.tenant_id AND s.address=g.address) FOR SHARE OF g""",
            r=rid,
            a=attempt,
        )
        if item:
            await event(db, item, kind)
            if kind == "click" and item["invitation"]:
                invite = await invitations.one(
                    db,
                    """SELECT * FROM job_invitations
                    WHERE id=:i AND tenant_id=:t AND state='sent' AND expires_at>now()""",
                    i=item["invitation"],
                    t=item["t"],
                )
                if invite:
                    dest += "#job-invite=" + invitations.campaign_signed(invite, rid)
    if kind == "click":
        return RedirectResponse(dest, status_code=302, headers=HEADERS)
    return Response(content=PIXEL, media_type="image/gif", headers=HEADERS)
