"""تست هم زمانی، کیفیت و شواهد با داده ساختگی."""

import json
from copy import deepcopy
import pytest

from app.interview_analytics import FusionConfig, fuse


def audio(
    start: float = 0, end: float = 3, offset: float | None = 0, quality="ok", rms: float | None = 0
) -> dict[str, list[dict]]:
    window = dict(start_sec=start, end_sec=end, quality=quality, snr_db=20, rms_dbfs=rms, acoustics=None)
    return dict(
        tracks=[
            dict(
                track_index=0,
                timeline_offset_sec=offset,
                duration_sec=end,
                windows=[window],
                speech=dict(recording_wpm=0, long_pauses=[]),
            )
        ]
    )


def frame(t, offset: float | None = 0, missing=False) -> dict:
    return dict(
        timestamp_ms=t,
        timeline_ms=None if offset is None else t + offset,
        index=t,
        face_status="no_face" if missing else "single_face",
        pose_status="single_pose",
        head_pose=None if missing else dict(yaw_deg=0, pitch_deg=0, roll_deg=0),
        upper_body=dict(shoulder_center=dict(x_px=0, y_px=1)),
        visual_quality=dict(
            status="insufficient_visual_data" if missing else "available",
            issues=["no_face"] if missing else [],
            modules=dict(head_pose=0 if missing else 100, upper_body=100),
            confidence=50 if missing else 100,
        ),
    )


def stream(*rows, cap: float | None = 100) -> list[dict]:
    return [{"samples": list(rows)}, {"summary": dict(frames_sampled=len(rows), visual_quality=dict(confidence=cap))}]


def run(a=None, v=(), duration=1000, **kw):
    return fuse(audio=a, video=iter(v), duration_ms=duration, config=FusionConfig(video_fps=2), **kw)


def segments(result):
    return [s for w in result["timeline"] for s in w["segments"]]


def events(result):
    return [s for w in result["timeline"] for s in w["concurrent_events"]]


def test_sync_and_zero_measurements():
    result = run(audio(end=1), stream(frame(0), frame(500)))
    first, second = segments(result)
    assert first["audio_id"] == second["audio_id"]
    assert first["video_id"] != second["video_id"]
    assert result["evidence"][first["audio_id"]]["rms_dbfs"] == 0
    assert result["evidence"][first["video_id"]]["values"]["head_pose"]["yaw_deg"] == 0
    assert result["quality_confidence"]["overall"] == 100
    assert result["module_quality"]["unsupported"]["stress"] is None
    assert not events(result)


def test_offset_preserves_evidence_and_excludes_padding():
    result = run(audio(0.125, 0.375, 0.25), stream(frame(0, 200)), video_end_ms=600)
    both = [s for s in segments(result) if not s["gaps"]]
    assert [(s["start_ms"], s["end_ms"]) for s in both] == [(375, 600)]
    assert result["evidence"][both[0]["audio_id"]]["source"]["start_sec"] == 0.125
    assert result["evidence"][both[0]["video_id"]]["source"]["timestamp_ms"] == 0
    assert result["quality_confidence"]["overall"] == 22.5


@pytest.mark.parametrize(
    "a,v,gaps", [(None, (), ["audio", "video"]), (audio(), (), ["video"]), (None, stream(frame(0)), ["audio"])]
)
def test_unavailable(a, v, gaps):
    result = run(a, v)
    assert segments(result)[0]["gaps"] == gaps
    assert result["quality_confidence"]["overall"] is None
    assert all(result["quality_confidence"][k] is None for k in gaps)


def test_unproven_origin_and_supplied_offset():
    a = audio(offset=None)
    v = stream(frame(0, None))
    res = run(a, v)
    assert all(e["start_ms"] is None for e in res["evidence"])
    assert {"audio_missing_offset", "video_missing_offset"} <= set(res["module_quality"]["limitations"])
    assert run(a, v, audio_offsets_ms={0: 0}, video_offset_ms=100)["quality_confidence"]["overall"] == 50


def test_window_clock_and_conflicting_metadata():
    a = audio(offset=None)
    a["tracks"][0]["windows"][0]["timeline_start_sec"] = 0.125
    assert run(a)["evidence"][0]["start_ms"] == 125
    result = run(a, stream(frame(0), frame(500, 100)), audio_offsets_ms={0: 0})
    assert {"audio_conflicting_offsets", "video_conflicting_offsets"} <= set(result["module_quality"]["limitations"])
    assert not events(result)


def test_deterministic_reordering_duplicates():
    a = audio(end=1)
    w = a["tracks"][0]["windows"]
    w.append(deepcopy(w[0]))
    rows = [frame(500), frame(0), frame(0)]
    first = run(a, stream(*rows))
    assert first == run(a, stream(*reversed(rows)))
    assert len(first["evidence"]) == 3
    assert first["quality_confidence"]["overall"] == 100


def test_ambiguous_frames_never_double_count():
    result = run(audio(), stream(frame(0), frame(0, missing=True)))
    assert "ambiguous_video" in result["module_quality"]["limitations"]
    assert segments(result)[0]["video_id"] is None
    assert result["quality_confidence"]["overall"] == 0


def test_invalid_and_independent_modules():
    v = frame(0)
    v["head_pose"]["pitch_deg"] = float("nan")
    result = run(audio(end=1), stream(v))
    row = result["evidence"][segments(result)[0]["video_id"]]
    assert row["values"]["head_pose"] is None and row["values"]["upper_body"]
    assert result["quality_confidence"]["overall"] == 25
    json.dumps(result, allow_nan=False)


def test_bad_intervals_and_numbers():
    a = audio(end=1, rms=float("inf"))
    a["tracks"][0]["windows"].append(dict(start_sec=1, end_sec=0))
    result = run(a, stream(frame(-1)))
    assert segments(result)[0]["gaps"] == ["audio", "video"]
    assert "invalid_video_timestamp" in result["module_quality"]["limitations"]
    json.dumps(result, allow_nan=False)


def test_gap_and_unequal_lengths():
    result = run(audio(end=0.75), stream(frame(0), frame(1500)), duration=2000)
    assert segments(result)[-2]["gaps"] == ["audio", "video"]
    assert segments(result)[-1]["gaps"] == ["audio"]
    assert result["quality_confidence"]["overall"] == 25


def test_quality_coincidence_exact_not_same_bucket():
    v = stream(frame(0, missing=True), frame(500))
    result = run(audio(0.25, 0.75, quality="low_audio_quality"), v)
    (event,) = events(result)
    assert (event["start_ms"], event["end_ms"]) == (250, 500)
    assert event["video"]["face_not_detected"] and event["audio"]["low_audio_quality"]
    assert not events(run(audio(0.5, 1, quality="low_audio_quality"), v))


def test_pause_overlaps_prior_movement_interval():
    a = audio()
    a["tracks"][0]["speech"]["long_pauses"] = [dict(start_sec=0.25, end_sec=2.5)]
    b = frame(500)
    b["upper_body"]["interval_ms"] = 500
    b["upper_body"]["shoulder_center"]["speed_px_s"] = 12
    (event,) = events(run(a, stream(frame(0), b), 3000))
    assert (event["start_ms"], event["end_ms"]) == (250, 500)
    assert event["video"]["movement"]["shoulder_speed_px_s"] == 12
    assert event["audio"]["pause_ids"]
    assert not events(run(a, stream(b), 3000))


def test_acoustic_delta_only_across_contiguous_windows():
    a = audio(0.5, 1, rms=-12)
    windows = a["tracks"][0]["windows"]
    windows.append(dict(windows[0], start_sec=0, end_sec=0.5, rms_dbfs=-18))
    v = stream(frame(500, missing=True))
    result = run(a, v)
    (event,) = events(result)
    assert event["audio"]["change_at_ms"] == 500
    assert result["evidence"][event["audio_id"]]["change"]["rms_delta_db"] == 6
    windows[1]["end_sec"] = 0.45
    assert not events(run(a, v))


def test_no_quality_inflation_and_variable_grid():
    v = stream(frame(0), frame(333), frame(667), cap=70)
    result = fuse(audio=audio(end=1), video=v, duration_ms=1000, config=FusionConfig(window_ms=400))
    assert len(result["timeline"]) == 3
    assert result["quality_confidence"]["overall"] == 70
    assert not any(s["gaps"] for s in segments(result))


@pytest.mark.parametrize("kwargs", [dict(window_ms=0), dict(video_fps=1), dict(video_fps=6)])
def test_bad_config(kwargs):
    with pytest.raises(ValueError):
        FusionConfig(**kwargs)


def test_partial_stream():
    result = run(video_end_ms=200, v=[{"samples": [frame(0)]}, {"error": "video_incomplete"}])
    assert "video_incomplete" in result["module_quality"]["limitations"]
    assert result["quality_confidence"]["video"] == 20


def test_head_change_requires_continuity_and_wraps_angles():
    a = audio(0, 0.5, quality="low_audio_quality")
    first, second = frame(0), frame(500)
    for row, yaw in ((first, 179), (second, -179)):
        row["visual_quality"]["modules"]["facial_movement"] = 100
        row["facial_movement"] = dict(ratios={"left_eye_opening": 0.2}, interval_ms=500)
        row["head_pose"]["yaw_deg"] = yaw
    result = run(a, stream(first, second))
    (event,) = events(result)
    assert event["video"]["movement"]["head_delta_deg"]["yaw_deg"] == 2
    second["facial_movement"]["interval_ms"] = None
    assert not events(run(a, stream(first, second)))


def test_pause_does_not_cross_missing_windows():
    a = audio(end=3)
    track = a["tracks"][0]
    track["speech"]["long_pauses"] = [dict(start_sec=0.25, end_sec=2.75)]
    track["windows"] = [dict(track["windows"][0], end_sec=1), dict(track["windows"][0], start_sec=2)]
    result = run(a, stream(frame(0, missing=True)), 3000)
    assert not events(result)
    assert "pause_without_continuous_audio" in result["module_quality"]["limitations"]


def test_conflicting_track_prevents_spurious_comparison():
    a = audio(0, 0.5, rms=-12)
    a["tracks"].append(dict(a["tracks"][0], track_index=1))
    a["tracks"][0]["duration_sec"] = 1
    a["tracks"][0]["windows"] = [
        *a["tracks"][0]["windows"],
        dict(a["tracks"][0]["windows"][0], start_sec=0.5, end_sec=1, rms_dbfs=-18),
    ]
    result = run(a, stream(frame(500, missing=True)))
    assert "ambiguous_audio" in result["module_quality"]["limitations"]
    assert not events(result)


def test_optional_acoustics_and_module_absence():
    a = audio(end=1, rms=None)
    a["tracks"][0]["windows"][0]["acoustics"] = {"voiced_frame_fraction": 0, "f0_mean_hz": -1}
    result = run(a, stream(frame(0)))
    assert result["quality_confidence"]["audio"] == 100
    assert result["module_quality"]["video_modules"]["gaze_proxy"] is None
    assert result["evidence"][segments(result)[0]["audio_id"]]["acoustics"]["f0_mean_hz"] is None


def test_input_batches_do_not_change_alignment():
    a = audio(end=1)
    v = stream(frame(0), frame(500))
    batches = [{"samples": [s]} for s in v[0]["samples"]] + [v[1]]
    assert run(a, batches) == run(a, v)
