"""بازه‌های معتبر پخش از همان بایت‌های ورودی تحلیل تصویر."""

import hashlib
import json
import math
import re

from fastapi import HTTPException
from fastapi.responses import Response, StreamingResponse

from app.audio_analytics.references import recording_digest
from app.audio_analytics.storage import ENCRYPTION, ObjectStore, object_key
from app.audio_analytics.timing import Synchronization
from app.core.config import settings
from app.media_pts import position
from .recording import _map_ms
from .report import VERSION

LEGACY_BLOCK = 4 * 1024 * 1024
BLOCK = 512 * 1024
HEADERS = {"Cache-Control": "private, no-store", "Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff"}


def fingerprint(source):
    return hashlib.sha256(json.dumps(source, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def blocks(path):
    with path.open("rb") as source:
        return [hashlib.sha256(chunk).hexdigest() for chunk in iter(lambda: source.read(BLOCK), b"")]


def bind(media, digest, hashes):
    return dict(
        version=VERSION,
        recording_ref=digest,
        hashes=hashes,
        block_size=BLOCK,
        state=fingerprint([media["tracks"], media["synchronization"]]),
    )


def resolve(report, row):
    """خروجی عمومی فقط شامل مختصات نسبی و شناسهٔ غیرقابل استفاده برای دسترسی مستقیم است."""
    try:
        return _resolve(report, row)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError):
        return []


def _resolve(report, row):
    binding = report.module_quality.get("playback")
    if not binding or report.status != "completed":
        return []
    media = row["media_state"]
    ref = recording_digest(row["recording_url"], row["consent_accepted_at"])
    sync = Synchronization.model_validate(media["synchronization"])
    stored = report.module_quality["synchronization"]
    expected = bind(media, ref, binding["hashes"])
    if "block_size" not in binding:
        expected.pop("block_size")
    if (
        binding != expected
        or report.analysis_version != VERSION
        or report.summary["recording_ref"] != ref
        or sync.origin_ns is None
        or report.summary["synchronization"] != "synchronized"
        or stored["status"] != "synchronized"
        or stored.get("reason")
        or stored["origin_ns"] != str(sync.origin_ns)
        or any(t.media is None or t.media.uncertainty_ns > 200_000_000 for t in sync.segments)
    ):
        return []
    prefix = f"interviews/{report.tenant_id.hex}/{report.interview_id.hex}/{row['room_id']}/"
    bucket = settings.INTERVIEW_RECORDING_S3_BUCKET
    object_key(row["recording_url"], bucket, prefix)
    result = []
    videos = [s for s in stored["segments"] if s["kind"] == "video"]
    for s in videos:
        index = s["index"]
        segment = sync.segments[index]
        track = media["tracks"][segment.track_id]
        key = track["key"]
        object_key(f"s3://{bucket}/{key}", bucket, prefix)
        points = [[a.playback_ns, a.shared_ns - sync.origin_ns] for a in segment.media.anchors]
        duration = points[-1][0] / 1e6
        hashes = binding["hashes"].get(str(index))
        if (
            index < 0
            or s["track_id"] != segment.track_id
            or track["egress_id"] != segment.egress_id
            or track["status"] != "verified"
            or track.get("role", "candidate") != "candidate"
            or track["kind"] != "video"
            or not key.endswith((".webm", ".mp4"))
            or not hashes
            or len(hashes) != math.ceil(track["bytes"] / binding.get("block_size", LEGACY_BLOCK))
            or points != s["clock_points"]
            or any(not 0.99 <= (b[1] - a[1]) / (b[0] - a[0]) <= 1.01 for a, b in zip(points, points[1:]))
            or s["start_ms"] != round(points[0][1] / 1e6)
            or s["end_ms"] != round(points[-1][1] / 1e6)
            or not 0 <= s["start_ms"] < s["end_ms"] <= report.summary["duration_ms"]
        ):
            continue
        ranges = []
        frames = sorted(
            (r for r in report.evidence if r["kind"] == "video" and r["source"]["segment_index"] == index),
            key=lambda r: r["start_ms"],
        )
        for frame in frames:
            start, end = frame["start_ms"], frame["end_ms"]
            source = frame["source"]
            p = source.get("presentation")
            if not p or source["track_id"] != segment.track_id:
                continue
            media_ms, seek = position(p, p["pts"])
            mapped = _map_ms(points, start, True)
            if (
                seek is None
                or mapped is None
                or not 0 <= seek < duration
                or not abs(media_ms - p["media_ms"]) <= 0.001
                or not abs(seek - p["seek_ms"]) <= 0.001
                or not abs(mapped - seek) <= 2
                or not s["start_ms"] <= start < end <= s["end_ms"]
                or end - start > 600
            ):
                continue
            end = min(end, points[-1][1] / 1e6)
            if ranges and start < ranges[-1][1]:
                return []
            if ranges and start == ranges[-1][1]:
                ranges[-1][1] = end
            elif start < end:
                ranges.append([start, end])
        if ranges:
            result.append(
                dict(
                    index=index,
                    duration_ms=duration,
                    size=track["bytes"],
                    has_audio=bool(track.get("composite_id") and track["pair"][0]),
                    identity=fingerprint([ref, VERSION, index, binding["state"], hashes]),
                    anchors=[[a / 1e6, b / 1e6] for a, b in points],
                    ranges=ranges,
                )
            )
    result.sort(key=lambda item: item["anchors"][0][1])
    if any(a["anchors"][-1][1] > b["anchors"][0][1] for a, b in zip(result, result[1:])):
        return []
    return result


def deliver(row, report, part, header, head_only=False):
    size = part["size"]
    match = re.fullmatch(r"bytes=(\d{0,16})-(\d{0,16})", header or "")
    if match and any(match.groups()):
        left, right = match.groups()
        start = int(left) if left else max(0, size - int(right))
        end = min(size - 1, int(right) if left and right else size - 1)
    else:
        start, end = 0, size - 1
    if (header is not None and (not match or not any(match.groups()))) or not 0 <= start <= end < size:
        raise HTTPException(416, headers={**HEADERS, "Content-Range": f"bytes */{size}"})
    index = part["index"]
    state = row["media_state"]
    key = state["tracks"][state["synchronization"]["segments"][index]["track_id"]]["key"]
    hashes = report.module_quality["playback"]["hashes"][str(index)]
    block_size = report.module_quality["playback"].get("block_size", LEGACY_BLOCK)
    try:
        store = ObjectStore(settings)
        store.check_private()
        head = store.client.head_object(Bucket=store.bucket, Key=key)
        if head["ContentLength"] != size or head["ServerSideEncryption"] not in ENCRYPTION:
            raise ValueError
        if head_only:
            return Response(status_code=204, headers=HEADERS)

        def read(i):
            lo, hi = i * block_size, min(size, (i + 1) * block_size)
            data = store.client.get_object(
                Bucket=store.bucket, Key=key, IfMatch=head["ETag"], Range=f"bytes={lo}-{hi - 1}"
            )
            with data["Body"] as body:
                block = body.read(block_size + 1)
            if len(block) != hi - lo or hashlib.sha256(block).hexdigest() != hashes[i]:
                raise ValueError
            return block[max(start - lo, 0) : end + 1 - lo]

        first = read(start // block_size)
    except Exception:
        raise HTTPException(404, "ضبط در دسترس نیست.", headers=HEADERS) from None

    def chunks():
        yield first
        for i in range(start // block_size + 1, end // block_size + 1):
            try:
                yield read(i)
            except Exception:
                return

    headers = {**HEADERS, "Content-Length": str(end - start + 1)}
    if header:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(
        chunks(),
        status_code=206 if header else 200,
        headers=headers,
        media_type="video/webm" if key.endswith(".webm") else "video/mp4",
    )
