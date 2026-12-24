"""مرجع مستقل زمان فریم ها از عبارت setpts و مبدا صوت از تعداد نمونه مشخص است."""

import shutil
import subprocess

import pytest

from app.media_pts import position
from app.interview_analytics.recording import playback_positions, fuse_recording
from app.interview_analytics.report import build_report
from app.interview_analytics.fusion import FusionConfig
from tests.unit.test_recording_sync import state, verify, video, audio, run

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg and ffprobe required"
)


def make_clip(tmp_path, ext, gap=False, independent=False):
    path = tmp_path / ("recording." + ext)
    # شش فریم، زمان های نامنظم، و سکوت دیجیتال با مبدا مستقل و مشخص.
    audio_filter = "asetpts=PTS+1024" + ("+gte(T\\,1)*8820" if gap else "")
    options = ["-an"] if independent else ["-af", audio_filter]
    if ext == "mp4":
        options += ["-movie_timescale", "441000", "-video_track_timescale", "10000", "-c:a", "alac"]
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "color=s=128x72:r=5:d=1.2",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:d=2",
            "-vf",
            "settb=1/10000,setpts=9697+2000*N+300*N*N",
            "-enc_time_base:v",
            "1:10000",
            "-fps_mode",
            "passthrough",
            "-c:v",
            "libx264" if ext == "mp4" else "libvpx",
            "-threads",
            "1",
            *options,
            str(path),
        ],
        check=True,
        timeout=15,
    )
    return path


def sampled(path):
    cv2 = pytest.importorskip("cv2")
    from app.video_analytics.sampling import sample_video

    cap = cv2.VideoCapture(str(path))
    old = []
    try:
        while cap.grab():
            old.append(cap.get(cv2.CAP_PROP_POS_MSEC))
    finally:
        cap.release()
    rows = []
    sample_video(path, rows.extend, fps=5)
    return old, rows


@pytest.mark.parametrize("ext", ["mp4", "webm"])
@pytest.mark.parametrize("independent", [True, False])
def test_original_pts_per_frame(tmp_path, ext, independent):
    old, rows = sampled(make_clip(tmp_path, ext, independent=independent))
    base = 969.7 if ext == "mp4" else 970
    expected = [base + 200 * i + 30 * i * i for i in range(6)]
    assert len(rows) == len(old) == 6
    assert [r.presentation["media_ms"] for r in rows] == pytest.approx(expected, abs=1e-6)
    assert [r.timestamp_ms for r in rows] == pytest.approx([v - base for v in expected])
    assert all(r.timeline_ms is None for r in rows)
    assert max(abs(t - x) for t, x in zip(old, expected)) == pytest.approx(base)
    assert rows[0].presentation["time_base_den"] == (10000 if ext == "mp4" else 1000)
    if not independent and ext == "mp4":
        assert rows[0].presentation["seek_ms"] == pytest.approx(946.48)


@pytest.mark.parametrize("gap", [True, False])
def test_audio_clock_and_gap(tmp_path, gap):
    from app.audio_analytics.engine import decode, audio_clock

    path = make_clip(tmp_path, "mp4", gap)
    raw = decode(path, tmp_path / "out.wav", 0)
    clock = audio_clock(path, len(raw))
    assert clock["first_pts"] == 1024 and clock["time_base_den"] == 44100
    assert position(clock, 1024)[0] == pytest.approx(1024000 / 44100)
    assert clock["continuous"] is not gap
    if gap:
        doc, _, _ = verify(state(("audio", 0, 1000), ("video", 0, 1000)))
        a = audio()
        a["tracks"][0]["presentation"] = clock
        result = run(doc, a=a)
        assert playback_positions(result, 100) is None
        assert result["module_quality"]["synchronization"]["status"] == "unavailable"


def test_file_seek_and_evidence(tmp_path):
    _, rows = sampled(make_clip(tmp_path, "mp4"))
    batches = video(*(r.timestamp_ms for r in rows))
    for sample, r in zip(batches[0]["samples"], rows):
        sample["presentation"] = r.presentation
    doc, _, _ = verify(state(("audio", 0, 3000), ("video", 0, 3000)))

    def fuse():
        return fuse_recording(
            manifest=doc,
            duration_ms=3000,
            audio=audio(3),
            video_by_index={1: batches},
            config=FusionConfig(video_fps=5),
        )

    result = fuse()
    report = build_report(result, recording_ref="rec1")
    first = next(e for e in report["evidence"] if e["kind"] == "video")
    assert first["source"]["presentation"]["pts"] == 9697
    assert first["start_ms"] == 946
    assert playback_positions(result, 0) is None
    assert playback_positions(result, 946)["playback_ms"] == pytest.approx(946.48)
    assert playback_positions(result, 946.48)["playback_ms"] == pytest.approx(946.48)
    assert playback_positions(result, 1160) is None
    batches[0]["samples"][3]["presentation"]["pts"] += 200
    assert playback_positions(fuse(), 946.48) is None


def test_anchor_slope_and_inverse():
    media = state(("audio", 0, 1000), ("video", 0, 1000))
    clock = media["tracks"]["T1"]["media_clock"]
    clock["uncertainty_ns"] = 4000000
    clock["anchors"][1]["shared_ns"] += 3000000
    doc, _, _ = verify(media)
    result = run(doc)
    assert playback_positions(result, 503)["playback_ms"] == 500
    assert playback_positions(result, 251.5)["playback_ms"] == 250
    assert playback_positions(result, 751.5)["playback_ms"] == 750


def test_untrusted_clock_cannot_enable_playback(tmp_path):
    _, rows = sampled(make_clip(tmp_path, "webm"))
    batches = video(0)
    batches[0]["samples"][0]["presentation"] = rows[0].presentation
    doc, _, _ = verify(state(("audio", None, 3000), ("video", None, 3000)))
    result = run(doc, 3000, audio(3), {1: batches})
    assert playback_positions(result, 946) is None
    assert build_report(result, recording_ref="rec1")["tags"] == []


def test_decoder_clock_jump_is_rejected(tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    from app.video_analytics.sampling import SamplingError, sample_video

    path = make_clip(tmp_path, "mp4")
    real = cv2.VideoCapture()

    class Jump:
        def __getattr__(self, key):
            return getattr(real, key)

        def get(self, key):
            t = real.get(key)
            return t + 50 if key == cv2.CAP_PROP_POS_MSEC and t > 500 else t

    monkeypatch.setattr(cv2, "VideoCapture", Jump)
    with pytest.raises(SamplingError, match="video_decode_failed"):
        sample_video(path, lambda batch: None)
    assert not real.isOpened()
