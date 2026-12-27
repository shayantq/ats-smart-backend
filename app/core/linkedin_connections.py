"""دسترسی محدود به اعتبارنامهٔ رمز‌شده. هیچ قفلی هنگام ارتباط با لینکدین نگه داشته نمی‌شود."""

import asyncio
import json
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import text

from app.core import linkedin_oauth as oauth
from app.core.config import settings
from app.core.crypto import decrypt_text, encrypt_text, PiiDecryptionError
from app.core.talent_pools import Actor, transaction
from app.core.tenancy import system_scope


def conflict():
    return HTTPException(409, "وضعیت اتصال تغییر کرده است. دوباره بررسی کنید.")


def unavailable():
    return HTTPException(502, "پاسخ معتبر از لینکدین دریافت نشد.")


@asynccontextmanager
async def account(db, actor: Actor, *, create=False):
    params = dict(t=actor.tenant, u=actor.user)
    async with transaction(db), system_scope(db):
        valid = await db.scalar(
            text(
                """SELECT id FROM users WHERE tenant_id=:t AND id=:u
            AND is_active AND anonymized_at IS NULL AND role IN ('Admin','HR_Manager') FOR SHARE"""
            ),
            params,
        )
        if not valid:
            raise HTTPException(403, "اجازهٔ مدیریت این اتصال را ندارید.")
        if create:
            await db.execute(
                text(
                    """INSERT INTO linkedin_connections(tenant_id,user_id) VALUES(:t,:u)
                ON CONFLICT(tenant_id,user_id) DO NOTHING"""
                ),
                params,
            )
        row = (
            (
                await db.execute(
                    text(
                        """SELECT *,clock_timestamp() AS current_time_utc FROM linkedin_connections
            WHERE tenant_id=:t AND user_id=:u FOR UPDATE"""
                    ),
                    params,
                )
            )
            .mappings()
            .one_or_none()
        )
        yield row


async def change(db, row, action, sql, **params):
    args = dict(id=row["id"], t=row["tenant_id"], u=row["user_id"], **params)
    await db.execute(text(f"UPDATE linkedin_connections SET {sql} WHERE id=:id AND tenant_id=:t AND user_id=:u"), args)
    await audit(db, row, action)


async def audit(db, row, action):
    args = dict(id=row["id"], t=row["tenant_id"], u=row["user_id"], action="linkedin." + action)
    await db.execute(
        text(
            """INSERT INTO audit(id,tenant_id,user_id,resource_id,action)
        VALUES(gen_random_uuid(),:t,:u,:id,:action)"""
        ),
        args,
    )


async def clear(db, row, status):
    await change(
        db,
        row,
        status,
        """state=:status,attempt=NULL,credentials=NULL,expires_at=NULL,refresh_until=NULL,
        busy=NULL,busy_until=NULL,version=gen_random_uuid()""",
        status=status,
    )


async def save(db, row, tokens: oauth.Tokens, action):
    payload = dict(tokens.payload, owner=str(row["user_id"]), tenant=str(row["tenant_id"]))
    await change(
        db,
        row,
        action,
        """state='connected',credentials=:secret,expires_at=:expires,
        refresh_until=:until,busy=NULL,busy_until=NULL,version=gen_random_uuid()"""
        + (",attempt=NULL" if action == "connected" else ""),
        secret=encrypt_text(json.dumps(payload)),
        expires=tokens.expires_at,
        until=tokens.refresh_until,
    )


def read(row):
    try:
        data = json.loads(decrypt_text(row["credentials"]) or "")
    except (PiiDecryptionError, ValueError):
        raise HTTPException(503, "خواندن امن اتصال ممکن نیست.") from None
    if (
        data["owner"] != str(row["user_id"])
        or data["tenant"] != str(row["tenant_id"])
        or data["client"] != settings.LINKEDIN_CLIENT_ID
    ):
        raise conflict()
    return oauth.Tokens(data, row["expires_at"], row["refresh_until"])


def summary(row):
    if not row or row["state"] != "connected":
        return {"status": row["state"] if row else "disconnected", "refresh_available": False}
    now = row["current_time_utc"]
    return dict(
        status="expired" if row["expires_at"] <= now else "connected",
        expires_at=row["expires_at"],
        refresh_available=bool(row["refresh_until"] and row["refresh_until"] > now),
    )


async def manage(db, actor, operation, *, expected_version=None):
    """رزرو کوتاه‌مدت برای جلوگیری از چند تمدید موازی و بازگشت اتصال قطع‌شده."""
    oauth.configured()
    lease = uuid4()
    async with account(db, actor) as row:
        if not row or row["state"] != "connected":
            raise HTTPException(409, "اتصال مجدد به لینکدین لازم است.")
        info = summary(row)
        if expected_version is not None and row["version"] != expected_version:
            return info
        if operation == "refresh" and not info["refresh_available"]:
            raise HTTPException(409, "امکان تمدید وجود ندارد. دوباره متصل شوید.")
        if row["busy_until"] and row["busy_until"] > row["current_time_utc"]:
            if expected_version is not None:
                raise RefreshInProgress()
            raise conflict()
        tokens = read(row)
        await change(db, row, operation + "_started", "busy=:lease,busy_until=now()+interval '60 seconds'", lease=lease)
    updated = None
    try:
        async with asyncio.timeout(25):
            if operation == "refresh":
                updated = await oauth.exchange(old=tokens)
                result = "refreshed"
            else:
                result = await oauth.inspect_token(tokens.payload["access"])
    except oauth.InvalidGrant:
        result = "revoked" if operation == "refresh" else "failed"
    except (oauth.ProviderError, TimeoutError):
        result = "failed"
    async with account(db, actor) as row:
        if not row or row["busy"] != lease:
            raise conflict()
        if updated:
            await save(db, row, updated, "refreshed")
        elif result == "revoked":
            await clear(db, row, result)
        else:
            sql = "busy=NULL,busy_until=NULL"
            if result == "expired":
                sql += ",expires_at=least(expires_at,clock_timestamp())"
            await change(db, row, "verified" if result == "connected" else result, sql)
    if result == "failed":
        raise unavailable()
    async with account(db, actor) as row:
        return summary(row)


class RefreshInProgress(Exception):
    """فراخوانندهٔ داخلی باید نتیجهٔ تمدید قبلی را دوباره از دیتابیس بخواند."""
