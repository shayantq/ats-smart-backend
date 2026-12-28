"""بازرتبه‌بندی محلی با روابط محدود و قابل بازبینی گراف مهارت."""

import json
import re
from pathlib import Path
from hashlib import sha256
from itertools import permutations

from redis import asyncio as redis

from app.core.config import settings
from app.core.rediscovery import strings
from app.core.skill_graph import SKILL_ONTOLOGY, match_skills

# هم‌خانواده بودن در گراف به‌تنهایی کافی نیست، برای نمونه PyTest و Pandas.
FAMILIES = (
    ("Django", "Flask", "FastAPI"),
    ("React", "Angular", "Vue.js"),
    ("MySQL", "PostgreSQL", "SQL Server", "SQLite", "Oracle Database"),
    ("PyTorch", "TensorFlow"),
    ("AWS", "Azure", "GCP"),
    ("Figma", "Sketch", "Adobe XD"),
)
VOCAB = {s for names in SKILL_ONTOLOGY.values() for s in names}
PAIRS = frozenset((a, b) for group in FAMILIES for a, b in permutations(group, 2) if a in VOCAB and b in VOCAB)
VERSION = sha256(json.dumps(sorted(PAIRS)).encode()).hexdigest()[:16]
FREE_ID = re.compile(r"gpt-[a-z0-9.-]{1,60}:free")


def cache_key(model):
    return f"rediscovery:semantic:v2:{VERSION}:{model}"


def snapshot():
    data = json.loads(Path(__file__).with_name("nano_transfer.json").read_text(encoding="utf-8"))
    if data["model"] != "gpt-5-nano" or data["prompt_version"] != 2:
        raise ValueError("invalid_snapshot")
    return data["model"], frozenset(map(tuple, data["positive"])) & PAIRS


async def load_catalog():
    """فقط دادهٔ عمومی مهارت، بدون دسترسی به کلید سرویس یا ورودی کارجو."""
    model = settings.GAPGPT_MODEL
    if not settings.GAPGPT_LOCAL_RERANK or not (FREE_ID.fullmatch(model) or model == "gpt-5-nano"):
        return None
    try:
        async with redis.from_url(
            settings.REDIS_URL, decode_responses=True, socket_connect_timeout=1, socket_timeout=1
        ) as client:
            raw = await client.get(cache_key(model))
        if not raw and model == "gpt-5-nano":
            return snapshot()
        if not raw or len(raw) > 32000:
            return None
        rows = json.loads(raw)
        if not isinstance(rows, list) or not all(isinstance(r, list) and len(r) == 2 for r in rows):
            return None
        links = frozenset(map(tuple, rows))
        if links and links <= PAIRS:
            return model, links
    except Exception:
        # A Redis outage must not make a reviewed local snapshot unavailable.
        if model == "gpt-5-nano":
            try:
                return snapshot()
            except (OSError, ValueError, TypeError, KeyError):
                return None
    return None


def facts(profile):
    analysis = profile["skill_analysis"]
    analysis = analysis if isinstance(analysis, dict) else {}
    names = strings(profile["skills"]) + strings(analysis.get("skills"))
    normalized = {s.casefold() for s in names}
    skills = {s for s in VOCAB if s.casefold() in normalized}
    history = analysis.get("experience_entries")
    titles = set()
    for entry in history if isinstance(history, list) else []:
        if isinstance(entry, dict) and entry.get("is_valid") is True and isinstance(entry.get("job_title"), str):
            titles.update(match_skills(entry["job_title"]))
    return skills, titles & VOCAB


def rerank(shortlist, requirements, catalog):
    """هیچ ورودی مدل مستقیماً امتیاز، متن نمایشی یا شناسهٔ فرد را تعیین نمی‌کند."""
    model, links = catalog
    required = requirements[0]
    ranked = []
    for (negative, person, member), evidence, (skills, titles) in shortlist:
        direct = {s.casefold() for s in evidence["matched_skills"]}
        reasons = []
        transfers = []
        bonus = 0
        used = set()
        for source, target in sorted(links & PAIRS, key=lambda p: (p[0] not in titles, p)):
            if target.casefold() not in required or target.casefold() in direct or source in used:
                continue
            if source not in skills and source not in titles:
                continue
            origin = "عنوان شغلی معتبر" if source in titles else "مهارت ثبت‌شده"
            transfers.append(dict(source=source, target=target, evidence="title" if source in titles else "skill"))
            reasons.append(f"{origin} {source} به {target} نزدیک است؛ تسلط مستقیم احراز نشده است.")
            bonus += 4 if source in titles else 2
            used.add(source)
            direct.add(target.casefold())
            if bonus >= 8:
                break
        if bonus:
            bonus = min(8, bonus, 100 + negative)
            evidence = dict(
                evidence,
                semantic_model=model,
                transferable_skills=transfers,
                semantic_version=sha256(json.dumps(sorted(links)).encode()).hexdigest()[:16],
                internal_score=-negative,
                semantic_bonus=bonus,
                reasons=evidence["reasons"] + reasons,
            )
        ranked.append(((negative - bonus, person, member), evidence))
    return sorted(ranked, key=lambda item: item[0])[:20]
