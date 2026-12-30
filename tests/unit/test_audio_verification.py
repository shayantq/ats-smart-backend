"""آزمون‌های رگرسیون کالیبراسیون کیفیت، انتساب گوینده و قرارداد مصرف."""

import json
import random
from uuid import UUID

import numpy as np
import pytest
from pydantic import ValidationError

from app.audio_analytics.contracts import VERSION
from app.audio_analytics.evaluation import Reference, assess, character_distance, cost_row, drift_metrics, token_hash
from app.audio_analytics.features import FRAME, RATE, quality
from app.audio_analytics.results import Result
from dev.audio_api_isolation import compare
from dev.audio_benchmark_support import emulated_store
from dev.audio_fixture_verification import FixtureBundle, attribution_metrics, consume_observation, fixture_file


def controlled_signal(snr_db):
    rng = np.random.default_rng(42)
    samples = rng.normal(0, np.sqrt(0.02 / 10 ** (snr_db / 10)), 5 * RATE).astype(np.float32)
    samples[RATE:] += (0.2 * np.sin(2 * np.pi * 200 * np.arange(4 * RATE) / RATE)).astype(np.float32)
    return samples, np.arange(len(samples) // FRAME) >= RATE // FRAME


def test_real_degraded_noise_stays_gated_at_operating_threshold():
    samples, mask = controlled_signal(5)
    result = quality(samples, mask, 10)
    assert result["quality"] == "low_audio_quality"
    assert result["quality_reasons"] == ["snr_below_threshold"]
    assert result["snr_db"] == pytest.approx(5, abs=1)
    assert result["noise_frames"] == 50
    assert result["speech_frames"] == 200


def test_threshold_miscalibration_is_distinguished_from_changed_audio():
    samples, mask = controlled_signal(20)
    operational, too_strict = quality(samples, mask, 10), quality(samples, mask, 30)
    assert operational["quality"] == "ok"
    assert too_strict["quality"] == "low_audio_quality"
    assert operational["snr_db"] == too_strict["snr_db"]
    assert too_strict["snr_db"] == pytest.approx(20, abs=1)
    assert too_strict["snr_threshold_db"] == 30


def test_missing_noise_reference_is_not_a_measured_low_snr():
    samples, mask = controlled_signal(30)
    mask[:] = True
    result = quality(samples, mask, 0)
    assert result["snr_db"] is None
    assert result["quality"] == "low_audio_quality"
    assert result["quality_reasons"] == ["insufficient_speech_or_noise_reference"]
    assert "snr_below_threshold" not in result["quality_reasons"]


@pytest.mark.parametrize("snr_db, expected_quality", [(20, "ok"), (5, "low_audio_quality")])
def test_digital_silence_uses_measured_nonsilent_reference_without_lowering_threshold(snr_db, expected_quality):
    samples, mask = controlled_signal(snr_db)
    # بیش از نیمی از فریم‌های غیرگفتاری در ضبطِ دارای حذف سکوت دقیقاً صفرند.
    samples[: 30 * FRAME] = 0
    result = quality(samples, mask, 10)
    assert result["snr_method"] == "nonzero_nonspeech_power_estimate"
    assert result["noise_frames"] == 50
    assert result["noise_reference_frames"] == 20
    assert result["snr_db"] == pytest.approx(snr_db, abs=1)
    assert result["quality"] == expected_quality
    assert result["snr_threshold_db"] == 10


def test_digital_silence_without_enough_measured_noise_remains_gated():
    samples, mask = controlled_signal(20)
    samples[: 41 * FRAME] = 0
    result = quality(samples, mask, 10)
    assert result["noise_reference_frames"] == 9
    assert result["snr_db"] is None
    assert result["quality"] == "low_audio_quality"
    assert result["quality_reasons"] == ["insufficient_nonsilent_noise_reference"]


def test_lowering_snr_threshold_cannot_bypass_clipping_or_low_gain():
    samples, mask = controlled_signal(20)
    quiet = quality(samples * 0.0001, mask, 0)
    assert "rms_below_floor" in quiet["quality_reasons"]
    samples[:1000] = 1
    clipped = quality(samples, mask, 0)
    assert "clipping_above_limit" in clipped["quality_reasons"]
    assert clipped["quality"] == "low_audio_quality"


@pytest.mark.parametrize("threshold", [-1, 41, float("nan"), float("inf")])
def test_invalid_quality_threshold_fails_closed(threshold):
    samples, mask = controlled_signal(20)
    with pytest.raises(ValueError):
        quality(samples, mask, threshold)


def test_exact_character_error_distance_handles_fa_and_latin():
    rng = random.Random(42)
    for _ in range(300):
        a = [rng.choice("abپژ") for _ in range(rng.randrange(16))]
        b = [rng.choice("abپژ") for _ in range(rng.randrange(16))]
        assert character_distance(a, b) == cost_row(a, b)[-1]
    assert character_distance(list("سلامworld"), list("سلامword")) == 1


def bilingual_reference():
    return Reference.model_validate(
        {
            "kind": "synthetic_tts",
            "reviewed": False,
            "duration_sec": 125,
            "words": [
                {"text": text, "language": language, "start_sec": start, "end_sec": start + 1}
                for text, language, start in [("سلام", "fa", 0), ("world", "en", 60), ("تست", "fa", 120)]
            ],
        }
    )


def test_timestamp_drift_separates_constant_offset_from_clock_slope():
    reference = bilingual_reference()
    matches = {
        i: (w.start_sec + 0.1 + 0.001 * w.start_sec, w.end_sec + 0.1 + 0.001 * w.start_sec)
        for i, w in enumerate(reference.words)
    }
    result = drift_metrics(reference, matches)
    assert result["ms_per_min"] == pytest.approx(60)
    assert result["offset_ms"] == pytest.approx(100)
    assert result["residual_rms_ms"] == pytest.approx(0, abs=1e-8)
    assert result["span_sec"] == 120
    assert drift_metrics(reference, {0: matches[0]})["ms_per_min"] is None


def test_bilingual_wer_cer_and_drift_do_not_promote_unreviewed_fixture():
    reference, secret = bilingual_reference(), b"synthetic-audit-key"
    predicted = []
    for word, text in zip(reference.words, ["سلام", "word", "تست"]):
        predicted.append(
            {
                "token": token_hash(text, secret),
                "characters": [token_hash("char:" + c, secret) for c in text],
                "start_sec": word.start_sec + 0.1,
                "end_sec": word.end_sec + 0.1,
            }
        )
    report, matches = assess(reference, predicted, secret, [])
    assert report["mixed_fa_en"]
    assert report["wer"] == pytest.approx(1 / 3)
    assert report["cer"] == pytest.approx(1 / 12)
    assert report["character_errors"] == 1
    assert report["timestamp_match_coverage"] == pytest.approx(2 / 3)
    assert report["timestamp_drift"]["offset_ms"] == pytest.approx(100)
    assert report["timestamp_drift"]["ms_per_min"] == pytest.approx(0, abs=1e-8)
    assert report["cer_status"] == "UNVERIFIED_unreviewed_reference"
    assert set(matches) == {0, 2}


def speaker_fixture():
    return FixtureBundle.model_validate(
        {
            "kind": "synthetic",
            "reviewed": False,
            "annotations_complete": True,
            "tracks": [
                {"id": "c", "role": "candidate", "audio_file": "candidate.wav", "duration_sec": 10, "offset_sec": 0},
                {
                    "id": "i",
                    "role": "interviewer",
                    "audio_file": "interviewer.wav",
                    "duration_sec": 10,
                    "offset_sec": 0,
                },
            ],
            "annotations": [
                {"track_id": "c", "start_sec": 0, "end_sec": 4, "speaker": "candidate"},
                {"track_id": "c", "start_sec": 4, "end_sec": 5, "speaker": "interviewer"},
                {"track_id": "c", "start_sec": 5, "end_sec": 10, "speaker": "silence"},
                {"track_id": "i", "start_sec": 0, "end_sec": 3, "speaker": "interviewer"},
                {"track_id": "i", "start_sec": 3, "end_sec": 10, "speaker": "silence"},
            ],
        }
    )


def speaker_audit():
    return [
        {"kind": "track", "track_index": 0, "role": "candidate", "duration_sec": 10},
        {"kind": "track", "track_index": 1, "role": "interviewer", "duration_sec": 10},
        {"kind": "speech", "track_index": 0, "role": "candidate", "start_sec": 0, "end_sec": 5},
        {"kind": "speech", "track_index": 1, "role": "interviewer", "start_sec": 0, "end_sec": 3},
    ]


def test_attribution_detects_crosstalk_despite_correct_track_offsets():
    metrics = attribution_metrics(speaker_fixture(), speaker_audit())
    assert metrics["accuracy_fraction"] == pytest.approx(7 / 8)
    assert metrics["speaker_confusion_sec"] == 1
    assert metrics["candidate_precision"] == pytest.approx(4 / 5)
    assert metrics["candidate_recall"] == 1
    assert metrics["exceeds_0_95_on_labeled_speech"] is False
    assert metrics["status"] == "synthetic_fixture_measurement"


def test_attribution_penalizes_missed_speech_and_explicit_silence_false_alarms():
    audit = speaker_audit()[:-1]
    audit.append({"kind": "speech", "track_index": 0, "role": "candidate", "start_sec": 6, "end_sec": 7})
    result = attribution_metrics(speaker_fixture(), audit)
    assert result["missed_speech_sec"] == 3
    assert result["false_alarm_sec"] == 1
    assert result["accuracy_fraction"] == 0.5


def test_no_speaker_reference_never_creates_provenance_accuracy():
    assert attribution_metrics(None, speaker_audit())["accuracy_fraction"] is None
    raw = speaker_fixture().model_dump()
    raw.update(annotations_complete=False, annotations=[], reviewed=True)
    result = attribution_metrics(FixtureBundle.model_validate(raw), speaker_audit())
    assert result["status"].startswith("UNVERIFIED")
    assert result["accuracy_fraction"] is None


def test_unreviewed_human_labels_do_not_become_reviewed():
    raw = speaker_fixture().model_dump()
    raw["kind"] = "consented_human"
    result = attribution_metrics(FixtureBundle.model_validate(raw), speaker_audit())
    assert result["status"] == "UNVERIFIED_unreviewed_reference"


@pytest.mark.parametrize(
    "extra",
    [
        {"kind": "speech", "track_index": 2},
        {"kind": "unknown", "track_index": 0},
        {"kind": "track", "track_index": 0, "role": "candidate", "duration_sec": 10},
    ],
)
def test_invalid_or_duplicate_speaker_audit_never_yields_accuracy(extra):
    with pytest.raises(ValueError):
        attribution_metrics(speaker_fixture(), [*speaker_audit(), extra])


def test_modular_fixture_rejects_annotations_with_gaps_when_marked_complete():
    raw = speaker_fixture().model_dump()
    raw["annotations"].pop()
    with pytest.raises(ValidationError):
        FixtureBundle.model_validate(raw)


def test_fixture_file_cannot_escape_bundle(tmp_path):
    root = tmp_path / "fixture"
    root.mkdir()
    (tmp_path / "outside.wav").write_bytes(b"synthetic")
    with pytest.raises(ValueError):
        fixture_file(root, "../outside.wav")


def result_payload():
    return {
        "version": VERSION,
        "tenant_id": str(UUID(int=1)),
        "interview_id": str(UUID(int=2)),
        "tracks": [
            {
                "track_index": 0,
                "duration_sec": 5,
                "language": "und",
                "timeline_offset_sec": None,
                "speech": {
                    "word_count": 0,
                    "recording_wpm": None,
                    "duration_sec": 5,
                    "long_pauses": [],
                    "pause_mean_sec": None,
                    "pause_variance_sec2": None,
                    "analyzed_duration_sec": 0,
                    "coverage_fraction": 0,
                    "wpm_good_quality_windows": None,
                },
                "speech_diagnostic": "partial_quality_coverage",
                "invalid_word_timestamp_count": 0,
                "word_timestamps": [],
                "windows": [
                    {
                        "start_sec": 0,
                        "end_sec": 5,
                        "quality": "low_audio_quality",
                        "snr_db": 3,
                        "diagnostic": None,
                        "acoustics": None,
                    }
                ],
            }
        ],
        "turn_taking": {
            "status": "missing_interviewer_track",
            "intervals": [],
            "mean_ms": None,
            "variance_ms2": None,
            "diagnostics": ["missing_interviewer_track"],
        },
        "turn_taking_latency": None,
        "turn_timing_source": "unavailable",
        "diagnostics": [],
        "timings": {},
        "denoise_for_asr_only": False,
        "transcription_mode": "batched",
        "attribution_method": "authenticated_separate_tracks",
        "attribution_accuracy": None,
        "attribution_diagnostic": "not_measured_against_labeled_audio",
    }


def test_consumer_requires_explicit_null_and_checks_identity():
    payload = result_payload()
    result = consume_observation(json.dumps(payload).encode(), UUID(int=1), UUID(int=2))
    assert result.turn_taking_latency is None
    assert result.turn_taking.mean_ms is None
    with pytest.raises(ValueError, match="identity"):
        consume_observation(json.dumps(payload).encode(), UUID(int=99), UUID(int=2))
    payload.pop("turn_taking_latency")
    with pytest.raises(ValidationError):
        Result.model_validate(payload)


@pytest.mark.parametrize("latency", [0, {"mean_ms": 0, "variance_ms2": 0, "n_turns": 1}])
def test_missing_track_never_accepts_fabricated_zero_latency(latency):
    payload = result_payload()
    payload["turn_taking_latency"] = latency
    with pytest.raises(ValidationError):
        Result.model_validate(payload)


def test_available_latency_summary_matches_detailed_intervals():
    payload = result_payload()
    payload.update(
        turn_timing_source="reviewed",
        turn_taking={
            "status": "available",
            "intervals": [{"start_sec": 1, "gap_ms": 500, "overlap": False}],
            "mean_ms": 500,
            "variance_ms2": 0,
            "diagnostics": [],
        },
        turn_taking_latency={"mean_ms": 500, "variance_ms2": 0, "n_turns": 1},
    )
    latency = Result.model_validate(payload).turn_taking_latency
    assert latency is not None and latency.mean_ms == 500
    payload["turn_taking_latency"]["n_turns"] = 2
    with pytest.raises(ValidationError):
        Result.model_validate(payload)


def test_aggregate_latency_and_overlap_must_match_measured_intervals():
    from app.audio_analytics.results import Gap, TurnTaking

    with pytest.raises(ValidationError):
        Gap(start_sec=1, gap_ms=-10, overlap=False)
    with pytest.raises(ValidationError):
        TurnTaking(
            status="available",
            intervals=[Gap(start_sec=1, gap_ms=500, overlap=False)],
            mean_ms=0,
            variance_ms2=0,
            diagnostics=[],
        )


def test_full_consumer_json_schema_requires_null_for_missing_track():
    jsonschema = pytest.importorskip("jsonschema", reason="Install optional audio schema tools")
    payload, schema = result_payload(), Result.model_json_schema()
    jsonschema.validate(payload, schema)
    for value in (0, {"mean_ms": 0, "variance_ms2": 0, "n_turns": 1}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({**payload, "turn_taking_latency": value}, schema)
    payload.pop("turn_taking_latency")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(payload, schema)


def test_candidate_only_contract_survives_s3_and_consumer(tmp_path):
    pytest.importorskip("moto", reason="Install optional audio benchmark tools")
    pytest.importorskip("flask_cors", reason="Install optional audio benchmark tools")
    with emulated_store(tmp_path) as store:
        content = json.dumps(result_payload()).encode()
        store.write_result("test/observation.json", content)
        destination = tmp_path / "observation.json"
        store.download("test/observation.json", destination, 100000)
        result = consume_observation(destination.read_bytes(), UUID(int=1), UUID(int=2))
        assert result.turn_taking_latency is None
        assert result.turn_taking.status == "missing_interviewer_track"
        assert result.turn_taking.intervals == []


def test_p99_cannot_be_claimed_from_a_p95_only_budget():
    from tests.unit.test_audio_acceptance import probe_reports

    base, during, job = probe_reports()
    result = compare(base, during, job, 100, 2, 1.2)
    assert result["p95_isolation_passed"]
    assert result["p99_isolation_passed"] is None
    assert not result["api_isolation_passed"]


def test_p99_tail_regression_is_detected_even_when_p95_is_unchanged():
    from tests.unit.test_audio_acceptance import probe_reports

    base, during, job = probe_reports()
    for sample in during["endpoints"][0][-2:]:
        sample["latency_ms"] = 40
        sample["finished_at_unix"] = sample["started_at_unix"] + 0.04
    result = compare(base, during, job, 100, 2, 1.2, max_p99_increase_ms=5, max_p99_ratio=1.5)
    assert result["p95_isolation_passed"]
    assert result["p99_isolation_passed"] is False
    assert not result["api_isolation_passed"]
