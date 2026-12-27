"""ارتباط خواندنی با پروفایل صاحب اتصال. مقصد و دامنهٔ دسترسی از درخواست کاربر گرفته نمی‌شوند."""

import asyncio
import json
import logging
import math
import random
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256

import httpx
from fastapi import HTTPException
from prometheus_client import Counter, Histogram
from redis.exceptions import RedisError

from app.core import linkedin_connections as store, linkedin_oauth as oauth
from app.core.config import settings
from app.core.redis_client import get_redis_client
from app.core.talent_pools import Actor
from app.core.tenancy import get_tenant_context
from app.schemas.linkedin import LinkedInProfile, map_userinfo

USERINFO = "https://api.linkedin.com/v2/userinfo"
logger = logging.getLogger("ats_smart.linkedin")
REQUESTS = Counter("ats_linkedin_userinfo_total", "نتیجهٔ درخواست پروفایل", ["outcome"])
LATENCY = Histogram("ats_linkedin_userinfo_seconds", "زمان پاسخ لینکدین")
RETRYABLE = {408, 429, 500, 502, 503, 504}


def observe(result: str, attempt: int):
    REQUESTS.labels(result).inc()
    logger.info(
        "linkedin_userinfo outcome=%s attempt=%d",
        result,
        attempt,
        extra={"outcome": result, "attempt": attempt, "operation": "userinfo"},
    )


def retry_after(header: str | None) -> int | None:
    if not header:
        return None
    header = header.strip()
    if re_seconds(header):
        return min(int(header), 2147483647)
    try:
        date = parsedate_to_datetime(header)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(0, math.ceil(date.timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def re_seconds(value: str):
    return value.isascii() and value.isdigit() and len(value) <= 15


def later(status, seconds):
    return HTTPException(
        status,
        "موقتاً امکان دریافت اطلاعات لینکدین نیست. کمی بعد دوباره تلاش کنید.",
        headers={"Retry-After": str(max(1, math.ceil(seconds))), "Cache-Control": "no-store"},
    )


def reconnect():
    return HTTPException(409, "لطفاً دوباره به لینکدین متصل شوید.")


def forbidden():
    return HTTPException(403, "مجوز لازم برای دریافت این اطلاعات از لینکدین وجود ندارد.")


def pool():
    return httpx.AsyncClient(
        limits=httpx.Limits(
            max_connections=settings.LINKEDIN_POOL_SIZE, max_keepalive_connections=settings.LINKEDIN_POOL_SIZE
        ),
        timeout=httpx.Timeout(settings.LINKEDIN_HTTP_TIMEOUT, connect=settings.LINKEDIN_CONNECT_TIMEOUT),
        trust_env=False,
        follow_redirects=False,
    )


async def rate(actor: Actor, *, cooldown=0, status=429):
    """سهمیهٔ عضو، سازمان و برنامه در Redis بین پردازه‌ها مشترک است."""
    cache = get_redis_client()
    prefix = "li:userinfo:" + sha256(settings.LINKEDIN_CLIENT_ID.encode()).hexdigest()[:20]
    tenant = f"{prefix}:{actor.tenant}"
    member = f"{tenant}:{actor.user}"
    block = member + ":retry:"
    try:
        async with asyncio.timeout(2):
            if cooldown:
                async with cache.pipeline(transaction=True) as pipe:
                    key = block + str(status)
                    pipe.set(key, 1, ex=cooldown, nx=True)
                    pipe.expire(key, cooldown, gt=True)
                    await pipe.execute()
                return
            async with cache.pipeline(transaction=True) as pipe:
                for code in (429, 503, 504):
                    pipe.pttl(block + str(code))
                waits = await pipe.execute()
            if max(waits) > 0:
                raise later((429, 503, 504)[waits.index(max(waits))], max(waits) / 1000)
            for key, limit in (
                (member, settings.LINKEDIN_MEMBER_RPM),
                (tenant, settings.LINKEDIN_TENANT_RPM),
                (prefix, settings.LINKEDIN_APP_RPM),
            ):
                async with cache.pipeline(transaction=True) as pipe:
                    pipe.incr(key)
                    pipe.expire(key, 60, nx=True)
                    pipe.ttl(key)
                    count, _, remaining = await pipe.execute()
                if count > limit:
                    raise later(429, remaining)
    except (RedisError, TimeoutError):
        observe("limiter_unavailable", 0)
        raise later(503, 2) from None


async def fetch(http: httpx.AsyncClient, token: str):
    if not token.isascii() or not token.isprintable() or " " in token:
        raise reconnect()
    req = http.build_request(
        "GET",
        USERINFO,
        headers={"Authorization": "Bearer " + token, "Accept": "application/json", "Accept-Encoding": "identity"},
    )
    # اتصال HTTP مشترک است، کوکی سرویس نباید بین دو عضو منتقل شود.
    req.headers.pop("cookie", None)
    async with asyncio.timeout(settings.LINKEDIN_HTTP_TIMEOUT):
        response = await http.send(req, stream=True, follow_redirects=False)
        try:
            if response.status_code != 200:
                return response.status_code, retry_after(response.headers.get("Retry-After")), None
            if (
                response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
                or response.headers.get("content-encoding", "identity").lower() != "identity"
            ):
                raise store.unavailable()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > 65536:
                    raise store.unavailable()
                body.extend(chunk)
            try:
                data = json.loads(body)
            except (ValueError, RecursionError):
                raise store.unavailable() from None
            if not isinstance(data, dict):
                raise store.unavailable()
            return 200, None, data
        finally:
            await response.aclose()


async def renew(db, actor, version):
    # اجارهٔ مشترک PostgreSQL مانع استفادهٔ موازی از یک refresh token می‌شود.
    end = time.monotonic() + 26
    while True:
        try:
            info = await store.manage(db, actor, "refresh", expected_version=version)
            if info["status"] != "connected":
                raise reconnect()
            return
        except store.RefreshInProgress:
            if time.monotonic() >= end:
                raise later(503, 2) from None
            await asyncio.sleep(0.25)


async def profile(db, actor: Actor, http: httpx.AsyncClient) -> LinkedInProfile:
    ctx = get_tenant_context()
    if ctx.scope != "tenant" or ctx.tenant_id != actor.tenant or ctx.user_id != actor.user:
        raise forbidden()
    oauth.configured()
    refreshed = False
    retries = 0
    subject = None
    while True:
        async with store.account(db, actor) as row:
            if not row or row["state"] != "connected":
                raise reconnect()
            tokens = store.read(row)
            info = store.summary(row)
            version = row["version"]
            if subject is not None and subject != tokens.payload["sub"]:
                raise store.conflict()
            subject = tokens.payload["sub"]
            scopes = set(tokens.payload["scopes"])
            if "openid" not in scopes:
                raise forbidden()
        if info["status"] == "expired":
            if refreshed or not info["refresh_available"]:
                raise reconnect()
            await renew(db, actor, version)
            refreshed = True
            continue
        try:
            await rate(actor)
        except HTTPException as error:
            if error.status_code == 429:
                observe("rate_limited", retries + 1)
            raise
        start = time.monotonic()
        try:
            status, wait, data = await fetch(http, tokens.payload["access"])
        except (httpx.TimeoutException, TimeoutError):
            status, wait, data = 504, None, None
        except (httpx.NetworkError, httpx.RemoteProtocolError):
            status, wait, data = 503, None, None
        except httpx.HTTPError:
            observe("protocol_error", retries + 1)
            raise store.unavailable() from None
        except HTTPException:
            observe("invalid_response", retries + 1)
            raise
        finally:
            LATENCY.observe(time.monotonic() - start)
        observe(str(status), retries + 1)
        if status == 200:
            if not data or data.get("sub") != subject:
                observe("subject_mismatch", retries + 1)
                raise store.unavailable()
            result = map_userinfo(data, scopes)
            async with store.account(db, actor) as current:
                if not current or current["version"] != version or store.summary(current)["status"] != "connected":
                    raise store.conflict()
                await store.audit(db, current, "profile_read")
            return result
        if status == 401:
            if info["refresh_available"] and not refreshed:
                await renew(db, actor, version)
                refreshed = True
                continue
            async with store.account(db, actor) as current:
                if current and current["version"] == version:
                    await store.clear(db, current, "revoked")
            raise reconnect()
        if status == 403:
            raise forbidden()
        if status not in RETRYABLE:
            raise store.unavailable()
        delay = max(wait or 0, settings.LINKEDIN_BACKOFF_SECONDS * 2**retries * random.uniform(1, 1.25))
        failure = status if status in (429, 504) else 503
        if wait or status == 429:
            delay = math.ceil(delay)
            await rate(actor, cooldown=delay, status=failure)
        if retries >= settings.LINKEDIN_MAX_RETRIES or delay > settings.LINKEDIN_RETRY_WAIT_LIMIT:
            raise later(failure, delay)
        retries += 1
        await asyncio.sleep(delay)
