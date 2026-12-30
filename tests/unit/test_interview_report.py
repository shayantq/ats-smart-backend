"""آزمون قرارداد گزارش توصیفی و ارجاع به شواهد."""

from copy import deepcopy
import json
import pytest

from app.interview_analytics import FusionConfig, fuse
from app.interview_analytics.report import build_report, REGISTRY
from app.models import InterviewAnalytics


def sample(low=True, offset: float | None = 0):
    windows = [
        dict(
            start_sec=i,
            end_sec=i + 1,
            quality="low_audio_quality" if low else "ok",
            rms_dbfs=-20 if i == 0 else -14,
            snr_db=2 if low else 24,
        )
        for i in range(3)
    ]
    audio = dict(
        tracks=[
            dict(
                track_index=0,
                timeline_offset_sec=offset,
                duration_sec=3,
                windows=windows,
                speech=dict(long_pauses=[dict(start_sec=0.25, end_sec=2.25)]),
            )
        ]
    )
    video = [
        dict(
            samples=[
                dict(
                    timestamp_ms=t,
                    timeline_ms=t if offset is not None else None,
                    index=t,
                    face_status="no_face",
                    visual_quality=dict(status="insufficient_visual_data", confidence=0, modules={"head_pose": 0}),
                )
                for t in (0, 500, 2000)
            ]
        ),
        dict(summary={"frames_sampled": 3, "visual_quality": {"confidence": 0}}),
    ]
    return fuse(audio=audio, video=video, duration_ms=3000, config=FusionConfig(video_fps=2, window_ms=250))


def report(data, **kw):
    return build_report(data, recording_ref="rec1", **kw)


def tags(data, code, **kw):
    return [t for t in report(data, **kw)["tags"] if t["code"] == code]


def test_contiguous_and_gaps():
    data = sample()
    (a,) = tags(data, "LOW_AUDIO_QUALITY")
    assert [a["start_ms"], a["end_ms"], len(a["evidence"])] == [0, 3000, 3]
    assert a["evidence"][0]["source"]["start_sec"] == 0 and a["recording_ref"] == "rec1"
    faces = tags(data, "FACE_VISIBILITY_INTERRUPTION")
    assert [(t["start_ms"], t["end_ms"]) for t in faces] == [(0, 1000), (2000, 2500)]
    assert len(tags(data, "INSUFFICIENT_VISUAL_DATA")) == 2
    assert report(data)["summary"]["events"]["FACE_VISIBILITY_INTERRUPTION"] == {"count": 2, "observed_ms": 1500}


def test_threshold_and_coverage():
    data = sample(False)
    (p,) = tags(data, "EXTENDED_SPEECH_PAUSE")
    assert (p["start_ms"], p["end_ms"]) == (250, 2250)
    assert not tags(data, p["code"], minimum_ms={p["code"]: 2001})
    (level,) = tags(data, "AUDIO_LEVEL_VARIATION", level_db=6)
    assert level["delta_db"] == 6 and level["change_at_ms"] == 1000
    assert not tags(data, level["code"], level_db=6.01)
    data["timeline"][4]["segments"][0]["audio_id"] = None
    assert not tags(data, p["code"])
    assert not tags(data, level["code"])


def test_no_shared_clock():
    code = "CONCURRENT_LOW_AUDIO_AND_VISUAL_QUALITY"
    data = sample()
    assert not tags(data, code)
    data["module_quality"]["synchronization"] = {"status": "synchronized"}
    assert not tags(data, code)
    for r in data["evidence"]:
        r["source"].update(track_id=r["kind"], uncertainty_ms=2)
    assert len(tags(data, code)) == 2
    data["module_quality"]["synchronization"]["status"] = "unavailable"
    assert not tags(data, code)
    assert report(sample(offset=None))["tags"] == []


def test_invalid_measurements_and_duplicates():
    data = sample()
    for r in data["evidence"]:
        r["source"] = {}
    assert not report(data)["tags"]
    data = sample(False)
    before = report(data)
    seg = data["timeline"][2]["segments"][0]
    seg["pause_ids"] *= 2
    data["timeline"][2]["segments"].append(deepcopy(seg))
    assert report(data)["tags"] == before["tags"]
    assert report(data)["summary"] == before["summary"]


@pytest.mark.parametrize("language,word", [("fa", "مدت ضبط"), ("en", "Recording duration")])
def test_localized_payload(language, word):
    data = sample(False)
    before = deepcopy(data)
    result = report(data, language=language)
    assert result == report(data, language=language) and data == before
    saved = InterviewAnalytics(**json.loads(json.dumps(result, allow_nan=False)))
    assert saved.summary is not None and saved.tags is not None
    assert word in saved.summary["text"] and saved.summary["usable_ms"]["audio"] == 3000
    assert saved.summary["unsupported"] == {"stress": None, "psychological_state": None}
    assert saved.quality_confidence == data["quality_confidence"]
    assert {t["code"] for t in saved.tags} <= REGISTRY.keys()
    assert not {"stress_score", "suitability", "personality", "hiring_score"} & saved.summary.keys()


@pytest.mark.parametrize("options", [dict(language="fr"), dict(level_db=0), dict(minimum_ms={"invalid": 1})])
def test_bad_options(options):
    with pytest.raises(ValueError):
        report(sample(), **options)


def test_empty():
    r = report(fuse(duration_ms=1000))
    assert r["tags"] == [] and r["summary"]["confidence"]["overall"] is None
