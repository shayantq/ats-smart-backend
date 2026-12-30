"""تبدیل زمان محلی هر منبع به بازه نیمه باز روی ساعت مشترک مصاحبه."""

from dataclasses import dataclass, field
import math
from typing import TypeGuard

MODULES = ("head_pose", "gaze_proxy", "upper_body", "facial_movement")


def number(x: object) -> TypeGuard[float]:
    return (type(x) is float or type(x) is int) and abs(x) < 1e100 and math.isfinite(x)


def ms(x, scale=1):
    if number(x) and 0 <= x <= 10**12 / scale:
        return round(x * scale)
    return None


def clean(value):
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    if type(value) in (int, float) and not number(value):
        return None
    return value


@dataclass
class Sources:
    evidence: list = field(default_factory=list)
    limitations: set = field(default_factory=set)
    visual_summary: dict = field(default_factory=dict)
    speech: list = field(default_factory=list)

    def add(self, kind, source, start, end, **data):
        self.evidence.append(clean(dict(kind=kind, source=source, start_ms=start, end_ms=end, **data)))


def origin(explicit, pairs, out, kind):
    offsets = {explicit} if explicit is not None else set()
    for local, shared in pairs:
        if shared is None or local is None:
            continue
        if not number(shared) or shared < 0:
            out.limitations.add(kind + "_invalid_clock")
            return None
        offsets.add(round(shared - local))
    if not offsets:
        out.limitations.add(kind + "_missing_offset")
        return None
    if min(offsets) < 0 or max(offsets) - min(offsets) > 1:
        out.limitations.add(kind + "_conflicting_offsets")
        return None
    return explicit if explicit is not None else min(offsets)


def read_audio(out, audio, offsets):
    for track in (audio or {}).get("tracks", []):
        idx = track["track_index"]
        duration = ms(track.get("duration_sec"), 1000)
        windows = track.get("windows", [])
        clock = track.get("timeline_offset_sec")
        pairs = [
            (ms(w.get("start_sec"), 1000), ms(w["timeline_start_sec"], 1000))
            for w in windows
            if w.get("timeline_start_sec") is not None
        ]
        if clock is not None:
            pairs.append((0, ms(clock, 1000)))
        if any(t is None for _, t in pairs):
            out.limitations.add("audio_invalid_clock")
            offset = None
        else:
            offset = origin(offsets.get(idx), pairs, out, "audio")
        speech = track.get("speech") or {}
        out.speech.append(
            dict(
                track_index=idx,
                offset_ms=offset,
                duration_sec=track.get("duration_sec"),
                recording_wpm=speech.get("recording_wpm"),
                coverage_fraction=speech.get("coverage_fraction"),
                wpm_good_quality_windows=speech.get("wpm_good_quality_windows"),
            )
        )
        for kind, rows in (("audio", windows), ("pause", speech.get("long_pauses", []))):
            for row in rows:
                a, b = ms(row.get("start_sec"), 1000), ms(row.get("end_sec"), 1000)
                if a is None or b is None or not duration or not 0 <= a < b <= duration:
                    out.limitations.add("invalid_audio_interval")
                    continue
                source = dict(
                    track_index=idx,
                    start_sec=row["start_sec"],
                    end_sec=row["end_sec"],
                    timeline_start_sec=row.get("timeline_start_sec"),
                )
                if track.get("presentation") is not None:
                    source["presentation"] = track["presentation"]
                start, end = (offset + a, offset + b) if offset is not None else (None, None)
                if kind == "pause":
                    if b - a >= 2000:
                        out.add(kind, source, start, end)
                    continue
                quality = row.get("quality")
                snr = row.get("snr_db")
                threshold = row.get("snr_threshold_db", 10)
                rms = row.get("rms_dbfs")
                ac = row.get("acoustics")
                if isinstance(ac, dict):
                    ac = dict(ac)
                    for name in (
                        "f0_mean_hz",
                        "f0_std_hz",
                        "jitter_local_ratio",
                        "shimmer_local_ratio",
                        "voiced_frame_fraction",
                    ):
                        value = ac.get(name)
                        if value is not None and (
                            not number(value)
                            or value < 0
                            or (name == "f0_mean_hz" and value == 0)
                            or (name == "voiced_frame_fraction" and value > 1)
                        ):
                            out.limitations.add("invalid_acoustic_feature")
                            ac[name] = None
                if quality == "ok" and (
                    not number(snr)
                    or not number(threshold)
                    or not 0 <= threshold <= 40
                    or snr < threshold
                    or (
                        not number(rms)
                        and not (rms is None and isinstance(ac, dict) and number(ac.get("voiced_frame_fraction")))
                    )
                    or b - a > 5000
                ):
                    quality = "invalid"
                    out.limitations.add("invalid_audio_measurement")
                if quality not in ("ok", "low_audio_quality"):
                    quality = "invalid"
                out.add(
                    kind,
                    source,
                    start,
                    end,
                    quality=quality,
                    snr_db=snr if number(snr) else None,
                    rms_dbfs=rms if quality == "ok" else None,
                    acoustics=ac if quality == "ok" and isinstance(ac, dict) else None,
                    quality_reasons=row.get("quality_reasons", []),
                )


def valid_module(key, value):
    if not isinstance(value, dict):
        return False
    if key == "head_pose":
        return all(number(value.get(k)) and abs(value[k]) <= 180 for k in ("yaw_deg", "pitch_deg", "roll_deg"))
    if key == "gaze_proxy":
        return all(number(value.get(k)) and abs(value[k]) <= 0.5 for k in ("horizontal_ratio", "vertical_ratio"))
    if key == "facial_movement":
        return any(number(v) for v in (value.get("ratios") or {}).values())
    return number(value.get("torso_from_vertical_deg")) or any(
        isinstance(value.get(k), dict) and all(number(value[k].get(x)) for x in ("x_px", "y_px"))
        for k in ("shoulder_center", "left_wrist", "right_wrist")
    )


def frame_data(row):
    q = row.get("visual_quality") or {}
    modules = q.get("modules") or {}
    values, scores = {}, {}
    for k in MODULES:
        score = modules.get(k)
        value = row.get(k)
        single = (
            row.get("pose_status") == "single_pose" if k == "upper_body" else row.get("face_status") == "single_face"
        )
        valid = (
            single
            and number(score)
            and 0 < score <= 100
            and k not in q.get("unavailable_modules", [])
            and valid_module(k, value)
        )
        if k in modules:
            scores[k] = score if valid else 0
        values[k] = value if valid else None
    confidence = q.get("confidence")
    if (
        not number(confidence)
        or not 0 <= confidence <= 100
        or q.get("status") not in ("available", "insufficient_visual_data")
    ):
        return dict(quality="invalid", confidence=None, modules={}, values={})
    enabled = [scores[k] for k in MODULES if k in modules]
    return dict(
        quality=q["status"],
        issues=q.get("issues", []),
        face_status=row.get("face_status"),
        source_confidence=confidence,
        confidence=min(confidence, sum(enabled) / len(enabled) if enabled else 0),
        modules=scores,
        values=values,
    )


def read_video(out, batches, offset_ms, fps, end_ms):
    rows = []
    for batch in batches:
        if "error" in batch:
            out.limitations.add("video_incomplete")
        if "summary" in batch:
            out.visual_summary = batch["summary"]
        for row in batch.get("samples", []):
            t = ms(row.get("timestamp_ms"))
            if t is None:
                out.limitations.add("invalid_video_timestamp")
            else:
                rows.append((t, row))
    if not rows:
        return
    if out.visual_summary.get("frames_sampled") != len(rows):
        out.limitations.add("video_unverified_sample_count")
    offset = origin(offset_ms, ((t, r.get("timeline_ms")) for t, r in rows), out, "video")
    # پشتیبانی زمانی هر نمونه حداکثر یک دوره است؛ قطع دوربین فاصله را پر نمی‌کند.
    times = sorted({t for t, _ in rows})
    period = 1000 / fps
    ends = {
        a: b if b - a <= math.ceil(period) else a + round(period)
        for a, b in zip(times, times[1:] + [times[-1] + round(period)])
    }
    for t, row in rows:
        source = {k: row.get(k) for k in ("index", "timestamp_ms", "timeline_ms")}
        if row.get("presentation") is not None:
            source["presentation"] = row["presentation"]
        start, end = (None, None) if offset is None else (offset + t, offset + ends[t])
        if end_ms is not None and end is not None:
            end = min(end, end_ms)
        out.add("video", source, start, end, **frame_data(row))
