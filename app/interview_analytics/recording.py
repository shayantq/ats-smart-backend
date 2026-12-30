"""نگاشت خروجی تحلیل به ترک های یک مانیفست تاییدشده."""

from bisect import bisect_right
from uuid import UUID

from app.audio_analytics.contracts import Manifest
from app.media_pts import position

from .fusion import FusionConfig, _finish
from .sources import Sources, clean, ms, number, read_audio, read_video


def _bounds(sync, index):
    if sync is None or sync.origin_ns is None:
        return None, None, None
    clock = sync.segments[index].media
    start = round(sync.offset_ns(index) / 1_000_000)
    end = round((clock.anchors[-1].shared_ns - sync.origin_ns) / 1_000_000)
    if not 0 <= start < end <= 86400000:
        return None, None, None
    # حاشیه تبدیل مبدا و زمان محلی به میلی ثانیه صحیح
    return start, end, clock.uncertainty_ns / 1_000_000 + 1


def _gaps(segments):
    result = []
    for kind in ("audio", "video"):
        spans = sorted(
            (s["start_ms"], s["end_ms"]) for s in segments if s["kind"] == kind and s["start_ms"] is not None
        )
        last = None
        for start, end in spans:
            if last is not None and last < start:
                result.append(dict(kind=kind, start_ms=last, end_ms=start))
            last = max(last or 0, end)
    return result


def _map_ms(points, value, inverse=False):
    # هر دو محور بر حسب نانوثانیه نسبی هستند؛ از ساعت مطلق اعشاری استفاده نمی کنیم.
    x, y = (1, 0) if inverse else (0, 1)
    tick = round(value * 1000000)
    if not points or tick < points[0][x] or tick > points[-1][x]:
        return None
    i = min(len(points) - 1, bisect_right(points, tick, key=lambda p: p[x]))
    a, b = points[i - 1], points[i]
    return (a[y] + (tick - a[x]) * (b[y] - a[y]) / (b[x] - a[x])) / 1000000


def _leading_ms(local, kind):
    # زمان اولین نمونه در فایل، مستقل از آفست شروع فایل در جلسه است.
    lead = None
    identity = None
    for r in local.evidence:
        src = r["source"]
        p = src.get("presentation")
        if p is None:
            continue
        if not isinstance(p, dict):
            return None
        key = tuple(p.get(k) for k in ("first_pts", "time_base_num", "time_base_den", "file_start_us"))
        if not all(type(v) is int and -(2**63) <= v < 2**63 for v in key):
            return None
        if (identity is not None and identity != key) or p["time_base_num"] <= 0 or p["time_base_den"] <= 0:
            return None
        identity = key
        first, lead = position(p, p["first_pts"])
        if lead is None:
            return None
        if kind == "video":
            if type(p.get("pts")) is not int or not number(p.get("media_ms")) or not number(p.get("seek_ms")):
                return None
            media, seek = position(p, p["pts"])
            if (
                seek is None
                or abs(media - first - src["timestamp_ms"]) > 0.001
                or abs(p["media_ms"] - media) > 0.001
                or abs(p["seek_ms"] - seek) > 0.001
            ):
                return None
        elif p.get("continuous") is not True:
            return None
    if identity and any("presentation" not in r["source"] for r in local.evidence):
        return None
    return lead if identity else 0


def playback_positions(result, timestamp_ms):
    """برای زمان نسبی، فایل و موقعیت پخش را برمی‌گرداند. در شکاف یا ابهام پاسخی ندارد."""
    if not number(timestamp_ms) or timestamp_ms < 0:
        raise ValueError("invalid_playback_time")
    if timestamp_ms >= result["timeline"][-1]["end_ms"]:
        return None
    sync = result["module_quality"]["synchronization"]
    if sync["status"] != "synchronized" or sync.get("reason"):
        return None
    segments = sync["segments"]
    matches = [
        s
        for s in segments
        if s["kind"] == "video" and s["start_ms"] is not None and s["start_ms"] <= timestamp_ms < s["end_ms"]
    ]
    if len(matches) != 1:
        return None
    s = matches[0]
    rows = [
        r
        for r in result["evidence"]
        if r["kind"] == "video"
        and r["source"]["segment_index"] == s["index"]
        and r["start_ms"] is not None
        and r["start_ms"] <= timestamp_ms < r["end_ms"]
    ]
    if len(rows) != 1:
        return None
    playback = _map_ms(s.get("clock_points"), timestamp_ms, True)
    if playback is None:
        return None
    # لبه شواهد در پایگاه داده گرد شده است؛ موقعیت اصلی فریم را حفظ می کنیم.
    frame = rows[0]["source"].get("presentation")
    if frame and timestamp_ms == rows[0]["start_ms"]:
        playback = frame["seek_ms"]
    return dict(
        track_id=s["track_id"],
        segment_index=s["index"],
        playback_ms=playback,
        uncertainty_ms=s["uncertainty_ms"],
    )


def fuse_recording(*, manifest: Manifest, duration_ms: int, audio=None, video_by_index=None, config=FusionConfig()):
    """پس از validate_manifest، با شماره اصلی ترک در مانیفست، بدون دسترسی به فایل."""
    video_by_index = video_by_index or {}
    audio = audio or {}
    if audio and (
        UUID(str(audio["tenant_id"])) != manifest.tenant_id or UUID(str(audio["interview_id"])) != manifest.interview_id
    ):
        raise ValueError("recording_identity_mismatch")
    tracks = {i: t for i, t in enumerate(manifest.tracks) if t.role == "candidate"}
    audio_rows = audio.get("tracks", [])
    audio_by_index = {t["track_index"]: t for t in audio_rows}
    if len(audio_by_index) != len(audio_rows):
        raise ValueError("duplicate_audio_segment")
    for kind, inputs in (("audio", audio_by_index), ("video", video_by_index)):
        if any(type(i) is not int or i not in tracks or tracks[i].kind != kind for i in inputs):
            raise ValueError("invalid_track_binding")

    out = Sources()
    sync = manifest.synchronization
    reason = sync.reason if sync else "missing_media_clock"
    summaries = []
    segments = []
    for index, track in tracks.items():
        local = Sources()
        start, end, error = _bounds(sync, index)
        sid = sync.segments[index].track_id if sync else None
        clock = sync.segments[index].media if sync else None
        points = (
            [[a.playback_ns, a.shared_ns - sync.origin_ns] for a in clock.anchors]
            if start is not None and sync is not None and sync.origin_ns is not None and clock is not None
            else []
        )
        if start is None and not reason:
            reason = "invalid_media_span"
        if index in audio_by_index:
            row = audio_by_index[index]
            read_audio(local, {"tracks": [row]}, {index: start})
            out.speech.extend(local.speech)
        if index in video_by_index:
            read_video(local, video_by_index[index], start, config.video_fps, None)
            summary = clean(local.visual_summary.get("visual_quality") or {})
            summaries.append((index, summary))
            if start is not None and any(r["start_ms"] is not None and r["start_ms"] >= end for r in local.evidence):
                local.limitations.add("video_duration_mismatch")
        lead = _leading_ms(local, track.kind)
        if lead is None:
            local.limitations.add(track.kind + "_invalid_clock")
        elif points and start is not None and end is not None and error is not None:
            if index in audio_by_index:
                actual = ms(audio_by_index[index].get("duration_sec"), 1000)
                if actual is None or abs(actual + lead - (end - start)) > error:
                    local.limitations.add("audio_duration_mismatch")
            for r in local.evidence:
                if r["start_ms"] is None:
                    continue
                source = r["source"]
                t = source.get("timestamp_ms") if track.kind == "video" else source["start_sec"] * 1000
                left = _map_ms(points, t + lead)
                right = _map_ms(points, min(points[-1][0] / 1000000, r["end_ms"] - start + lead))
                if left is None or right is None or round(left) >= round(right):
                    local.limitations.add(track.kind + "_invalid_clock")
                    break
                r["start_ms"], r["end_ms"] = round(left), round(right)
        if local.limitations.intersection(
            {
                "audio_duration_mismatch",
                "video_duration_mismatch",
                "audio_invalid_clock",
                "audio_conflicting_offsets",
                "video_conflicting_offsets",
                "video_invalid_clock",
                "video_incomplete",
                "video_unverified_sample_count",
                "invalid_video_timestamp",
            }
        ):
            reason = "inconsistent_analytics_clock"
            start = end = error = None
        segments.append(
            dict(
                index=index,
                kind=track.kind,
                track_id=sid,
                start_ms=start,
                end_ms=end,
                duration_ms=end - start if start is not None and end is not None else None,
                uncertainty_ms=error,
                timing_source=clock.source if clock else None,
                clock_points=points,
            )
        )
        for r in local.evidence:
            r["source"].update(segment_index=index, track_id=sid, uncertainty_ms=error)
            if start is None or end is None:
                r["start_ms"] = r["end_ms"] = None
            elif r["end_ms"] is not None:
                r["end_ms"] = min(end, r["end_ms"])
        out.evidence.extend(local.evidence)
        out.limitations.update(local.limitations)

    if reason:
        out.limitations.add(reason)
        # زمان اعلام شده در خروجی تحلیل به تنهایی جایگزین اثبات ساعت مشترک نیست.
        for r in out.evidence:
            r["start_ms"] = r["end_ms"] = None
        for s in segments:
            s["start_ms"] = s["end_ms"] = None
            s["clock_points"] = []
        for speech in out.speech:
            speech["offset_ms"] = None
    if len(summaries) == 1:
        out.visual_summary = {"visual_quality": summaries[0][1]}
    elif summaries:
        # برای هر قطعه سقف کیفیت مستقل حفظ می‌شود.
        caps = {i: q.get("confidence") for i, q in summaries}
        for r in out.evidence:
            cap = caps.get(r["source"]["segment_index"])
            if number(cap) and 0 <= cap <= 100 and r.get("confidence") is not None:
                r["confidence"] = min(cap, r["confidence"])
    result = _finish(out, duration_ms, config)
    result["module_quality"]["synchronization"] = dict(
        status="unavailable" if reason else "synchronized",
        reason=reason,
        origin_ns=str(sync.origin_ns) if sync and not reason else None,
        segments=segments,
        gaps=_gaps(segments),
        video_summaries=[dict(index=i, quality=q) for i, q in summaries],
    )
    return result
