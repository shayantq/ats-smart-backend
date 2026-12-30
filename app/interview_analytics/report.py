"""گزارش توصیفی بر اساس شواهد هم تراز؛ بدون تغییر ورودی یا دسترسی به دیتابیس."""

from collections import defaultdict
from dataclasses import dataclass, replace
import re

from .sources import number
from .fusion import FusionResult

from typing import Literal

ReportVersion = Literal["descriptive-v1"]
VERSION: ReportVersion = "descriptive-v1"


@dataclass(frozen=True)
class Rule:
    code: str
    modality: str
    category: str
    fa: str
    en: str
    description: str
    required: tuple[str, ...]
    min_ms: int
    delta_db: float | None = None
    version: str = "1"
    evidence: str = "continuous_source_intervals"


PAUSE = Rule(
    "EXTENDED_SPEECH_PAUSE",
    "audio",
    "timing",
    "مکث گفتار",
    "Speech pause",
    "مکث ثبت شده با پوشش پیوسته صوت معتبر",
    ("supported", "pause_ids", "quality"),
    2000,
)
LEVEL = Rule(
    "AUDIO_LEVEL_VARIATION",
    "audio",
    "acoustic",
    "تغییر سطح صدا",
    "Audio level change",
    "اختلاف سطح RMS دو پنجره سالم متوالی",
    ("rms_dbfs", "change", "previous_id"),
    1,
    6,
)
AUDIO = Rule(
    "LOW_AUDIO_QUALITY",
    "audio",
    "quality",
    "کیفیت پایین صدا",
    "Low audio quality",
    "پنجره رد شده در کنترل کیفیت صوت",
    ("quality",),
    1,
)
FACE = Rule(
    "FACE_VISIBILITY_INTERRUPTION",
    "video",
    "visibility",
    "چهره تشخیص داده نشد",
    "Face not detected",
    "نمونه های متوالی بدون تشخیص چهره",
    ("face_status", "quality"),
    500,
)
VIDEO = Rule(
    "INSUFFICIENT_VISUAL_DATA",
    "video",
    "quality",
    "داده تصویری ناکافی",
    "Insufficient visual data",
    "نمونه های علامت خورده توسط کنترل کیفیت تصویر",
    ("quality", "confidence"),
    1,
)
BOTH = Rule(
    "CONCURRENT_LOW_AUDIO_AND_VISUAL_QUALITY",
    "multimodal",
    "quality",
    "افت همزمان کیفیت صدا و تصویر",
    "Concurrent audio and visual quality issues",
    "اشتراک تایید شده دو بازه کم کیفیت",
    ("synchronization", "concurrent_events", "quality"),
    1,
)
REGISTRY = {r.code: r for r in (PAUSE, LEVEL, AUDIO, FACE, VIDEO, BOTH)}


def _rules(minimum_ms, level_db):
    if not number(level_db) or level_db <= 0:
        raise ValueError("invalid_level_threshold")
    rules = dict(REGISTRY)
    rules[LEVEL.code] = replace(LEVEL, delta_db=level_db)
    for code, limit in minimum_ms.items():
        if code not in rules or type(limit) is not int or limit < (2000 if code == PAUSE.code else 1):
            raise ValueError("invalid_coverage_threshold")
        rules[code] = replace(rules[code], min_ms=limit)
    return rules


def _valid(row, kind, start, end):
    if not row or row.get("kind") != kind:
        return False
    a, b = row.get("start_ms"), row.get("end_ms")
    if not all(type(t) is int for t in (a, b, start, end)) or not 0 <= a <= start < end <= b:
        return False
    source = row.get("source") or {}
    if kind == "video":
        t = source.get("timestamp_ms")
        c = row.get("confidence")
        return (
            number(t)
            and t >= 0
            and number(c)
            and 0 <= c <= 100
            and row.get("quality") in ("available", "insufficient_visual_data")
        )
    x, y = source.get("start_sec"), source.get("end_sec")
    return (
        number(x)
        and number(y)
        and 0 <= x < y
        and type(source.get("track_index")) is int
        and source["track_index"] >= 0
        and abs((y - x) * 1000 - (b - a)) <= 1.01
    )


def _track(row):
    s = row["source"]
    return (row["kind"], s.get("segment_index"), s.get("track_id"), s.get("track_index"))


def _proof(row):
    data = {
        "id": row["id"],
        "modality": row["kind"],
        "source": row["source"],
        "quality": row.get("quality"),
        "start_ms": row["start_ms"],
        "end_ms": row["end_ms"],
    }
    if row["kind"] == "audio":
        data.update(snr_db=row.get("snr_db"), rms_dbfs=row.get("rms_dbfs"), reasons=row.get("quality_reasons", []))
    elif row["kind"] == "video":
        data.update(face_status=row.get("face_status"), issues=row.get("issues", []), confidence=row["confidence"])
    else:
        data.update(duration_ms=row["end_ms"] - row["start_ms"], supported=row["supported"])
    return data


def _detect(fusion, rules, sync, ref, lang):
    records = {r["id"]: r for r in fusion["evidence"]}
    groups = defaultdict(list)
    coverage = {"audio": 0, "video": 0}
    duration = fusion["timeline"][-1]["end_ms"]
    previous_end = 0

    def add(rule, rows, key=None):
        # فقط قطعات بدون شکاف با همان قاعده، ترک و رخداد ادغام می‌شوند.
        parts = groups[rule.code, tuple(map(_track, rows)), key]
        if not parts or parts[-1]["end_ms"] < start:
            parts.append(dict(start_ms=start, end_ms=end, proof={}))
        part = parts[-1]
        part["end_ms"] = max(part["end_ms"], end)
        for row in rows:
            part["proof"][row["id"]] = row

    for window in fusion["timeline"]:
        overlaps = {
            (e["start_ms"], e["end_ms"], e["audio_id"], e["video_id"])
            for e in window["concurrent_events"]
            if e["audio"].get("low_audio_quality") and e["video"].get("insufficient_visual_data")
        }
        for seg in window["segments"]:
            start, end = seg["start_ms"], seg["end_ms"]
            if type(start) is not int or type(end) is not int or not previous_end <= start < end <= duration:
                continue
            previous_end = end
            a, v = records.get(seg["audio_id"]), records.get(seg["video_id"])
            valid_a = _valid(a, "audio", start, end)
            valid_v = _valid(v, "video", start, end)
            low = valid_a and a is not None and a.get("quality") == "low_audio_quality"
            poor = valid_v and v is not None and v["quality"] == "insufficient_visual_data"
            if low:
                add(AUDIO, [a])
            if valid_a and a is not None and a.get("quality") == "ok":
                coverage["audio"] += end - start
                for pid in sorted(set(seg["pause_ids"])):
                    p = records.get(pid)
                    if (
                        p is not None
                        and _valid(p, "pause", start, end)
                        and p.get("supported") is True
                        and _track(p)[1:] == _track(a)[1:]
                    ):
                        add(PAUSE, [p, a], pid)
                change = a.get("change") or {}
                prev = records.get(change.get("previous_id"))
                delta = change.get("rms_delta_db")
                if (
                    prev
                    and number(delta)
                    and abs(delta) >= rules[LEVEL.code].delta_db
                    and prev is not None
                    and _valid(prev, "audio", prev.get("start_ms"), a["start_ms"])
                    and prev["end_ms"] == a["start_ms"]
                    and _track(prev) == _track(a)
                    and prev.get("quality") == "ok"
                    and number(a.get("rms_dbfs"))
                    and number(prev.get("rms_dbfs"))
                    and abs(a["rms_dbfs"] - prev["rms_dbfs"] - delta) < 1e-6
                ):
                    add(LEVEL, [prev, a], a["id"])
            if valid_v and v is not None and v["confidence"] > 0:
                coverage["video"] += end - start
            if poor and v is not None:
                add(VIDEO, [v])
                if v.get("face_status") == "no_face":
                    add(FACE, [v])
            if (
                sync == "synchronized"
                and low
                and poor
                and a is not None
                and v is not None
                and (start, end, a["id"], v["id"]) in overlaps
                and all(
                    r["source"].get("track_id")
                    and number(r["source"].get("uncertainty_ms"))
                    and r["source"]["uncertainty_ms"] >= 0
                    for r in (a, v)
                )
                and end - start > a["source"]["uncertainty_ms"] + v["source"]["uncertainty_ms"]
            ):
                add(BOTH, [a, v])
    tags = []
    for (code, _, key), parts in groups.items():
        rule = rules[code]
        for part in parts:
            a, b = part["start_ms"], part["end_ms"]
            if b - a < rule.min_ms:
                continue
            if code in (PAUSE.code, LEVEL.code) and (a, b) != (records[key]["start_ms"], records[key]["end_ms"]):
                continue
            tag = dict(
                code=code,
                rule_version=rule.version,
                category=rule.category,
                label=getattr(rule, lang),
                modality=rule.modality,
                start_ms=a,
                end_ms=b,
                recording_ref=ref,
                evidence=[_proof(r) for r in part["proof"].values()],
            )
            if code == LEVEL.code:
                tag.update(change_at_ms=a, delta_db=records[key]["change"]["rms_delta_db"])
            tags.append(tag)
    return sorted(tags, key=lambda t: (t["start_ms"], t["end_ms"], t["code"])), coverage


class InterviewReport(FusionResult):
    tags: list[dict]
    summary: dict


def build_report(fusion, *, recording_ref, language="fa", minimum_ms=None, level_db=6) -> InterviewReport:
    """شناسه ضبط باید داخلی و غیرمحرمانه باشد. ورودی فقط از مسیر تایید شده Fusion پذیرفته شود."""
    if language not in ("fa", "en") or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", recording_ref):
        raise ValueError("invalid_report_options")
    rules = _rules(minimum_ms or {}, level_db)
    modules = fusion["module_quality"]
    sync = modules.get("synchronization") or {}
    status = "synchronized" if sync.get("status") == "synchronized" and not sync.get("reason") else "unavailable"
    tags, coverage = _detect(fusion, rules, status, recording_ref, language)
    duration = fusion["timeline"][-1]["end_ms"]
    stats = {}
    for tag in tags:
        item = stats.setdefault(tag["code"], dict(count=0, observed_ms=0))
        item["count"] += 1
        if tag["code"] == LEVEL.code:
            item["observed_ms"] = None
        else:
            item["observed_ms"] += tag["end_ms"] - tag["start_ms"]
    fa = language == "fa"
    quality = fusion["quality_confidence"]
    confidence = quality["overall"]
    if confidence is None:
        confidence = "ناموجود" if fa else "unavailable"
    lines = (
        [
            f"مدت ضبط {duration/1000:g} ثانیه. صوت معتبر {coverage['audio']/1000:g} ثانیه "
            f"و تصویر دارای داده قابل استفاده {coverage['video']/1000:g} ثانیه.",
            f"اطمینان به کیفیت داده {confidence} است. این مقدار فقط کیفیت و دسترسی به داده را نشان می‌دهد.",
        ]
        if fa
        else [
            f"Recording duration {duration/1000:g} s. Usable audio {coverage['audio']/1000:g} s "
            f"and usable video {coverage['video']/1000:g} s.",
            f"Data quality confidence is {confidence}. It measures data quality and availability only.",
        ]
    )
    if status == "unavailable":
        lines.append(
            "همزمانی تایید نشده و رخداد مشترک گزارش نشده است."
            if fa
            else "Synchronization unverified. Joint events withheld."
        )
    if any(n < duration for n in coverage.values()):
        lines.append(
            "پوشش داده ناقص است. نبود مشاهده به معنی نبود رخداد نیست."
            if fa
            else "Coverage is incomplete. Missing observations cannot rule out events."
        )
    for code, item in stats.items():
        label = getattr(rules[code], language)
        lines.append(f"{label}، {item['count']} مورد." if fa else f"{label} ({item['count']}).")
    summary = dict(
        language=language,
        text=" ".join(lines),
        recording_ref=recording_ref,
        duration_ms=duration,
        usable_ms=coverage,
        events=stats,
        synchronization=status,
        limitations=modules["limitations"],
        confidence=quality,
        module_confidence=modules["video_modules"],
        audio_tracks=modules["audio_tracks"],
        unsupported={"stress": None, "psychological_state": None},
        fusion_version=fusion["analysis_version"],
        rules={k: dict(min_ms=r.min_ms, delta_db=r.delta_db) for k, r in rules.items()},
    )
    return InterviewReport(
        analysis_version=VERSION,
        tags=tags,
        summary=summary,
        timeline=fusion["timeline"],
        evidence=fusion["evidence"],
        module_quality=fusion["module_quality"],
        quality_confidence=fusion["quality_confidence"],
    )
