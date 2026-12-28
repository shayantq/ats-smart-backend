"""اجرای دستی آزمون محدود به نمونه‌های ساختگی. این برنامه به دیتابیس کارجویان وصل نمی‌شود."""

import asyncio
import argparse
import json
from pathlib import Path
from time import perf_counter

import httpx
from dotenv import dotenv_values
from redis import asyncio as redis

from app.core.config import settings
from app.core.rediscovery import criteria, score_profile
from app.core.semantic_matching import PAIRS, rerank, facts
from app.genai.gapgpt import EXERCISES, GapGPT


def compare(catalog=None):
    """آزمون کنترل‌شدهٔ تشخیص مهارت قابل انتقال، مستقل از کیفیت استخدام."""
    baseline = hybrid = 0
    start = perf_counter()
    examples = []
    for i, (source, target) in enumerate(EXERCISES):
        req = criteria(dict(skills_required=[target], title="Engineer", description="", required_seniority=None))
        title = "Engineer " + source if i % 2 else "Engineer"
        profile = dict(
            skills=[] if i % 2 else [source],
            skill_analysis={"experience_entries": [dict(job_title=title, is_valid=True)]},
        )
        scored = score_profile(req, profile)
        assert scored
        score, ev = scored
        expected = (source, target) in PAIRS
        baseline += bool(ev["matched_skills"]) == expected
        examples.append((req, profile, score, ev, expected))
    internal_ms = (perf_counter() - start) * 1000
    start = perf_counter()
    if catalog:
        for req, profile, score, ev, expected in examples:
            ranked = rerank([((-score, 1, 1), ev, facts(profile))], req, catalog)
            hybrid += (ranked[0][0][0] < -score) == expected
    return dict(
        total=len(examples),
        internal_transfer_hits=baseline,
        internal_ms=round(internal_ms, 3),
        hybrid_transfer_hits=hybrid if catalog else None,
        local_rerank_ms=round((perf_counter() - start) * 1000, 3) if catalog else None,
    )


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-paid-nano", action="store_true")
    options = parser.parse_args()
    conf = dotenv_values(Path(__file__).resolve().parents[1] / "secrets/gapgpt.env", interpolate=False)
    key = conf.get("GAPGPT_API_KEY")
    if not key:
        raise RuntimeError("missing_key")
    async with (
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=90) as client,
        redis.from_url(settings.REDIS_URL, decode_responses=True, socket_connect_timeout=1, socket_timeout=1) as store,
    ):
        service = GapGPT(client, store, key, allow_nano=options.allow_paid_nano)
        start = perf_counter()
        inventory = await service.discover()
        print(json.dumps(dict(**inventory, discovery_ms=round((perf_counter() - start) * 1000))))
        selected = conf.get("GAPGPT_MODEL")
        reports = []
        for model in inventory["eligible"]:
            if selected and selected != model:
                continue
            report = await service.benchmark(model)
            if report:
                from app.core.semantic_matching import cache_key

                raw = await store.get(cache_key(model))
                catalog = (model, set(map(tuple, json.loads(raw)))) if raw else None
                reports.append(dict(report, comparison=compare(catalog)))
        print(
            json.dumps(
                dict(
                    internal=compare(),
                    reports=reports,
                    generation_calls=service.requests,
                    tokens=service.tokens,
                    reported_cost=str(service.cost) if service.cost is not None else None,
                    latency_ms=service.latency,
                )
            )
        )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        raise SystemExit("ارزیابی سرویس خارجی در دسترس نیست. تطبیق داخلی فعال می‌ماند.") from None
