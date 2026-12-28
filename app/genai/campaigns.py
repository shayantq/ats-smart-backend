"""Generate generic copy from two enums. Recipient data is merged only locally."""

import asyncio
import json
import logging
import os
import re
from decimal import Decimal
from pathlib import Path

import httpx
from dotenv import dotenv_values
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

from app.core.config import settings
from app.genai.gapgpt import API, GapGPT
from app.schemas.campaigns import Idea, Message


class Copy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    subject: str
    body: str


def validate(content):
    result = Copy.model_validate_json(content)
    data = result.subject + " " + result.body
    if (
        "{{name}}" not in result.body
        or "{{organization}}" not in result.body
        or re.search(r"[@<>]|https?:|www\.|\d|تضمین|حقوق|جنسیت|قومیت|وعده|استخدام قطعی", data, re.I)
        or any(len(re.findall("[آ-ی]", field)) < 5 for field in (result.subject, result.body))
    ):
        raise ValueError("invalid_copy")
    return Message(subject=result.subject, body=result.body)


async def generate(idea: Idea, actor, store):
    conf = dotenv_values(Path(__file__).resolve().parents[2] / "secrets/gapgpt.env", interpolate=False)
    key = os.getenv("GAPGPT_API_KEY") or conf.get("GAPGPT_API_KEY")
    model = os.getenv("GAPGPT_MODEL") or conf.get("GAPGPT_MODEL") or settings.GAPGPT_MODEL
    if not key or model != "gpt-5-nano":
        raise HTTPException(503, "تنظیمات تولید متن در دسترس نیست.")
    cache = f"campaign:copy:v1:{actor.tenant}:{idea.goal}:{idea.tone}"
    goal = {
        "news": "خبرنامهٔ استخدام",
        "opportunities": "معرفی فرصت شغلی",
        "community": "حفظ ارتباط حرفه‌ای",
    }[idea.goal]
    tone = {"formal": "رسمی", "friendly": "صمیمی"}[idea.tone]
    try:
        existing = await store.get(cache)
        if existing:
            return dict(**validate(existing).model_dump(), cached=True)
        if not await store.set(f"campaign:generate:{actor.tenant}", 1, nx=True, ex=30):
            raise HTTPException(429, "درخواست قبلی در حال پردازش است. کمی بعد دوباره تلاش کنید.")
        # A second tab must not issue another paid request after the rate window expires.
        if not await store.set(cache + ":flight", 1, nx=True, ex=65):
            raise HTTPException(429, "پیشنهاد در حال آماده‌سازی است. کمی بعد دوباره تلاش کنید.")
        async with (
            asyncio.timeout(55),
            httpx.AsyncClient(timeout=45, trust_env=False, follow_redirects=False) as client,
        ):
            service = GapGPT(client, store, key, allow_nano=True)
            try:
                catalog = await service.discover()
            except httpx.TransportError:
                # Only replay read-only discovery, never an ambiguous billable POST.
                catalog = await service.discover()
            if model not in catalog["eligible"]:
                raise ValueError("unknown_price")
            prompt = (
                "برای یک کمپین آزمایشی به فارسی یک موضوع کوتاه و یک متن ساده بنویس. "
                "متن حتماً شامل دو عبارت دقیق {{name}} برای نام کارجو و {{organization}} برای نام سازمان باشد. "
                "هیچ واقعیت، نام، عدد، تعهد، نشانی تماس، لینک، ویژگی شخصی، برچسب HTML یا مزیتی نساز. "
                "از مخاطب برای ادامه ارتباط دعوت کن. هدف: " + goal + " لحن: " + tone
            )
            response = await client.post(
                API + "/chat/completions",
                headers={"Authorization": "Bearer " + key},
                json={
                    "model": model,
                    "reasoning_effort": "minimal",
                    "max_completion_tokens": 700,
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"name": "campaign", "strict": True, "schema": Copy.model_json_schema()},
                    },
                },
            )
            response.raise_for_status()
            data = response.json()
            choice = data["choices"][0]
            if data["model"] != model or choice["finish_reason"] != "stop":
                raise ValueError("provider")
            result = validate(choice["message"]["content"])
            usage = data.get("usage") or {}
            cost = Decimal(str(usage["cost"])) if usage.get("cost") is not None else None
            try:
                await store.set(cache, json.dumps(result.model_dump(exclude={"theme"})), ex=3600)
            except Exception:
                logging.getLogger(__name__).warning("campaign_copy_cache_write_failed")
            return dict(**result.model_dump(), cached=False, tokens=usage.get("total_tokens"), cost=cost)
    except HTTPException:
        raise
    except Exception as exc:
        logging.getLogger(__name__).warning("campaign_copy_failure type=%s", type(exc).__name__)
        raise HTTPException(503, "پیشنهاد معتبر دریافت نشد. متن را دستی وارد کنید یا دوباره تلاش کنید.") from None
