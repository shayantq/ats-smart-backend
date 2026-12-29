"""
لایه‌ی کنترل دسترسی (RBAC):
- get_current_user: توکن را از هدر Authorization می‌خواند، اعتبارسنجی می‌کند و کاربر را برمی‌گرداند.
  نشست صادرکننده‌ی توکن (Claim «sid») باید هنوز در Redis وجود داشته باشد — نشست باطل‌شده = 401 فوری،
  حتی پیش از انقضای access_token (بنگرید app/core/sessions.py).
  برای کاهش بار دیتابیس، اطلاعات کاربر با استفاده از یک Cache روی Redis (که در هر
  درخواست محافظت‌شده تکرار می‌شود) موقتاً نگه داشته می‌شود.
- require_roles: یک Dependency Factory که مسیر را فقط به نقش‌های مشخص‌شده باز می‌گذارد.
"""

import uuid

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import get_cached_json, set_cached_json
from app.core.security import decode_token
from app.core.sessions import SessionStoreUnavailable, touch_session
from app.db.session import get_db
from app.models import User

# auto_error=False عمداً غیرفعال شده: می‌خواهیم خودمان دقیقاً کد 401 برگردانیم
# (رفتار پیش‌فرض HTTPBearer برای عدم ارسال توکن، کد 403 است که با معیار پذیرش تسک همخوانی ندارد)
bearer_scheme = HTTPBearer(auto_error=False)

# مدت اعتبار کش نشست کاربر: عمداً کوتاه‌تر از عمر access_token است تا اگر نقش یا
# وضعیت فعال بودن یک کاربر تغییر کرد (مثلاً توسط ادمین)، این تغییر خیلی زود
# (حداکثر بعد از این بازه) روی درخواست‌های بعدی همان کاربر اعمال شود.
USER_SESSION_CACHE_TTL_SECONDS = 300

CANDIDATE_ROLE = "Candidate"


def _session_cache_key(user_id: uuid.UUID) -> str:
    return f"session:user:{user_id}"


async def get_session_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """
    این Dependency روی هر مسیر محافظت‌شده قرار می‌گیرد و پیش از اجرای خودِ endpoint,
    توکن کاربر را رمزگشایی کرده و کاربر متناظرش را برمی‌گرداند.
    اگر توکن نبود، نامعتبر بود، یا کاربرش پیدا نشد -> خطای 401.

    برای کاهش تعداد کوئری‌های تکراری به دیتابیس (چون این Dependency در تقریباً
    هر درخواست محافظت‌شده اجرا می‌شود)، ابتدا کش Redis چک می‌شود؛ فقط در نبود
    کش (یا در دسترس نبودن Redis) از دیتابیس خوانده و دوباره کش می‌شود.
    """
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="توکن معتبر ارسال نشده یا منقضی شده است.",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if credentials is None:
        raise unauthorized

    try:
        payload = decode_token(credentials.credentials)
    except JWTError:
        raise unauthorized

    # فقط access_token اجازه‌ی دسترسی به منابع را دارد (refresh_token برای این کار نیست)
    if payload.get("type") != "access":
        raise unauthorized

    user_id = payload.get("sub")
    if user_id is None:
        raise unauthorized

    try:
        user_uuid = uuid.UUID(user_id)
    except ValueError:
        raise unauthorized

    token_tenant = payload.get("tid")

    # توکن بدون نشست (صادرشده پیش از مدیریت نشست‌ها) یا نشست باطل/منقضی → ورود دوباره
    session_id = payload.get("sid")
    if not session_id:
        raise unauthorized
    try:
        if not await touch_session(session_id):
            raise unauthorized
    except SessionStoreUnavailable:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="سرویس نشست موقتاً در دسترس نیست.")

    cache_key = _session_cache_key(user_uuid)
    cached_user = await get_cached_json(cache_key)
    if cached_user is not None and "tenant_id" in cached_user:
        tenant_id = cached_user["tenant_id"]
        user = User(
            id=uuid.UUID(cached_user["id"]),
            email=cached_user["email"],
            role=cached_user["role"],
            is_active=cached_user["is_active"],
            tenant_id=uuid.UUID(tenant_id) if tenant_id else None,
        )
    else:
        result = await db.execute(select(User).where(User.id == user_uuid))
        user = result.scalar_one_or_none()

        if user is None:
            raise unauthorized

        await set_cached_json(
            cache_key,
            {
                "id": str(user.id),
                "email": user.email,
                "role": user.role,
                "is_active": user.is_active,
                "tenant_id": str(user.tenant_id) if user.tenant_id else None,
            },
            ttl_seconds=USER_SESSION_CACHE_TTL_SECONDS,
        )

    _ensure_token_tenant_matches(user, token_tenant, unauthorized)
    return user


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Keep referral-only identities outside legacy recruiting routes, including sockets."""
    user = await get_session_user(credentials, db)
    if user.role in ("Employee", "Finance"):
        raise HTTPException(403, "دسترسی به پرونده‌های استخدامی مجاز نیست.")
    return user


def _ensure_token_tenant_matches(user: User, token_tenant: str | None, unauthorized: HTTPException) -> None:
    """
    سازمان داخل توکن (Claim «tid» — همان که TenantContextMiddleware روی Context دیتابیس گذاشته)
    باید دقیقاً سازمان فعلی کاربر باشد: کارمند بدون سازمان، توکن قدیمی بدون tid، یا کاربری که به
    سازمان دیگری منتقل شده → 401 (ورود دوباره). کارجو هرگز tid ندارد.
    """
    expected = str(user.tenant_id) if user.tenant_id else None
    if user.role == CANDIDATE_ROLE:
        if token_tenant is not None:
            raise unauthorized
        return
    if expected is None or token_tenant != expected:
        raise unauthorized


async def get_current_session_id(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    current_user: User = Depends(get_session_user),
) -> str:
    """شناسه‌ی نشستِ همین درخواست (برای «نشست فعلی» در فهرست نشست‌ها و خروج). توکن قبلاً اعتبارسنجی شده."""
    if credentials is None:
        raise HTTPException(401, "ورود به حساب لازم است.")
    return decode_token(credentials.credentials)["sid"]


def require_roles(*allowed_roles: str):
    """
    Dependency Factory برای محدود کردن یک مسیر به نقش‌های مشخص.

    نمونه‌ی استفاده:
        @router.get("/stats", dependencies=[Depends(require_roles("Admin"))])
    """

    async def _role_checker(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="شما اجازه‌ی دسترسی به این بخش را ندارید.",
            )
        return current_user

    return _role_checker
