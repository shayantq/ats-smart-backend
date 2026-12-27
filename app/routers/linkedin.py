"""اتصال کاربر سازمانی به حساب خودش. هیچ توکنی به مرورگر برنمی‌گردد."""

import asyncio
import hashlib
import json
import re
import secrets
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from redis.exceptions import RedisError

from app.core import linkedin_connections as store, linkedin_oauth as oauth, sessions
from app.core import linkedin_api
from app.schemas.linkedin import LinkedInProfile
from app.core.deps import get_current_session_id
from app.core.limiter import limiter
from app.core.talent_pools import Actor
from app.routers.talent_pools import DB, Manager

router = APIRouter(tags=["اتصال لینکدین"])
Session = Annotated[str, Depends(get_current_session_id)]
COOKIE = "__Host-ats-linkedin"
TTL = 600
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}


def invalid():
    return HTTPException(400, "درخواست اتصال نامعتبر یا منقضی شده است.", headers=HEADERS)


def offline():
    return HTTPException(503, "نشست اتصال در دسترس نیست.", headers=HEADERS)


def key(state, binding):
    return "linkedin:state:" + hashlib.sha256(f"{state}.{binding}".encode()).hexdigest()


async def live(sid, actor):
    try:
        if not await sessions.session_belongs_to(sid, actor.user, actor.tenant):
            raise invalid()
    except sessions.SessionStoreUnavailable:
        raise offline() from None


@router.get("/connect/")
@limiter.limit("10/minute")
async def connect(
    request: Request,
    response: Response,
    db: DB,
    actor: Manager,
    sid: Session,
    mode: Literal["redirect", "json", "browser"] = "redirect",
):
    oauth.configured()
    await live(sid, actor)
    state, binding, nonce = (secrets.token_urlsafe(32) for _ in range(3))
    attempt = uuid4()
    record = json.dumps(
        dict(
            tenant=str(actor.tenant),
            user=str(actor.user),
            sid=sid,
            nonce=nonce,
            attempt=str(attempt),
            browser=mode == "browser",
        )
    )
    try:
        if not await sessions.get_redis_client().set(key(state, binding), record, ex=TTL, nx=True):
            raise offline()
    except RedisError:
        raise offline() from None
    async with store.account(db, actor, create=True) as row:
        await store.change(db, row, "started", "attempt=:attempt", attempt=attempt)
    url = oauth.authorization_url(state, nonce)
    if mode == "browser":
        try:
            await sessions.get_redis_client().set("linkedin:launch:" + key("", binding), url, ex=60)
        except RedisError:
            raise offline() from None
    result = (
        JSONResponse({"ready": True}, headers=HEADERS)
        if mode == "browser"
        else (
            JSONResponse({"authorization_url": url}, headers=HEADERS)
            if mode == "json"
            else RedirectResponse(url, status_code=302, headers=HEADERS)
        )
    )
    result.set_cookie(COOKIE, binding, secure=True, httponly=True, samesite="lax", path="/", max_age=TTL)
    return result


@router.get("/launch/")
async def launch(request: Request):
    binding = request.cookies.get(COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", binding):
        raise invalid()
    try:
        url = await sessions.get_redis_client().getdel("linkedin:launch:" + key("", binding))
    except RedisError:
        raise offline() from None
    if isinstance(url, bytes):
        url = url.decode()
    if not url or not url.startswith(oauth.AUTHORIZE + "?"):
        raise invalid()
    return RedirectResponse(url, status_code=302, headers=HEADERS)


def back(outcome):
    result = RedirectResponse("/#sourcing-" + outcome, status_code=303, headers=HEADERS)
    result.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return result


@router.get("/callback/", response_class=HTMLResponse)
@limiter.limit("30/minute")
async def callback(request: Request, response: Response, db: DB):
    oauth.configured()
    params = request.query_params
    state = params.get("state", "")
    binding = request.cookies.get(COOKIE, "")
    if (
        len(params.getlist("state")) != 1
        or not re.fullmatch(r"[A-Za-z0-9_-]{43}", state)
        or not re.fullmatch(r"[A-Za-z0-9_-]{43}", binding)
    ):
        raise invalid()
    try:
        raw = await sessions.get_redis_client().getdel(key(state, binding))
        if not raw:
            raise invalid()
        data = json.loads(raw)
        actor = Actor(UUID(data["tenant"]), UUID(data["user"]))
        attempt = UUID(data["attempt"])
    except RedisError:
        raise offline() from None
    except (ValueError, TypeError, KeyError):
        raise invalid() from None
    await live(data["sid"], actor)
    code = params.get("code", "")
    denied = "error" in params or not code or len(code) > 4096 or len(params.getlist("code")) != 1
    async with store.account(db, actor) as row:
        if not row or row["attempt"] != attempt:
            raise invalid()
        if denied:
            await store.change(db, row, "denied", "attempt=NULL")
    if denied:
        if data.get("browser"):
            return back("denied")
        raise invalid()
    try:
        async with asyncio.timeout(25):
            tokens = await oauth.exchange(code=code, nonce=data["nonce"])
    except (oauth.ProviderError, TimeoutError):
        async with store.account(db, actor) as row:
            if row and row["attempt"] == attempt:
                await store.change(db, row, "failed", "attempt=NULL")
        if data.get("browser"):
            return back("failed")
        raise store.unavailable() from None
    await live(data["sid"], actor)
    async with store.account(db, actor) as row:
        if not row or row["attempt"] != attempt:
            raise store.conflict()
        await store.save(db, row, tokens, "connected")
    if data.get("browser"):
        return back("connected")
    result = HTMLResponse(
        '<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>اتصال لینکدین</title><main><h1>حساب لینکدین متصل شد</h1>"
        "<p>می‌توانید این صفحه را ببندید و به سامانهٔ استخدام برگردید.</p></main></html>",
        headers={**HEADERS, "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"},
    )
    result.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return result


@router.get("/status/")
async def status(db: DB, actor: Manager):
    try:
        oauth.configured()
        configured = True
    except HTTPException:
        configured = False
    async with store.account(db, actor) as row:
        return {**store.summary(row), "configured": configured}


@router.get("/profile/", response_model=LinkedInProfile)
async def profile(request: Request, db: DB, actor: Manager):
    """دریافت پروفایل صاحب اتصال فعلی، بدون ایجاد یا تغییر پروندهٔ استخدام."""
    if request.query_params:
        raise HTTPException(400, "این مسیر شناسه یا نشانی پروفایل نمی‌پذیرد.")
    return await linkedin_api.profile(db, actor, request.app.state.linkedin_http)


@router.post("/refresh/")
@limiter.limit("10/minute")
async def refresh(request: Request, response: Response, db: DB, actor: Manager):
    return await store.manage(db, actor, "refresh")


@router.post("/verify/")
@limiter.limit("10/minute")
async def verify(request: Request, response: Response, db: DB, actor: Manager):
    return await store.manage(db, actor, "verify")


@router.delete("/disconnect/", status_code=204)
async def disconnect(db: DB, actor: Manager):
    async with store.account(db, actor) as row:
        if row and (row["state"] != "disconnected" or row["attempt"]):
            await store.clear(db, row, "disconnected")
