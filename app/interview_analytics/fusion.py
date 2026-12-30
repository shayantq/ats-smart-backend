"""ادغام بر مبنای اشتراک زمانی؛ بدون برچسب، تفسیر رفتاری یا ذخیره سازی."""

from collections import defaultdict
from bisect import bisect_right
from dataclasses import dataclass
import json
from typing import TypedDict

from .sources import MODULES, Sources, clean, ms, number, read_audio, read_video

VERSION = "fusion-v1"


@dataclass(frozen=True)
class FusionConfig:
    window_ms: int = 1000
    video_fps: float = 3

    def __post_init__(self):
        if (
            type(self.window_ms) is not int
            or self.window_ms <= 0
            or not number(self.video_fps)
            or not 2 <= self.video_fps <= 5
        ):
            raise ValueError("invalid_fusion_configuration")


def _index(out, duration, step):
    edges = {t: [] for t in range(0, duration, step)}
    edges[duration] = []
    # ترتیب پایدار حتی در صورت رسیدن بسته ها به ترتیب متفاوت
    unique = {}
    for r in out.evidence:
        key = json.dumps(r, sort_keys=True, allow_nan=False)
        unique[key] = r
    if len(unique) != len(out.evidence):
        out.limitations.add("duplicate_measurements")
    evidence = []
    for key in sorted(unique, key=lambda k: (unique[k]["start_ms"] is None, unique[k]["start_ms"], k)):
        row = unique.pop(key)
        i = len(evidence)
        row["id"] = i
        evidence.append(row)
        a, b = row["start_ms"], row["end_ms"]
        if a is None:
            continue
        if b > duration or a >= min(duration, b):
            out.limitations.add("outside_timeline")
        if a < min(duration, b):
            edges.setdefault(a, []).append((row["kind"], i, True))
            edges.setdefault(min(duration, b), []).append((row["kind"], i, False))
    return evidence, edges


def _ambiguous(records):
    """دو نمونه متداخل نباید مبنای مقایسه تغییرات قرار بگیرند."""
    latest, blocked = {}, set()
    for row in records:
        kind = row["kind"]
        if row["start_ms"] is None or kind == "pause":
            continue
        previous = latest.get(kind)
        if previous and previous["end_ms"] > row["start_ms"]:
            blocked.update((previous["id"], row["id"]))
        if not previous or row["end_ms"] >= previous["end_ms"]:
            latest[kind] = row
    return blocked


def _supported_pauses(records, blocked, out):
    """فاصله فاقد نمونه صوتی نباید به عنوان مکث گفتار استفاده شود."""
    spans = defaultdict(list)
    for r in records:
        if r["kind"] != "audio" or r["start_ms"] is None or r["id"] in blocked or r["quality"] != "ok":
            continue
        track = spans[r["source"]["track_index"]]
        if track and track[-1][1] == r["start_ms"]:
            track[-1][1] = r["end_ms"]
        else:
            track.append([r["start_ms"], r["end_ms"]])
    for r in records:
        if r["kind"] != "pause" or r["start_ms"] is None:
            continue
        track = spans[r["source"]["track_index"]]
        i = bisect_right(track, r["start_ms"], key=lambda pair: pair[0]) - 1
        r["supported"] = i >= 0 and track[i][1] >= r["end_ms"]
        if not r["supported"]:
            out.limitations.add("pause_without_continuous_audio")


def _changes(records, out):
    """اختلاف دو پنجره متوالی در مرز آنهاست، نه در کل پنجره دوم."""
    blocked = _ambiguous(records)
    _supported_pauses(records, blocked, out)
    last = {}
    previous_video = None
    for r in records:
        if r["start_ms"] is None or r["id"] in blocked:
            continue
        if r["kind"] == "video":
            prev = previous_video
            previous_video = r
            if not prev or prev["end_ms"] != r["start_ms"]:
                continue
            if prev["source"].get("segment_index") != r["source"].get("segment_index"):
                continue
            movement = {}
            face = r["values"].get("facial_movement") or {}
            dt = face.get("interval_ms")
            before, after = prev["values"].get("head_pose"), r["values"].get("head_pose")
            elapsed = r["start_ms"] - prev["start_ms"]
            if before and after and prev["values"].get("facial_movement") and number(dt) and abs(dt - elapsed) <= 1:
                delta = {k: (after[k] - before[k] + 180) % 360 - 180 for k in ("yaw_deg", "pitch_deg", "roll_deg")}
                if any(delta.values()):
                    movement["head_delta_deg"] = delta
            body = r["values"].get("upper_body") or {}
            speed = (body.get("shoulder_center") or {}).get("speed_px_s")
            dt = body.get("interval_ms")
            if (
                prev["values"].get("upper_body")
                and number(speed)
                and speed > 0
                and number(dt)
                and abs(dt - elapsed) <= 1
            ):
                movement["shoulder_speed_px_s"] = speed
            if movement:
                prev["movement"] = {"end_id": r["id"], **movement}
            continue
        if r["kind"] != "audio":
            continue
        key = r["source"]["track_index"]
        prev = last.get(key)
        last[key] = r
        if not prev or prev["end_ms"] != r["start_ms"] or prev["quality"] != "ok" or r["quality"] != "ok":
            continue
        if None in (r["rms_dbfs"], prev["rms_dbfs"]):
            continue
        delta = r["rms_dbfs"] - prev["rms_dbfs"]
        if delta:
            r["change"] = {"previous_id": prev["id"], "rms_delta_db": delta}


def _overlap(a, v, pauses, start, end):
    if not a or not v:
        return None
    audio, video = {}, {}
    if a["quality"] == "low_audio_quality":
        audio["low_audio_quality"] = True
    elif a["quality"] == "ok":
        if pauses:
            audio["pause_ids"] = pauses
        if a["start_ms"] == start and "change" in a:
            audio["change_at_ms"] = start
    if v["quality"] == "insufficient_visual_data":
        video["insufficient_visual_data"] = True
    if v.get("face_status") == "no_face":
        video["face_not_detected"] = True
    if "movement" in v:
        video["movement"] = v["movement"]
    if audio and video:
        margin = a["source"].get("uncertainty_ms", 0) + v["source"].get("uncertainty_ms", 0)
        if end - start <= margin:
            return None
        return dict(start_ms=start, end_ms=end, audio=audio, video=video, audio_id=a["id"], video_id=v["id"])
    return None


class Window(TypedDict):
    start_ms: int
    end_ms: int
    segments: list[dict]
    concurrent_events: list[dict]


class Quality(TypedDict):
    audio: float | None
    video: float | None
    source_video: float | None
    overall: float | None


class FusionResult(TypedDict):
    analysis_version: str
    timeline: list[Window]
    evidence: list[dict]
    quality_confidence: Quality
    module_quality: dict


def _align(records, edges, out, config):
    active = defaultdict(set)
    totals = defaultdict(float)
    timeline: list[Window] = []
    window: Window | None = None
    times = sorted(edges)
    for start, end in zip(times, times[1:]):
        for kind, i, enter in edges[start]:
            ids = active[kind]
            if enter:
                ids.add(i)
            else:
                ids.remove(i)
        if start % config.window_ms == 0:
            window = Window(
                start_ms=start, end_ms=min(times[-1], start + config.window_ms), segments=[], concurrent_events=[]
            )
            timeline.append(window)

        if window is None:
            raise ValueError("missing_initial_window")

        def one(kind):
            ids = active[kind]
            if len(ids) > 1:
                out.limitations.add("ambiguous_" + kind)
            elif ids:
                return records[next(iter(ids))]
            return None

        a, v = one("audio"), one("video")
        audio_ok = bool(a and a["quality"] == "ok")
        visual = v["confidence"] if v and v["confidence"] is not None else 0
        dt = end - start
        totals["audio"] += dt * 100 * audio_ok
        totals["video"] += dt * visual
        totals["both"] += dt * visual * audio_ok
        if v:
            for k, score in v["modules"].items():
                totals[k] += dt * score
        gaps = [k for k, ok in (("audio", audio_ok), ("video", visual > 0)) if not ok]
        pauses = sorted(
            i
            for i in active["pause"]
            if audio_ok
            and a is not None
            and records[i]["supported"]
            and records[i]["source"]["track_index"] == a["source"]["track_index"]
        )
        window["segments"].append(
            dict(
                start_ms=start,
                end_ms=end,
                audio_id=a["id"] if a else None,
                video_id=v["id"] if v else None,
                pause_ids=pauses,
                gaps=gaps,
            )
        )
        event = _overlap(a, v, pauses, start, end)
        if event:
            window["concurrent_events"].append(event)
    return timeline, totals


def fuse(
    *,
    duration_ms: int,
    audio=None,
    video=(),
    config=FusionConfig(),
    audio_offsets_ms=None,
    video_offset_ms=None,
    video_end_ms=None,
):
    """ورودی صوت از Result به شکل JSON و تصویر از بسته های خوانده شده NDJSON است.

    زمان پایان تصویر و آفست ها بر حسب میلی ثانیه از مبنای مشترک هستند.
    خروجی بخشی از محتوای گزارش است؛ تکمیل گزارش بر عهده لایه بعدی است.
    """
    offsets = audio_offsets_ms or {}
    for value in [*offsets.values(), video_offset_ms, video_end_ms]:
        if value is not None and (type(value) is not int or ms(value) is None):
            raise ValueError("invalid_time_reference")
    out = Sources()
    read_audio(out, audio, offsets)
    read_video(out, video, video_offset_ms, config.video_fps, video_end_ms)
    return _finish(out, duration_ms, config)


def _finish(out, duration_ms, config) -> FusionResult:
    if type(duration_ms) is not int or not 0 < duration_ms <= 86400000 or duration_ms / config.window_ms > 500000:
        raise ValueError("invalid_duration_or_window_count")
    records, edges = _index(out, duration_ms, config.window_ms)
    _changes(records, out)
    timeline, totals = _align(records, edges, out, config)
    source = out.visual_summary.get("visual_quality") or {}
    cap = source.get("confidence")
    if not number(cap) or not 0 <= cap <= 100:
        cap = None
    available = {
        r["kind"] for r in records if r["start_ms"] is not None and r["start_ms"] < min(duration_ms, r["end_ms"])
    }
    for kind in ("audio", "video"):
        if kind not in available:
            out.limitations.add(kind + "_unavailable")

    def score(key):
        return round(totals[key] / duration_ms, 4)

    joint = min(score("both"), cap if cap is not None else 100)
    quality: Quality = Quality(
        audio=score("audio") if "audio" in available else None,
        video=score("video") if "video" in available else None,
        source_video=cap,
        overall=joint if {"audio", "video"} <= available else None,
    )
    modules = dict(
        audio_tracks=sorted(out.speech, key=lambda t: t["track_index"]),
        video_source=source,
        video_modules={k: score(k) if k in totals else None for k in MODULES},
        limitations=sorted(out.limitations),
        unsupported={"stress": None, "psychological_state": None},
        window_ms=config.window_ms,
        video_fps=config.video_fps,
    )
    return FusionResult(
        analysis_version=VERSION,
        timeline=timeline,
        evidence=records,
        quality_confidence=quality,
        module_quality=clean(modules),
    )
