"""مرجع زمانی مستقل از شروع کار Egress و ترتیب دریافت پیام ها."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import UUID
from typing import TypedDict, NotRequired

import pytest
from pydantic import ValidationError

from app.audio_analytics.authorization import validate_manifest
from app.audio_analytics.contracts import Manifest
from app.audio_analytics.engine import decode
from app.audio_analytics.storage import Rejected
from app.interview_analytics import FusionConfig
from app.interview_analytics.recording import fuse_recording, playback_positions
from app.interview_media.worker import build_manifest, file_timing

INTERVIEW = SimpleNamespace(
    tenant_id=UUID(int=1),
    id=UUID(int=2),
    consent_version="test",
    consent_accepted_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
)
PREFIX = f"interviews/{INTERVIEW.tenant_id.hex}/{INTERVIEW.id.hex}/room/"
BASE = 1_710_000_000_000_000_000


class AudioFixture(TypedDict):
    tenant_id: str
    interview_id: str
    tracks: list[dict]


def playback_ms(result, timestamp):
    position = playback_positions(result, timestamp)
    assert position is not None
    return position["playback_ms"]


class SegmentFixture(TypedDict):
    kind: str
    bytes: int
    egress_id: str
    key: str
    status: str
    file_timing: dict[str, int | None]
    media_clock: NotRequired[dict]


def segment(kind, start, duration, i):
    data = SegmentFixture(
        kind=kind,
        bytes=100,
        egress_id=f"E{i}",
        key=f"{PREFIX}track{i}.{'ogg' if kind == 'audio' else 'webm'}",
        status="verified",
        file_timing=file_timing(
            SimpleNamespace(started_at=BASE + i * 123456789, ended_at=BASE + 9000000000, duration=3000000000)
        ),
    )
    if start is not None:
        data["media_clock"] = dict(
            source="verified_recorder_clock",
            clock_id="clock1",
            continuous=True,
            uncertainty_ns=1_000_000,
            anchors=[
                dict(playback_ns=t * 1000000, shared_ns=BASE + (start + t) * 1000000)
                for t in (0, duration // 2, duration)
            ],
        )
    return data


def state(*spec: tuple[str, int | None, int]):
    return {"tracks": {f"T{i}": segment(s[0], s[1], s[2], i) for i, s in enumerate(spec)}}


def verify(media):
    doc = Manifest.model_validate(build_manifest(INTERVIEW, media))
    event = dict(
        tenant_id=str(doc.tenant_id),
        interview_id=str(doc.interview_id),
        recording_url=f"s3://private/{PREFIX}manifest.json",
    )
    row: dict = dict(
        room_id="room", media_state=media, consent_version="test", consent_accepted_at=INTERVIEW.consent_accepted_at
    )
    assert validate_manifest(event, row, doc, "private") == PREFIX
    return doc, event, row


def audio(duration: float = 1) -> AudioFixture:
    return AudioFixture(
        tenant_id=str(INTERVIEW.tenant_id),
        interview_id=str(INTERVIEW.id),
        tracks=[
            dict(
                track_index=0,
                duration_sec=duration,
                windows=[dict(start_sec=0, end_sec=duration, quality="low_audio_quality", snr_db=2)],
            )
        ],
    )


def video(*times):
    return [
        {
            "samples": [
                dict(
                    index=i,
                    timestamp_ms=t,
                    timeline_ms=None,
                    face_status="no_face",
                    visual_quality=dict(modules={"head_pose": 0}, status="insufficient_visual_data", confidence=0),
                )
                for i, t in enumerate(times)
            ]
        },
        {"summary": {"frames_sampled": len(times), "visual_quality": {"confidence": 0}}},
    ]


def run(doc, duration=2000, a=None, v=None):
    return fuse_recording(
        manifest=doc,
        duration_ms=duration,
        audio=a or audio(),
        video_by_index=v or {1: video(0, 500)},
        config=FusionConfig(video_fps=2),
    )


@pytest.mark.parametrize("a,v", [(0, 0), (0, 371), (405, 0), (2000, 2600)])
def test_media_clock_not_egress_clock(a, v):
    doc, _, _ = verify(state(("audio", a, 1000), ("video", v, 1000)))
    assert doc.synchronization is not None
    assert doc.synchronization.origin_ns == BASE + min(a, v) * 1000000
    assert [t.offset_sec for t in doc.tracks] == [(a - min(a, v)) / 1000, (v - min(a, v)) / 1000]
    result = run(doc)
    pos = playback_positions(result, v - min(a, v) + 123)
    assert pos == dict(track_id="T1", segment_index=1, playback_ms=123, uncertainty_ms=2)
    events = [e for w in result["timeline"] for e in w["concurrent_events"]]
    assert events[0]["start_ms"] == abs(a - v)
    assert events[-1]["end_ms"] == 1000
    assert playback_positions(result, v - min(a, v) + 1000) is None


def test_unproven_file_times_do_not_enable_alignment():
    doc, _, _ = verify(state(("audio", None, 1000), ("video", None, 1000)))
    assert doc.synchronization is not None
    assert doc.synchronization.reason == "missing_media_clock"
    assert doc.synchronization.segments[0].file_timing is not None
    assert doc.synchronization.segments[0].file_timing.started_at == BASE
    assert all(t.offset_sec is None for t in doc.tracks)
    assert file_timing(SimpleNamespace(duration=-1, started_at=0)) == dict(
        started_at=None, ended_at=None, duration=None
    )
    a = audio()
    a["tracks"][0]["timeline_offset_sec"] = 0
    v = video(0)
    v[0]["samples"][0]["timeline_ms"] = 0
    result = run(doc, a=a, v={1: v})
    assert all(r["start_ms"] is None for r in result["evidence"])
    assert not any(w["concurrent_events"] for w in result["timeline"])
    assert result["quality_confidence"]["overall"] is None


@pytest.mark.parametrize("version", [1, 2])
def test_legacy(version):
    doc = build_manifest(INTERVIEW, state(("audio", None, 1000), ("video", None, 1000)))
    doc.pop("synchronization")
    doc["version"] = version
    for t in doc["tracks"]:
        t.pop("offset_sec")
    result = run(Manifest.model_validate(doc))
    assert playback_positions(result, 0) is None
    assert result["module_quality"]["synchronization"]["status"] == "unavailable"
    assert any(r["source"].get("timestamp_ms") == 500 for r in result["evidence"])


def test_segments_and_variable_frame_times():
    doc, _, _ = verify(state(("audio", 0, 3000), ("video", 100, 800), ("video", 1500, 1000)))
    result = run(doc, 3000, audio(3), {2: video(0, 310.25, 729), 1: video(0, 201, 550)})
    sync = result["module_quality"]["synchronization"]
    assert sync["gaps"] == [dict(kind="video", start_ms=900, end_ms=1500)]
    assert playback_positions(result, 970) is None
    assert playback_ms(result, 1810) == 310
    assert any(r["start_ms"] == 1810 and r["source"]["timestamp_ms"] == 310.25 for r in result["evidence"])
    assert all(e["end_ms"] <= 900 or e["start_ms"] >= 1500 for w in result["timeline"] for e in w["concurrent_events"])


@pytest.mark.parametrize("error", ["clock_drift", "different_clocks", "discontinuous_media", "nonmonotonic_clock"])
def test_failed_reference(error):
    media = state(("audio", 0, 1800000), ("video", 95, 1800000))
    assert "media_clock" in media["tracks"]["T1"]
    clock = media["tracks"]["T1"]["media_clock"]
    if error == "clock_drift":
        clock["anchors"][1]["shared_ns"] += 100_000_000
    elif error == "different_clocks":
        clock["clock_id"] = "other"
    elif error == "discontinuous_media":
        clock["continuous"] = False
    else:
        clock["anchors"][1]["playback_ns"] = 0
    doc, _, _ = verify(media)
    assert doc.synchronization is not None
    assert doc.synchronization.reason == error
    assert all(t.offset_sec is None for t in doc.tracks)


def test_long_reference_and_conflicting_duration():
    media = state(("audio", 0, 1800000), ("video", 95, 1800000))
    sparse, _, _ = verify(deepcopy(media))
    assert sparse.synchronization is not None
    assert sparse.synchronization.reason == "sparse_clock_anchors"
    for track in media["tracks"].values():
        assert "media_clock" in track
        clock = track["media_clock"]
        start = clock["anchors"][0]["shared_ns"]
        clock["anchors"] = [dict(playback_ns=t, shared_ns=start + t) for t in range(0, 1800000000001, 60000000000)]
    doc, _, _ = verify(media)
    result = fuse_recording(manifest=doc, duration_ms=1800095, video_by_index={1: video(1799820)})
    assert playback_ms(result, 1799915) == 1799820
    assert result["evidence"][0]["end_ms"] == 1800095
    assert run(doc)["module_quality"]["synchronization"]["reason"] == "inconsistent_analytics_clock"


def test_binding_and_provenance():
    doc, event, row = verify(state(("audio", 0, 1000), ("video", 0, 1000)))
    changed = deepcopy(row)
    changed["media_state"]["tracks"]["T1"]["egress_id"] = "unknown"
    with pytest.raises(Rejected):
        validate_manifest(event, changed, doc, "private")
    assert doc.synchronization is not None and doc.synchronization.segments[0].media is not None
    doc.synchronization.segments[0].media.uncertainty_ns += 1
    with pytest.raises(Rejected):
        validate_manifest(event, row, doc, "private")
    with pytest.raises(ValueError, match="identity"):
        run(doc, a=dict(audio(), tenant_id=str(UUID(int=4))))
    with pytest.raises(ValueError, match="binding"):
        run(doc, v={0: video(0)})


def test_offset_substitution():
    doc = build_manifest(INTERVIEW, state(("audio", 0, 1000), ("video", 220, 1000)))
    doc["tracks"][1]["offset_sec"] = 0
    with pytest.raises(ValidationError):
        Manifest.model_validate(doc)


def test_no_event_inside_uncertainty():
    doc, _, _ = verify(state(("audio", 0, 1000), ("video", 999, 1000)))
    assert not any(w["concurrent_events"] for w in run(doc)["timeline"])


def _frames(path, kind):
    command = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        kind + ":0",
        "-read_intervals",
        "%+5",
        "-show_entries",
        "frame=pts_time,nb_samples",
        "-of",
        "json",
        str(path),
    ]
    return json.loads(subprocess.check_output(command, timeout=45))["frames"]


@pytest.mark.parametrize("name,skip_audio,skip_video", [("strategy", 0, 10), ("interview25", 21, 0)])
def test_reference_recording(name, skip_audio, skip_video):
    """زمان های میانی فایل اصلی در ساخت مانیفست به کار نمی‌روند."""
    path = Path("models/video/preview") / (name + ".webm")
    if not path.is_file() or not all(shutil.which(x) for x in ("ffmpeg", "ffprobe")):
        pytest.skip("local reference WebM and ffmpeg/ffprobe required")
    raw_a = _frames(path, "a")[skip_audio : skip_audio + 151]
    raw_v = _frames(path, "v")[skip_video : skip_video + 76]
    assert len(raw_a) == 151 and len(raw_v) == 76

    def pts(frame):
        return round(float(frame["pts_time"]) * 1000)

    a0, v0 = pts(raw_a[0]), pts(raw_v[0])
    origin = min(a0, v0)
    with TemporaryDirectory() as tmp:
        a, v = Path(tmp) / "a.wav", Path(tmp) / "v.mkv"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-threads",
                "1",
                "-i",
                str(path),
                "-map",
                "0:a:0",
                "-af",
                f"atrim=start_pts={a0*48}:end_pts={pts(raw_a[-1])*48},asetpts=N/SR/TB",
                "-c:a",
                "pcm_s16le",
                str(a),
                "-map",
                "0:v:0",
                "-vf",
                f"trim=start_frame={skip_video}:end_frame={skip_video+75},setpts=PTS-STARTPTS,scale=160:90",
                "-c:v",
                "ffv1",
                "-enc_time_base",
                "1:1000",
                "-fps_mode",
                "passthrough",
                str(v),
            ],
            check=True,
            timeout=60,
        )
        duration = len(decode(a, Path(tmp) / "mono.wav", 0)) / 16000
        local_v = _frames(v, "v")
    assert len(local_v) == 75
    media = state(("audio", a0, pts(raw_a[-1]) - a0), ("video", v0, pts(raw_v[-1]) - v0))
    for t in media["tracks"].values():
        assert "media_clock" in t
        t["media_clock"]["source"] = "shared_media_pts"
        t["media_clock"]["anchors"].pop(1)
    doc, _, _ = verify(media)
    track = audio(duration)
    cuts = [0] + [sum(f["nb_samples"] for f in raw_a[:k]) / 48000 for k in range(10, 150, 10)] + [duration]
    track["tracks"][0]["windows"] = [
        dict(start_sec=x, end_sec=y, quality="low_audio_quality") for x, y in zip(cuts, cuts[1:])
    ]
    result = fuse_recording(
        manifest=doc,
        duration_ms=4000,
        audio=track,
        video_by_index={1: video(*(pts(f) for f in local_v[::5]))},
        config=FusionConfig(video_fps=5),
    )
    assert result["module_quality"]["synchronization"]["status"] == "synchronized"
    mapped_a = [r for r in result["evidence"] if r["kind"] == "audio"][1:]
    mapped_v = [r for r in result["evidence"] if r["kind"] == "video"][1:]
    assert len(mapped_a) == len(mapped_v) == 14
    errors_a = [abs(r["start_ms"] + origin - pts(raw_a[i * 10])) for i, r in enumerate(mapped_a, 1)]
    raw_errors = [abs(a0 + cuts[i] * 1000 - pts(raw_a[i * 10])) for i in range(1, 15)]
    errors_v = [abs(r["start_ms"] + origin - pts(raw_v[i * 5])) for i, r in enumerate(mapped_v, 1)]
    playback = [abs(playback_ms(result, pts(raw_v[i * 5]) - origin) - pts(local_v[i * 5])) for i in range(1, 15)]
    print(
        "offset, audio MAE/max, video max, playback max, raw audio max (ms)",
        v0 - a0,
        sum(errors_a) / 14,
        max(errors_a),
        max(errors_v),
        max(playback),
        max(raw_errors),
    )
    assert max(errors_a + errors_v + playback + raw_errors) <= 1
