"""ارتباط فقط با نقاط ثابت OAuth و کلیدهای عمومی لینکدین."""

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit

import httpx
from jose import jwt
from fastapi import HTTPException

from app.core.config import settings

ISSUER = "https://www.linkedin.com/oauth"
AUTHORIZE = ISSUER + "/v2/authorization"
TOKEN = ISSUER + "/v2/accessToken"
INSPECT = ISSUER + "/v2/introspectToken"
JWKS = ISSUER + "/openid/jwks"
SCOPES = frozenset({"openid", "profile", "email"})


class ProviderError(Exception):
    """خطای پاک‌سازی‌شده، بدون نشانی بازگشت یا محتوای پیام سرویس."""


class InvalidGrant(ProviderError):
    pass


@dataclass(frozen=True)
class Tokens:
    payload: dict = field(repr=False)
    expires_at: datetime
    refresh_until: datetime | None


def configured():
    try:
        uri = urlsplit(settings.LINKEDIN_REDIRECT_URI)
        port = uri.port
    except ValueError:
        raise HTTPException(503, "نشانی بازگشت لینکدین معتبر نیست.") from None
    if not (
        settings.LINKEDIN_CLIENT_ID.strip()
        and settings.LINKEDIN_CLIENT_SECRET.get_secret_value().strip()
        and uri.hostname
        and port != 0
        and uri.scheme == "https"
        and not uri.username
        and not uri.password
        and not uri.query
        and not uri.fragment
        and uri.path == settings.API_V1_PREFIX + "/integrations/linkedin/callback/"
    ):
        raise HTTPException(503, "تنظیمات اتصال لینکدین کامل نیست.")


def authorization_url(state, nonce):
    return (
        AUTHORIZE
        + "?"
        + urlencode(
            dict(
                client_id=settings.LINKEDIN_CLIENT_ID,
                redirect_uri=settings.LINKEDIN_REDIRECT_URI,
                response_type="code",
                scope="openid profile email",
                state=state,
                nonce=nonce,
            )
        )
    )


async def request(client: httpx.AsyncClient, url: str, **fields):
    try:
        if url == JWKS:
            response = await client.get(JWKS)
        else:
            response = await client.post(
                url,
                data={
                    **fields,
                    "client_id": settings.LINKEDIN_CLIENT_ID,
                    "client_secret": settings.LINKEDIN_CLIENT_SECRET.get_secret_value(),
                },
            )
        data = response.json()
        if not isinstance(data, dict):
            raise ProviderError()
        if response.status_code in (400, 401) and data.get("error") == "invalid_grant":
            raise InvalidGrant()
        if response.status_code != 200 or "error" in data:
            raise ProviderError()
        return data
    except (httpx.HTTPError, ValueError):
        raise ProviderError() from None


async def subject(client, encoded, access, nonce, previous=None):
    if not isinstance(encoded, str) or len(encoded) > 16384 or encoded.count(".") != 2:
        raise ProviderError()
    keys = (await request(client, JWKS)).get("keys")
    try:
        header = jwt.get_unverified_header(encoded)
        if header.get("alg") != "RS256" or not header.get("kid") or not isinstance(keys, list):
            raise ProviderError()
        (key,) = [
            k
            for k in keys
            if k["kid"] == header["kid"]
            and k["kty"] == "RSA"
            and k.get("use", "sig") == "sig"
            and k.get("alg", "RS256") == "RS256"
        ]
        claims = jwt.decode(
            encoded,
            key,
            algorithms=["RS256"],
            issuer=ISSUER,
            audience=settings.LINKEDIN_CLIENT_ID,
            access_token=access,
            options={
                "require_exp": True,
                "require_iat": True,
                "require_sub": True,
                "require_aud": True,
                "require_iss": True,
            },
        )
        now = time.time()
        sub = claims["sub"]
        if (
            not isinstance(sub, str)
            or not sub.strip()
            or len(sub) > 255
            or type(claims["iat"]) is not int
            or type(claims["exp"]) is not int
            or not now - 600 <= claims["iat"] <= now + 60
            or claims["exp"] <= now
            or claims["exp"] <= claims["iat"]
            or claims["aud"] not in (settings.LINKEDIN_CLIENT_ID, [settings.LINKEDIN_CLIENT_ID])
            or claims.get("azp", settings.LINKEDIN_CLIENT_ID) != settings.LINKEDIN_CLIENT_ID
            or (nonce is not None and claims.get("nonce") != nonce)
            or (previous and previous != sub)
        ):
            raise ProviderError()
        return sub
    except Exception:
        raise ProviderError() from None


def deadline(start, seconds):
    if type(seconds) is not int or not 0 < seconds <= 315360000:
        raise ProviderError()
    return start + timedelta(seconds=seconds)


def client():
    timeout = httpx.Timeout(settings.LINKEDIN_HTTP_TIMEOUT, connect=settings.LINKEDIN_CONNECT_TIMEOUT)
    return httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False)


async def exchange(*, code=None, nonce=None, old: Tokens | None = None):
    started = datetime.now(timezone.utc)
    if old:
        form = dict(grant_type="refresh_token", refresh_token=old.payload["refresh"])
    else:
        if not code or not nonce:
            raise ProviderError()
        form = dict(grant_type="authorization_code", code=code, redirect_uri=settings.LINKEDIN_REDIRECT_URI)
    async with client() as http:
        data = await request(http, TOKEN, **form)
        access = data.get("access_token")
        if (
            not isinstance(access, str)
            or not access.strip()
            or str(data.get("token_type", "Bearer")).lower() != "bearer"
        ):
            raise ProviderError()
        scope = data.get("scope")
        if "scope" in data and not isinstance(scope, str):
            raise ProviderError()
        scopes = (
            set(scope.replace(",", " ").split())
            if isinstance(scope, str)
            else set(old.payload["scopes"]) if old else SCOPES
        )
        allowed = set(old.payload["scopes"]) if old else SCOPES
        if "openid" not in scopes or not scopes.issubset(allowed):
            raise ProviderError()
        prior = old.payload["sub"] if old else None
        sub = prior
        if not old or "id_token" in data:
            sub = await subject(http, data.get("id_token"), access, nonce, prior)
        end = deadline(started, data.get("expires_in"))
        refresh = data.get("refresh_token", old.payload.get("refresh") if old else None)
        until = old.refresh_until if old else None
        if refresh is not None:
            if not isinstance(refresh, str) or not refresh.strip():
                raise ProviderError()
            if "refresh_token_expires_in" in data:
                offered = deadline(started, data["refresh_token_expires_in"])
                until = min(until, offered) if until else offered
            if not until:
                refresh = None
        return Tokens(
            dict(access=access, refresh=refresh, sub=sub, scopes=sorted(scopes), client=settings.LINKEDIN_CLIENT_ID),
            end,
            until if refresh else None,
        )


async def inspect_token(access):
    async with client() as http:
        data = await request(http, INSPECT, token=access)
    if (
        type(data.get("active")) is not bool
        or data.get("client_id", settings.LINKEDIN_CLIENT_ID) != settings.LINKEDIN_CLIENT_ID
    ):
        raise ProviderError()
    if data["active"]:
        return "connected"
    return "expired" if data.get("status") == "expired" else "revoked"
