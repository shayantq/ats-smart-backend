"""قطعه‌های MP4 کارجو و محور زمان رسانهٔ ضبط‌شده، مستقل از ساعت درخواست ضبط."""

import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from livekit import api

from app.media_pts import position, probe

BUSY = {"starting", "uncertain", "recording", "ending"}
MAX_PARTS = 16


def candidate_pair(participants, identity, *, allow_single=False):
    microphones, cameras = [], []
    for participant in participants or ():
        if participant.identity != identity:
            continue
        for t in participant.tracks:
            if not t.sid or getattr(t, "muted", False):
                continue
            if t.source == api.TrackSource.MICROPHONE and t.type == api.TrackType.AUDIO:
                microphones.append(t.sid)
            if t.source == api.TrackSource.CAMERA and t.type == api.TrackType.VIDEO:
                cameras.append(t.sid)
    if len(microphones) == len(cameras) == 1 and microphones[0] != cameras[0]:
        return [microphones[0], cameras[0]]
    if allow_single and len(microphones) + len(cameras) == 1:
        return [microphones[0] if microphones else "", cameras[0] if cameras else ""]
    return None


def matches(info, room, job):
    request = info.track_composite
    return (
        info.room_name == room
        and request.room_name == room
        and [request.audio_track_id, request.video_track_id] == job["pair"]
        and len(request.file_outputs) == 1
        and request.file_outputs[0].filepath == job["key"]
        and info.egress_id == job.get("egress_id", info.egress_id)
    )


async def advance(provider, room, jobs, pair, egresses, consent, *, room_missing=False):
    for job in jobs:
        if job["status"] not in BUSY:
            continue
        found = [e for e in egresses if matches(e, room, job)]
        if len(found) != 1:
            if room_missing and not found:
                job["status"] = "discarded"
            elif not consent and job.get("egress_id"):
                await provider.stop_egress(job["egress_id"])
            continue
        info = found[0]
        job["egress_id"] = info.egress_id
        if info.status == api.EgressStatus.EGRESS_COMPLETE:
            job["status"] = (
                "complete"
                if (consent and len(info.file_results) == 1 and info.file_results[0].filename == job["key"])
                else "discarded"
            )
        elif info.status in (
            api.EgressStatus.EGRESS_STARTING,
            api.EgressStatus.EGRESS_ACTIVE,
            api.EgressStatus.EGRESS_ENDING,
        ):
            if info.status == api.EgressStatus.EGRESS_ENDING:
                job["status"] = "ending"
            elif not consent or pair != job["pair"]:
                await provider.stop_egress(info.egress_id)
                job["status"] = "ending"
            else:
                job["status"] = "recording" if info.status == api.EgressStatus.EGRESS_ACTIVE else "starting"
        else:
            job["status"] = "discarded"


def digest(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
        return h.hexdigest()


def inspect_file(path, audio, pair):
    common = [
        "-v",
        "error",
        "-threads",
        "1",
        "-protocol_whitelist",
        "file,pipe",
        "-format_whitelist",
        "mov,mp4,m4a,3gp,3g2,mj2",
    ]
    raw = subprocess.check_output(
        [
            "ffprobe",
            *common,
            "-show_entries",
            "format=duration:stream=codec_name,codec_type,duration,start_time",
            "-of",
            "json",
            str(path),
        ],
        timeout=120,
        stderr=subprocess.DEVNULL,
    )
    doc = json.loads(raw)
    streams = doc["streams"]
    expected = [codec for codec, sid in zip(("aac", "h264"), pair) if sid]
    if not expected or sorted(s["codec_name"] for s in streams) != expected:
        raise ValueError("unexpected_composite_streams")
    duration = round(float(doc["format"]["duration"]) * 1e9)
    if not 0 < duration <= 7200 * 10**9:
        raise ValueError("invalid_composite_duration")
    first = 0
    vc = None
    if pair[1]:
        vc, pts = probe(path)
        _, first = position(vc, min(pts))
        _, last = position(vc, max(pts))
        if first is None or last is None or first >= last or last * 1e6 > duration:
            raise ValueError("invalid_composite_clock")
    if not pair[0]:
        return duration, 0, 0, round(first * 1e6)
    ac, _ = probe(path, audio=True)
    _, lead = position(ac, ac["first_pts"])
    if not ac["continuous"] or lead is None or (vc is not None and ac["file_start_us"] != vc["file_start_us"]):
        raise ValueError("invalid_composite_clock")
    audio_start = round(lead * 1e6)
    length = round(ac["sample_count"] * 1e9 / ac["sample_rate"])
    if length <= 0 or audio_start + length > duration + 2_000_000:
        raise ValueError("invalid_audio_span")
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            *common,
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "flac",
            "-threads",
            "1",
            str(audio),
        ],
        check=True,
        timeout=300,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    derived, _ = probe(audio, audio=True)
    if (
        not derived["continuous"]
        or derived["first_pts"] != 0
        or abs(derived["sample_count"] / derived["sample_rate"] - length / 1e9) > 0.001
    ):
        raise ValueError("audio_derivation_mismatch")
    return duration, audio_start, length, round(first * 1e6)


def clock(identifier, start, duration):
    # محور جلسهٔ ضبط‌شده فقط شامل زمان فایل‌ها است. طول قطعی قطع ارتباط را حدس نمی‌زنیم.
    ticks = [*range(0, duration, 30_000_000_000), duration]
    return dict(
        clock_id=identifier,
        source="shared_media_pts",
        continuous=True,
        uncertainty_ns=2_000_000,
        anchors=[dict(playback_ns=t, shared_ns=start + t) for t in ticks],
    )


def materialize(storage, job, prefix, origin, identifier):
    key = job["key"]
    if not key.startswith(prefix) or "/" in key[len(prefix) :] or not key.endswith(".mp4"):
        raise ValueError("invalid_composite_key")
    storage._check_bucket()
    size = storage._verify_object(key)
    if size > 2**31:
        raise ValueError("oversized_composite")
    with TemporaryDirectory(prefix="ats-composite-") as directory:
        path, audio = Path(directory) / "source.mp4", Path(directory) / "audio.flac"
        response = storage.client.get_object(Bucket=storage.bucket, Key=key)
        with response["Body"] as body, path.open("xb") as target:
            if response["ContentLength"] != size or response.get("ServerSideEncryption") not in {
                "AES256",
                "aws:kms",
                "aws:kms:dsse",
            }:
                raise ValueError("invalid_composite_object")
            while chunk := body.read(1024 * 1024):
                target.write(chunk)
        if path.stat().st_size != size:
            raise ValueError("short_composite")
        duration, lead, length, first = inspect_file(path, audio, job["pair"])
        parent = job["egress_id"]
        # شناسهٔ فایل استخراج‌شده متمایز است و به کار واقعی Egress اشاره دارد.
        base = dict(status="verified", composite_id=parent, pair=job["pair"])
        sound = picture = None
        if job["pair"][0]:
            audio_key = key[:-4] + ".flac"
            with audio.open("rb") as f:
                storage.client.put_object(Bucket=storage.bucket, Key=audio_key, Body=f, ContentType="audio/flac")
            if storage._verify_object(audio_key) != audio.stat().st_size:
                raise ValueError("short_audio")
            sound = dict(
                **base,
                kind="audio",
                key=audio_key,
                bytes=audio.stat().st_size,
                sha256=digest(audio),
                egress_id=parent + ":audio",
                media_clock=clock(identifier, origin + lead, length),
            )
        if job["pair"][1]:
            picture = dict(
                **base,
                kind="video",
                key=key,
                bytes=size,
                sha256=digest(path),
                first_video_ns=first,
                egress_id=parent,
                media_clock=clock(identifier, origin, duration),
            )
        return sound, picture, max(duration, lead + length)


async def prepare(storage, jobs, prefix, identifier):
    tracks = {}
    elapsed = 0
    for i, job in enumerate(jobs):
        if job["status"] != "complete":
            continue
        try:
            audio, video, duration = await asyncio.to_thread(materialize, storage, job, prefix, elapsed, identifier)
        except (ValueError, KeyError, subprocess.SubprocessError):
            job["status"] = "invalid"
            continue
        if audio:
            tracks[f"{i:02}:a"] = audio
        if video:
            tracks[f"{i:02}:v"] = video
        elapsed += duration
    return tracks


def new_job(prefix, pair):
    return dict(key=prefix + "candidate-" + uuid4().hex + ".mp4", pair=pair, status="starting")
