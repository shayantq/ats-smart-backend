"""Synthetic acceptance-harness tests; no real recordings or external services."""

from hashlib import sha256
import json
import random
from types import SimpleNamespace
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock
from uuid import UUID

import numpy as np
import pytest
from pydantic import ValidationError

from app.audio_analytics.evaluation import (
    Reference,
    align,
    assess,
    cost_row,
    repeat_stability,
    token_hash,
    tokens,
)
from app.audio_analytics.results import TurnTaking
from app.audio_analytics.contracts import turn_intervals
from app.audio_analytics.engine import analyze
from dev.audio_api_isolation import collect, compare
from dev.audio_benchmark_support import add_noise, emulated_store, loopback_url, resource_checks


def reference(reviewed=True):
    return Reference.model_validate(
        {
            "version": 1,
            "reviewed": reviewed,
            "kind": "synthetic_tts",
            "duration_sec": 5,
            "words": [
                {"text": "سلام", "start_sec": 0.1, "end_sec": 0.4, "language": "fa"},
                {"text": "hello", "start_sec": 1.1, "end_sec": 1.4, "language": "en"},
                {"text": "جهان", "start_sec": 2.1, "end_sec": 2.4, "language": "fa"},
                {"text": "world", "start_sec": 3.1, "end_sec": 3.4, "language": "en"},
            ],
            "quality_intervals": [{"start_sec": 0, "end_sec": 5, "quality": "low_audio_quality"}],
        }
    )


def test_fa_en_normalization_is_declared_and_preserves_distinct_words():
    assert tokens("  HELLO، دنيا می‌روم ۱۲٣! ") == ["hello", "دنیا", "میروم", "123"]
    assert tokens("کارگر") != tokens("کارفرما")


def test_exact_wer_alignment_and_timestamp_errors_never_print_text(capsys):
    ref, secret = reference(), b"x" * 32
    predicted = [("سلام", 0.12, 0.42), ("wrong", 1.1, 1.4), ("world", 3.1, 3.4), ("extra", 4, 4.2)]
    hypotheses = [{"token": token_hash(word, secret), "start_sec": a, "end_sec": b} for word, a, b in predicted]
    report, matches = assess(
        ref, hypotheses, secret, [{"start_sec": 0, "end_sec": 5, "quality": "low_audio_quality", "acoustics": None}]
    )
    assert report["wer"] == 0.75
    assert report["substitutions"] + report["deletions"] + report["insertions"] == 3
    assert report["mixed_fa_en"]
    assert report["timestamp_match_coverage"] == 0.5
    assert report["timestamp_start_error_ms"]["max"] == pytest.approx(20)
    assert report["quality"]["true_low_quality"] == 1
    assert matches.keys() == {0, 3}
    encoded = json.dumps(report)
    assert all(word not in encoded for word, *_ in predicted)
    assert not capsys.readouterr().out


def test_unreviewed_reference_stays_unverified():
    ref = reference(reviewed=False)
    report, _ = assess(ref, [], b"x" * 32, [])
    assert report["status"] == "UNVERIFIED_unreviewed_reference"
    assert report["quality_label_status"] == "UNVERIFIED"
    assert report["wer"] == 1
    assert report["timestamp_start_error_ms"]["n"] == 0


def test_linear_space_alignment_matches_exact_edit_distance():
    rng = random.Random(42)
    for _ in range(100):
        a = [rng.choice("abcd") for _ in range(rng.randrange(12))]
        b = [rng.choice("abcd") for _ in range(rng.randrange(12))]
        pairs = align(a, b)
        edits = sum(i is None or j is None or a[i] != b[j] for i, j in pairs)
        assert edits == cost_row(a, b)[-1]
        assert [i for i, _ in pairs if i is not None] == list(range(len(a)))
        assert [j for _, j in pairs if j is not None] == list(range(len(b)))


def test_repeat_stability_includes_coverage_and_needs_multiple_runs():
    assert repeat_stability([{0: (1, 2)}], 4)["status"].startswith("UNVERIFIED")
    result = repeat_stability([{0: (1, 2), 1: (3, 4)}, {0: (1.01, 2.02)}], 4)
    assert result["coverage"] == 0.25
    assert result["start_delta_ms"]["max"] == pytest.approx(10)
    assert result["end_delta_ms"]["max"] == pytest.approx(20)


@pytest.mark.parametrize(
    "change",
    [
        {"duration_sec": 1},
        {"words": []},
        {"quality_intervals": [{"start_sec": 4, "end_sec": 6, "quality": "ok"}]},
    ],
)
def test_reference_does_not_accept_missing_or_inconsistent_ground_truth(change):
    data = reference().model_dump()
    data.update(change)
    with pytest.raises(ValidationError):
        Reference.model_validate(data)


def test_noise_mixing_controls_added_snr_without_clipping():
    rng = np.random.default_rng(42)
    clean = rng.normal(0, 0.2, 16000).astype(np.float32)
    noise = rng.normal(0, 1, 1000).astype(np.float32)
    mixed, metadata = add_noise(clean, noise, 5)
    assert metadata["added_noise_snr_db"] == pytest.approx(5, abs=1e-4)
    assert metadata["original_noise_unknown"]
    assert np.max(np.abs(mixed)) <= 0.981
    assert mixed.dtype == np.float32


@pytest.mark.parametrize(
    "url",
    [
        "https://example.test/health",
        "http://127.0.0.1/health?token=synthetic",
        "http://synthetic:secret@localhost/",
        "file:///etc/hosts",
        "http://127.0.0.1/#token",
    ],
)
def test_local_probe_rejects_external_or_secret_bearing_urls(url):
    assert not loopback_url(url)


@pytest.fixture
def synthetic_audio_clock(monkeypatch):
    def clock(source, decoded_samples):
        assert decoded_samples == 5 * 16000
        return dict(
            first_pts=0,
            time_base_num=1,
            time_base_den=16000,
            file_start_us=0,
            sample_rate=16000,
            sample_count=decoded_samples,
            continuous=True,
        )

    monkeypatch.setattr("app.audio_analytics.engine.audio_clock", clock)


@pytest.mark.usefixtures("synthetic_audio_clock")
@pytest.mark.parametrize("two_tracks", [False, True])
def test_actual_engine_fallback_and_synchronized_routing(monkeypatch, tmp_path, two_tracks):
    """Run engine orchestration with deterministic VAD/ASR, not a loaded model."""
    model = Mock()
    model.transcribe.return_value = (
        iter([SimpleNamespace(words=[SimpleNamespace(start=1, end=2, word="synthetic")])]),
        SimpleNamespace(language="en"),
    )
    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(WhisperModel=lambda *args, **kwargs: model, BatchedInferencePipeline=lambda m: m),
    )
    monkeypatch.setitem(
        sys.modules,
        "faster_whisper.vad",
        SimpleNamespace(
            VadOptions=lambda **kwargs: kwargs,
            get_speech_timestamps=lambda *args, **kwargs: [{"start": 16000, "end": 48000}],
        ),
    )
    monkeypatch.setattr(
        "app.audio_analytics.engine.decode", lambda *args, **kwargs: np.ones(5 * 16000, dtype=np.float32)
    )
    tracks = [{"kind": "audio", "key": "candidate.wav", "bytes": 20}]
    if two_tracks:
        tracks[0].update(role="candidate", offset_sec=5)
        tracks.append({"kind": "audio", "key": "interviewer.wav", "bytes": 20, "role": "interviewer", "offset_sec": 0})
    spec = {
        "manifest": {
            "version": 2 if two_tracks else 1,
            "tenant_id": str(UUID(int=1)),
            "interview_id": str(UUID(int=2)),
            "consent_version": "interview-recording-ai-v1",
            "consent_accepted_at": "2026-01-01T00:00:00+00:00",
            "tracks": tracks,
        },
        "model_path": str(tmp_path),
        "files": {t["key"]: str(tmp_path / t["key"]) for t in tracks},
    }
    spec["evaluation_hmac_key"] = (b"x" * 32).hex()
    audit = []
    result = analyze(spec, audit_records=audit)
    assert len(result["tracks"]) == 1
    assert result["tracks"][0]["track_index"] == 0
    assert model.transcribe.call_count == 1
    assert all(w["acoustics"] is None for w in result["tracks"][0]["windows"])
    assert len(audit) == 1
    assert audit[0]["token"] == token_hash("synthetic", b"x" * 32)
    assert "synthetic" not in json.dumps(result)
    assert "synthetic" not in json.dumps(audit)
    if two_tracks:
        assert result["turn_taking"]["status"] == "available"
        assert result["turn_taking"]["mean_ms"] == pytest.approx(3000)
    else:
        assert result["turn_taking"] == {
            "status": "missing_interviewer_track",
            "intervals": [],
            "mean_ms": None,
            "variance_ms2": None,
            "diagnostics": ["missing_interviewer_track", "missing_synchronized_turns"],
        }
        assert result["turn_timing_source"] == "unavailable"


@pytest.mark.usefixtures("synthetic_audio_clock")
@pytest.mark.parametrize("recovery_succeeds", [True, False])
def test_invalid_batched_timestamps_retry_context_without_mixing_audits(monkeypatch, tmp_path, recovery_succeeds):
    batched, context = Mock(), Mock()
    batched_words = [
        SimpleNamespace(start=1, end=1, word="collapsed"),
        SimpleNamespace(start=2, end=2, word="invalid"),
        SimpleNamespace(start=2, end=3, word="original"),
    ]
    retry_words = [SimpleNamespace(start=1, end=2 if recovery_succeeds else 1, word="recovered")]
    batched.transcribe.return_value = (iter([SimpleNamespace(words=batched_words)]), SimpleNamespace(language="fa"))
    context.transcribe.return_value = (iter([SimpleNamespace(words=retry_words)]), SimpleNamespace(language="en"))
    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(WhisperModel=lambda *args, **kwargs: context, BatchedInferencePipeline=lambda m: batched),
    )
    monkeypatch.setitem(
        sys.modules,
        "faster_whisper.vad",
        SimpleNamespace(
            VadOptions=lambda **kwargs: kwargs,
            get_speech_timestamps=lambda *args, **kwargs: [{"start": 16000, "end": 48000}],
        ),
    )
    monkeypatch.setattr(
        "app.audio_analytics.engine.decode", lambda *args, **kwargs: np.ones(5 * 16000, dtype=np.float32)
    )
    spec = {
        "manifest": {
            "version": 1,
            "tenant_id": str(UUID(int=1)),
            "interview_id": str(UUID(int=2)),
            "consent_version": "interview-recording-ai-v1",
            "consent_accepted_at": "2026-01-01T00:00:00+00:00",
            "tracks": [{"kind": "audio", "key": "candidate.wav", "bytes": 20}],
        },
        "model_path": str(tmp_path),
        "files": {"candidate.wav": str(tmp_path / "candidate.wav")},
        "evaluation_hmac_key": (b"x" * 32).hex(),
    }
    audit = []
    result = analyze(spec, audit_records=audit)
    assert batched.transcribe.call_count == context.transcribe.call_count == 1
    track = result["tracks"][0]
    assert track["initial_invalid_word_timestamp_count"] == 2
    if recovery_succeeds:
        assert result["transcription_mode"] == track["transcription_mode"] == "context_chunks"
        assert track["invalid_word_timestamp_count"] == 0
        assert "batched_timestamp_fallback_selected" in result["diagnostics"]
        assert [x["token"] for x in audit] == [token_hash("recovered", b"x" * 32)]
    else:
        assert result["transcription_mode"] == track["transcription_mode"] == "batched"
        assert track["invalid_word_timestamp_count"] == 2
        assert "batched_timestamp_fallback_unavailable" in result["diagnostics"]
        assert [x["token"] for x in audit] == [token_hash(w.word, b"x" * 32) for w in batched_words]


def test_unavailable_latency_cannot_carry_numeric_aggregates():
    with pytest.raises(ValidationError):
        TurnTaking(
            status="missing_interviewer_track",
            intervals=[],
            mean_ms=123,
            variance_ms2=0,
            diagnostics=["missing_interviewer_track"],
        )
    missing = turn_intervals([], "synchronized_vad", interviewer_track_present=True)
    assert missing["status"] == "no_interviewer_speech"
    assert missing["mean_ms"] is None
    unaligned = turn_intervals([], "unavailable", interviewer_track_present=True)
    assert unaligned["status"] == "missing_synchronized_turns"
    assert "no_interviewer_speech" not in unaligned["diagnostics"]


def probe_samples(start, latency=10, count=100):
    return [
        {
            "started_at_unix": start + i / 100,
            "finished_at_unix": start + i / 100 + 0.01,
            "latency_ms": latency,
            "http_status": 200,
        }
        for i in range(count)
    ]


def probe_reports():
    base = {
        "status": "completed",
        "authenticated": True,
        "core_endpoints_included": True,
        "endpoint_fingerprints": ["synthetic"],
        "endpoints": [probe_samples(1)],
    }
    during = {**base, "endpoints": [probe_samples(11, 11)]}
    job = {
        "status": "completed",
        "runs": [
            {
                "started_at_unix": 10,
                "finished_at_unix": 20,
                "duration_sec": 1800,
                "duration_is_30min": True,
                "under_180_sec": True,
            }
        ],
    }
    return base, during, job


def test_p95_comparison_requires_overlap_successes_and_explicit_budget():
    baseline, during, job = probe_reports()
    assert compare(baseline, during, job, 100, 2, 1.2, max_p99_increase_ms=2, max_p99_ratio=1.2)["api_isolation_passed"]
    assert not compare(baseline, during, job, 100, 0.5, 1.2)["api_isolation_passed"]
    during["endpoints"][0][0]["http_status"] = 503
    assert not compare(baseline, during, job, 100, 2, 1.2)["api_isolation_passed"]
    during["endpoints"] = [probe_samples(21)]
    assert not compare(baseline, during, job, 100, 2, 1.2)["api_isolation_passed"]


def test_health_only_and_incomplete_jobs_do_not_prove_core_api_isolation():
    baseline, during, job = probe_reports()
    baseline["core_endpoints_included"] = False
    assert not compare(baseline, during, job, 100, 2)["api_isolation_passed"]
    baseline["core_endpoints_included"] = True
    job["status"] = "running"
    assert not compare(baseline, during, job, 100, 2)["api_isolation_passed"]


def test_api_sampler_reads_no_response_body_or_credentials_into_report(monkeypatch, tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"synthetic_private_response")

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr("dev.audio_api_isolation.write_report", lambda *args: None)
    monkeypatch.setenv("SYNTHETIC_PROBE_TOKEN", "synthetic-secret")
    try:
        report = collect(
            [f"http://127.0.0.1:{server.server_port}/api/v1/jobs/"],
            tmp_path / "report.json",
            samples=2,
            interval=0,
            auth_env="SYNTHETIC_PROBE_TOKEN",
        )
        serialized = json.dumps(report)
        assert "synthetic-secret" not in serialized
        assert "synthetic_private_response" not in serialized
        assert len(report["endpoints"][0]) == 2
        assert all(s["http_status"] == 200 for s in report["endpoints"][0])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_tls_s3_adapter_roundtrip_is_real_http_and_metadata_only(tmp_path):
    pytest.importorskip("moto", reason="Install requirements-audio-benchmark.txt for local S3 tests")
    pytest.importorskip("flask_cors", reason="Install requirements-audio-benchmark.txt for local S3 tests")
    with emulated_store(tmp_path) as store:
        payload = b'{"synthetic":true}'
        store.write_result("test/result.json", payload)
        destination = tmp_path / "download.json"
        actual = store.download("test/result.json", destination, 100, len(payload))
        assert actual == sha256(payload).hexdigest()
        assert destination.read_bytes() == payload
        assert store.client.meta.endpoint_url.startswith("https://127.0.0.1:")
        head = store.client.head_object(Bucket=store.bucket, Key="test/result.json")
        assert head["ServerSideEncryption"] == "AES256"


def test_low_quality_gate_violations_are_reported_without_hiding_wer():
    ref = reference()
    report, _ = assess(
        ref, [], b"x" * 32, [{"start_sec": 0, "end_sec": 5, "quality": "low_audio_quality", "acoustics": {"rms": 0}}]
    )
    assert report["quality"]["gating_violations"] == 1
    assert report["wer"] == 1


def test_exported_json_schema_enforces_missing_latency_and_quality_gate():
    jsonschema = pytest.importorskip("jsonschema", reason="Install requirements-audio-dev.txt for schema checks")
    from app.audio_analytics.results import Result

    schema = Result.model_json_schema()
    timing_schema = {"$ref": "#/$defs/TurnTaking", "$defs": schema["$defs"]}
    valid = {
        "status": "missing_interviewer_track",
        "intervals": [],
        "mean_ms": None,
        "variance_ms2": None,
        "diagnostics": ["missing_interviewer_track"],
    }
    jsonschema.validate(valid, timing_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**valid, "mean_ms": 200}, timing_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**valid, "status": "available"}, timing_schema)
    window_schema = {"$ref": "#/$defs/Window", "$defs": schema["$defs"]}
    window = {
        "start_sec": 0,
        "end_sec": 5,
        "quality": "low_audio_quality",
        "snr_db": 0,
        "diagnostic": None,
        "acoustics": None,
    }
    jsonschema.validate(window, window_schema)
    acoustic = {
        "f0_mean_hz": None,
        "f0_std_hz": None,
        "voiced_frame_fraction": 0,
        "jitter_local_ratio": None,
        "shimmer_local_ratio": None,
        "mfcc_mean": [0] * 13,
        "mfcc_variance": [0] * 13,
        "limitations": [],
    }
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**window, "acoustics": acoustic}, window_schema)


def test_timestamp_stability_does_not_count_shared_or_invalid_word_intervals():
    ref, secret = reference(), b"x" * 32
    predicted = [
        {"token": token_hash(tokens(w.text)[0], secret), "start_sec": 1, "end_sec": 1, "shared_interval": i == 0}
        for i, w in enumerate(ref.words)
    ]
    report, matches = assess(ref, predicted, secret, [])
    assert report["wer"] == 0
    assert matches == {}
    assert report["timestamp_match_coverage"] == 0
    assert report["shared_interval_tokens"] == 1


def test_api_comparison_rejects_truncated_endpoint_reports():
    baseline, during, job = probe_reports()
    during["endpoints"] = []
    with pytest.raises(ValueError, match="endpoint_count"):
        compare(baseline, during, job, 100, 2)


def test_missing_cgroups_do_not_verify_container_limits():
    assert resource_checks({}, {})["status"] == "UNVERIFIED"
    initial = {"memory.events": {"oom_kill": 0}}
    current = {
        "memory.max": 1536 * 1024**2,
        "memory.peak": 900 * 1024**2,
        "cpu.max": {"quota_usec": 100000, "period_usec": 100000},
        "memory.events": {"oom_kill": 0},
    }
    assert resource_checks(initial, current)["status"] == "PASS"
    current["memory.events"]["oom_kill"] = 1
    assert resource_checks(initial, current)["status"] == "FAIL"


def test_benchmark_cli_returns_failure_when_180_second_target_is_missed(monkeypatch):
    from dev import audio_analytics_benchmark as benchmark_module

    async def completed_but_slow(*args, **kwargs):
        return {
            "status": "completed",
            "runs": [{"duration_is_30min": True, "storage_inclusive": True, "under_180_sec": False}],
        }

    monkeypatch.setattr(benchmark_module, "benchmark", completed_but_slow)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark",
            "--source",
            "synthetic.wav",
            "--model",
            "synthetic-model",
            "--output",
            "synthetic-report.json",
            "--enforce-180",
        ],
    )
    with pytest.raises(SystemExit) as exit_result:
        benchmark_module.main()
    assert exit_result.value.code == 2


def test_cpu_profile_remains_bounded_even_with_obsolete_benchmark_flag(monkeypatch):
    from app.audio_analytics.engine import cpu_threads
    from tests.audio_settings import IsolatedAudioSettings as AudioSettings

    monkeypatch.setattr("app.audio_analytics.engine.os.cpu_count", lambda: 12)
    with pytest.raises(ValueError):
        cpu_threads({"threads": 12, "unrestricted_local_benchmark": True})
    assert cpu_threads({"threads": 1}) == 1
    with pytest.raises(ValueError):
        cpu_threads({"threads": 12})
    with pytest.raises(ValidationError):
        AudioSettings(AUDIO_THREADS=12)
