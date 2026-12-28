"""Only fixed ontology exercises may cross this boundary. No candidate or tenant input."""

from asyncio import sleep
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from time import perf_counter
from typing import Any, TypedDict

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.core.linkedin_api import retry_after
from app.core.semantic_matching import FREE_ID, PAIRS, cache_key

API = "https://api.gapgpt.ir/v1"
PRICING = "https://gapgpt.ir/platform-v2/pricing"
NEGATIVES = (
    ("Docker", "Figma"),
    ("Redis", "React"),
    ("Pandas", "Django"),
    ("Angular", "SQL Server"),
    ("MySQL", "PyTorch"),
    ("Flask", "Azure"),
    ("Sketch", "PostgreSQL"),
    ("Jira", "FastAPI"),
)
EXERCISES = tuple(sorted(PAIRS.union(NEGATIVES)))
PROMPT = """فقط نمونه‌های ساختگی شغلی را با هم مقایسه کن. برای هر ردیف مشخص کن آیا مهارت یا سابقهٔ
ثبت‌شده به نیاز آگهی قابل انتقال است. شباهت صرف زبان برنامه‌نویسی کافی نیست. مهارت مستقیم فرض نکن.
فقط JSON با کلید items و آرایهٔ پاسخ بده. هر پاسخ دقیقاً شامل id عددی، source و target عین ورودی،
transferable بولی و reason توضیح کوتاه فارسی مبتنی بر همان دو فناوری باشد. نمره و اطلاعات شخصی نده."""


PROMPT += (
    "\nقابل انتقال یعنی استفاده مجدد از دانش عملی در یک وظیفه مشترک، نه تسلط کامل. برای مثال، "
    "انتقال مفاهیم بین دو پایگاه رابطه‌ای یا دو ابزار طراحی رابط ممکن است. حوزه متفاوت را رد کن. "
    "دلیل را با ذکر وظیفه مشترک یا تفاوت حوزه بنویس."
)


class Inventory(TypedDict):
    gpt: int
    priced: int
    eligible: list[str]


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: int
    source: str
    target: str
    transferable: bool
    reason: str = Field(min_length=8, max_length=250)


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    items: list[Verdict]


def validate(content, indices):
    result = Batch.model_validate_json(content)
    if sorted(v.id for v in result.items) != list(indices):
        raise ValueError("invalid_reference")
    for v in result.items:
        if (v.source, v.target) != EXERCISES[v.id] or len(re.findall("[آ-ی]", v.reason)) < 5:
            raise ValueError("unsupported_evidence")
    return result.items


def prices(page):
    # نبود قیمت یا تغییر قالب صفحه مجوز ارسال نیست.
    seen = {}
    for row in re.findall(r"<tr>(.*?)</tr>", page, re.S):
        cells = re.findall(r"<td>([^<>]*)</td>", row)
        if len(cells) != 6 or cells[1] != "OpenAI":
            continue
        model, _, prompt, cache, output, _ = cells
        zero = all(re.fullmatch(r"\$0(?:\.0+)?", v) for v in (prompt, output))
        seen[model] = model not in seen and bool(zero and (cache == "-" or re.fullmatch(r"\$0(?:\.0+)?", cache)))
    return seen


@dataclass
class GapGPT:
    client: httpx.AsyncClient
    redis: Any
    key: str = field(repr=False)
    allow_nano: bool = False
    requests: int = 0
    tokens: int | None = 0
    cost: Decimal | None = Decimal(0)
    latency: list = field(default_factory=list)

    async def discover(self) -> Inventory:
        listing = await self.client.get(API + "/models", headers={"Authorization": "Bearer " + self.key})
        listing.raise_for_status()
        page = await self.client.get(PRICING)
        page.raise_for_status()
        tariff = prices(page.text)
        ids = {row["id"] for row in listing.json()["data"] if re.fullmatch(r"gpt-[a-zA-Z0-9.:-]+", row["id"])}
        eligible = sorted(m for m in ids if FREE_ID.fullmatch(m) and tariff.get(m) is True)
        if (
            self.allow_nano
            and "gpt-5-nano" in ids
            and page.text.count("<td>gpt-5-nano</td>") == 1
            and ("<td>gpt-5-nano</td><td>OpenAI</td><td>$0.050</td><td>$0.0050</td><td>$0.40</td>" in page.text)
        ):
            eligible.append("gpt-5-nano")
        return Inventory(gpt=len(ids), priced=sum(tariff.get(m) is False for m in ids), eligible=eligible)

    async def _batch(self, model, indices):
        profiles = []
        for i in indices:
            source, target = EXERCISES[i]
            profiles.append(
                dict(
                    id=i,
                    source=source,
                    target=target,
                    evidence="سابقهٔ کار با " + source if i % 2 else "مهارت " + source,
                )
            )
        body = dict(
            model=model,
            reasoning_effort="minimal",
            max_completion_tokens=1800,
            response_format={
                "type": "json_schema",
                "json_schema": {"name": "matching", "strict": True, "schema": Batch.model_json_schema()},
            },
            messages=[
                dict(role="system", content=PROMPT),
                dict(role="user", content=json.dumps(profiles, ensure_ascii=False)),
            ],
        )
        for attempt in range(3):
            if await self.redis.exists("gapgpt:open"):
                raise RuntimeError("circuit_open")
            if not await self.redis.set("gapgpt:rate", 1, ex=1, nx=True):
                await sleep(1)
                if not await self.redis.set("gapgpt:rate", 1, ex=1, nx=True):
                    raise RuntimeError("rate_limited")
            if model not in (await self.discover())["eligible"]:
                raise RuntimeError("unverified_price")
            start = perf_counter()
            self.requests += 1
            delay = 2**attempt
            try:
                response = await self.client.post(
                    API + "/chat/completions", headers={"Authorization": "Bearer " + self.key}, json=body
                )
            except httpx.TransportError:
                self.tokens = self.cost = None
            else:
                self.latency.append(round((perf_counter() - start) * 1000))
                if response.status_code == 200:
                    data = response.json()
                    usage = data.get("usage") or {}
                    count = usage.get("total_tokens")
                    if self.tokens is not None:
                        self.tokens = self.tokens + count if type(count) is int and count >= 0 else None
                    if usage.get("cost") is None:
                        self.cost = None
                    elif self.allow_nano and model == "gpt-5-nano":
                        cost = Decimal(str(usage["cost"]))
                        if not Decimal(0) <= cost <= Decimal("0.001"):
                            raise RuntimeError("unexpected_cost")
                        if self.cost is not None:
                            self.cost += cost
                    elif Decimal(str(usage["cost"])) != 0:
                        raise RuntimeError("budget_violation")
                    choice = data["choices"][0]
                    if data.get("model") != model or choice.get("finish_reason") != "stop":
                        raise ValueError("unexpected_completion")
                    return validate(choice["message"]["content"], indices)
                self.tokens = self.cost = None
                if response.status_code not in (408, 429, 500, 502, 503, 504):
                    raise RuntimeError("provider_rejected")
                delay = max(delay, retry_after(response.headers.get("Retry-After")) or 0)
            if delay > 15:
                await self.redis.set("gapgpt:open", 1, ex=delay)
                break
            if attempt < 2:
                await sleep(delay)
        raise RuntimeError("transient_failure")

    async def benchmark(self, model):
        if not FREE_ID.fullmatch(model) and not (self.allow_nano and model == "gpt-5-nano"):
            return None
        name = cache_key(model)
        if await self.redis.exists("gapgpt:open"):
            return None
        cached = await self.redis.get(name + ":report")
        if cached and await self.redis.exists(name):
            return dict(json.loads(cached), cached=True)
        if not await self.redis.set(name + ":lease", 1, nx=True, ex=300):
            return None
        try:
            verdicts = []
            for i in range(0, len(EXERCISES), 6):
                verdicts.extend(await self._batch(model, range(i, min(i + 6, len(EXERCISES)))))
            predicted = {(v.source, v.target) for v in verdicts if v.transferable}
            verified = sorted(predicted & PAIRS)
            correct = len(EXERCISES) - len(predicted ^ PAIRS)
            report = dict(
                model=model,
                correct=correct,
                total=len(EXERCISES),
                false_positive=len(predicted - PAIRS),
                persian_valid=len(verdicts),
                accepted=len(verified),
                cached=False,
            )
            if verified and correct > len(EXERCISES) // 2:
                await self.redis.set(name, json.dumps(verified), ex=86400)
                await self.redis.set(name + ":report", json.dumps(report), ex=86400)
            return report
        except Exception:
            await self.redis.set("gapgpt:open", 1, nx=True, ex=60)
            return None
