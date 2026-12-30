"""
نقطه ورود اصلی پلتفرم ATS Smart - بک‌اند
معماری: FastAPI (Async)
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from app.core.config import settings
from app.core.linkedin_api import pool as linkedin_pool
from app.core.crypto import validate_keys
from app.core.limiter import limiter
from app.core.metrics import setup_metrics
from app.core.redis_client import check_redis_connection, close_redis_connection
from app.core.tenancy import TenantContextMiddleware
from app.routers import (
    admin,
    analytics,
    applications,
    auth,
    candidates,
    candidate_crm,
    dossier_review,
    genai,
    health,
    internal,
    interviews,
    pool_crm,
    talent_pools,
    pool_consent,
    interview_rooms,
    jobs,
    linkedin,
    sourcing,
    notifications,
    recommendations,
    ops,
    resumes,
    tenants,
)

from app.tasks.mentions import mention_dispatcher
from app.routers import invitations
from app.routers import campaigns
from app.routers import referrals
from app.routers import referral_rewards
from app.routers import campaign_mail

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # اتصال به Redis پیش از آماده شدن کامل سرور بررسی می‌شود تا وضعیتش در
    # لاگ‌های سرور واضح باشد؛ در دسترس نبودن Redis باعث توقف بالا آمدن سرور
    # نمی‌شود (فقط کش/صف موقتاً غیرفعال می‌مانند)، چون وابستگی حیاتی API نیست.
    # حریم خصوصی: بدون کلید رمزنگاری داده‌های شخصی، API بالا نمی‌آید (به‌جای نوشتن داده‌ی رمزنشده یا
    # خطای دیرهنگام روی اولین درخواست) — app/core/crypto.py
    validate_keys()
    await check_redis_connection()
    try:
        async with linkedin_pool() as linkedin_http, mention_dispatcher():
            app.state.linkedin_http = linkedin_http
            yield
    finally:
        await close_redis_connection()


app = FastAPI(
    title=settings.PROJECT_NAME,
    description="سیستم هوشمند جذب و استخدام و تحلیل رزومه",
    version="0.1.0",
    swagger_ui_parameters={"withCredentials": True},
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.FRONTEND_ORIGIN],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.state.limiter = limiter


def handle_rate_limit(request: Request, exc: Exception):
    if not isinstance(exc, RateLimitExceeded):
        raise exc
    return _rate_limit_exceeded_handler(request, exc)


app.add_exception_handler(RateLimitExceeded, handle_rate_limit)
app.add_middleware(SlowAPIMiddleware)

# چندمستاجری: سازمان کاربر از توکن JWT استخراج و روی Context درخواست قرار می‌گیرد؛ هر تراکنش
# دیتابیس همین درخواست با آن نقش ats_app و متغیرهای RLS را می‌گیرد — بنگرید app/core/tenancy.py
app.add_middleware(TenantContextMiddleware)

# فایل رزومه عمومی نیست؛ /resumes/{id}/file پس از احراز هویت و RLS آن را می‌دهد.

app.include_router(invitations.router, prefix=settings.API_V1_PREFIX)
app.include_router(campaigns.router, prefix=settings.API_V1_PREFIX)
app.include_router(referrals.router, prefix=settings.API_V1_PREFIX)
app.include_router(referral_rewards.router, prefix=settings.API_V1_PREFIX)
app.include_router(campaign_mail.router, prefix=settings.API_V1_PREFIX)
app.include_router(health.router, prefix=settings.API_V1_PREFIX)
app.include_router(auth.router, prefix=f"{settings.API_V1_PREFIX}/auth")
app.include_router(admin.router, prefix=f"{settings.API_V1_PREFIX}/admin")
app.include_router(jobs.router, prefix=f"{settings.API_V1_PREFIX}/jobs")
app.include_router(applications.router, prefix=f"{settings.API_V1_PREFIX}/applications")
app.include_router(dossier_review.router, prefix=f"{settings.API_V1_PREFIX}/dossiers")
app.include_router(resumes.router, prefix=f"{settings.API_V1_PREFIX}/resumes")
app.include_router(candidates.router, prefix=f"{settings.API_V1_PREFIX}/candidates")
app.include_router(candidate_crm.router, prefix=settings.API_V1_PREFIX)
app.include_router(interviews.router, prefix=f"{settings.API_V1_PREFIX}/interviews")
app.include_router(pool_crm.router, prefix=f"{settings.API_V1_PREFIX}/talent-pools")
app.include_router(talent_pools.router, prefix=f"{settings.API_V1_PREFIX}/talent-pools")
app.include_router(linkedin.router, prefix=f"{settings.API_V1_PREFIX}/integrations/linkedin")
app.include_router(sourcing.router, prefix=settings.API_V1_PREFIX)
app.include_router(pool_consent.router, prefix=f"{settings.API_V1_PREFIX}/pool-consent")
app.include_router(recommendations.router, prefix=f"{settings.API_V1_PREFIX}/talent-recommendations")
app.include_router(interview_rooms.router, prefix=f"{settings.API_V1_PREFIX}/interview-rooms")
app.include_router(analytics.router, prefix=f"{settings.API_V1_PREFIX}/analytics")
app.include_router(notifications.router, prefix=f"{settings.API_V1_PREFIX}/notifications")
app.include_router(ops.router, prefix=f"{settings.API_V1_PREFIX}/ops")
app.include_router(genai.router, prefix=f"{settings.API_V1_PREFIX}/genai")
app.include_router(tenants.router, prefix=f"{settings.API_V1_PREFIX}/tenant")
# مسیرهای سرویس‌به‌سرویس (Zero-Trust): فقط از داخل شبکه و با توکن سرویس — app/routers/internal.py
app.include_router(internal.router, prefix=f"{settings.API_V1_PREFIX}/internal")

# متریک‌های Prometheus (GET /metrics) — عمداً آخرین Middleware اضافه می‌شود تا
# بیرونی‌ترین لایه باشد و پاسخ‌های CORS/Rate Limit (429) را هم بشمارد.
# بنگرید app/core/metrics.py
setup_metrics(app)


@app.get("/", tags=["Root"])
async def root() -> dict:
    return {"message": f"{settings.PROJECT_NAME} API is running."}
