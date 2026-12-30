"""Synthetic, text-free tests for descriptive measurements and provenance."""

from datetime import datetime, timezone
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import numpy as np
import pytest
from pydantic import ValidationError

from app.audio_analytics.authorization import RecordingCommitPending, authorized, validate_manifest
from app.audio_analytics.contracts import Manifest, Turn, quality_aware_speech, turn_intervals, word_metrics
from app.audio_analytics.features import FRAME, RATE, PraatLibrosaFeatures, quality
from tests.audio_settings import IsolatedAudioSettings as AudioSettings
from app.audio_analytics.storage import ObjectStore, Rejected, object_key
from app.audio_analytics import worker

TENANT = str(UUID(int=1))
INTERVIEW = str(UUID(int=2))
USER = UUID(int=3)
PREFIX = f"interviews/{UUID(TENANT).hex}/{UUID(INTERVIEW).hex}/room/"
KEY = PREFIX + "candidate.audio"
WHEN = datetime(2026, 1, 1, tzinfo=timezone.utc)


def manifest_data():
    return {
        "version": 1,
        "tenant_id": TENANT,
        "interview_id": INTERVIEW,
        "consent_version": "interview-recording-ai-v1",
        "consent_accepted_at": WHEN.isoformat(),
        "tracks": [{"kind": "audio", "key": KEY, "bytes": 20}],
    }


def record():
    return {
        "room_id": "room",
        "recording_url": f"s3://private/{PREFIX}manifest.json",
        "is_active": True,
        "role": "Candidate",
        "consent_accepted_at": WHEN,
        "consent_withdrawn_at": None,
        "consent_version": "interview-recording-ai-v1",
        "consent_user_id": USER,
        "user_id": USER,
        "room_ended_at": WHEN,
        "media_status": "recorded",
        "media_state": {"tracks": {"synthetic": {"kind": "audio", "status": "verified", "key": KEY, "bytes": 20}}},
    }


def event():
    return {
        "event_type": "INTERVIEW_RECORDING_READY",
        "tenant_id": TENANT,
        "interview_id": INTERVIEW,
        "recording_url": record()["recording_url"],
    }


def test_legacy_manifest_reports_missing_timeline():
    document = Manifest.model_validate(manifest_data())
    assert document.tracks[0].offset_sec is None
    result = turn_intervals(document.turns, document.timing_source)
    assert result["mean_ms"] is None
    assert "missing_interviewer_track" in result["diagnostics"]
    assert validate_manifest(event(), record(), document, "private") == PREFIX


@pytest.mark.parametrize(
    "change",
    [
        {"role": "interviewer"},
        {"offset_sec": 12},
        {"channel": 1},
        {"bytes": 21},
        {"key": "another-tenant/audio"},
        {"kind": "video"},
    ],
)
def test_manifest_cannot_override_authenticated_track(change):
    data = manifest_data()
    data["tracks"][0].update(change)
    with pytest.raises((Rejected, ValidationError)):
        validate_manifest(event(), record(), Manifest.model_validate(data), "private")


def test_verified_synchronized_metadata_is_required():
    data = manifest_data()
    data.update(
        version=2,
        timing_source="reviewed",
        turns=[
            {"role": "interviewer", "start_sec": 0, "end_sec": 1},
            {"role": "candidate", "start_sec": 1.5, "end_sec": 2},
        ],
    )
    data["tracks"][0]["offset_sec"] = 0
    parsed = Manifest.model_validate(data)
    with pytest.raises(Rejected, match="unverified"):
        validate_manifest(event(), record(), parsed, "private")
    row = record()
    row["media_state"]["tracks"]["synthetic"]["offset_sec"] = 0
    row["media_state"]["turns"] = [t.model_dump() for t in parsed.turns]
    row["media_state"]["timing_source"] = "reviewed"
    assert validate_manifest(event(), row, parsed, "private") == PREFIX


def test_turn_gaps_include_overlap_and_population_variance():
    turns = [
        Turn(role="candidate", start_sec=6.5, end_sec=8),
        Turn(role="interviewer", start_sec=4, end_sec=7),
        Turn(role="candidate", start_sec=2.5, end_sec=3),
        Turn(role="interviewer", start_sec=0, end_sec=2),
    ]
    result = turn_intervals(turns, "reviewed")
    assert [i["gap_ms"] for i in result["intervals"]] == [500, -500]
    assert result["mean_ms"] == 0
    assert result["variance_ms2"] == 250000
    assert result["intervals"][-1]["overlap"]


def test_same_speaker_spans_merge_before_transition():
    turns = [
        Turn(role="interviewer", start_sec=0, end_sec=1),
        Turn(role="interviewer", start_sec=1.2, end_sec=2),
        Turn(role="candidate", start_sec=2.2, end_sec=3),
    ]
    assert turn_intervals(turns, "reviewed")["mean_ms"] == pytest.approx(200)


@pytest.mark.parametrize("start,end", [(2, 1), (1, 1), (-1, 2), (float("nan"), 2)])
def test_bad_turn_intervals_rejected(start, end):
    with pytest.raises(ValidationError):
        Turn(role="candidate", start_sec=start, end_sec=end)


def test_word_metrics_and_quality_coverage_do_not_invent_pauses():
    words: list[tuple[float, float]] = [(0.5, 1), (3.5, 4), (7.5, 8)]
    full = word_metrics(words, 10)
    assert full["recording_wpm"] == 18
    assert len(full["long_pauses"]) == 2
    result = quality_aware_speech(
        words,
        [
            {"start_sec": 0, "end_sec": 3, "quality": "ok"},
            {"start_sec": 3, "end_sec": 7, "quality": "low_audio_quality"},
            {"start_sec": 7, "end_sec": 10, "quality": "ok"},
        ],
        10,
    )
    assert result["recording_wpm"] is None
    assert result["wpm_good_quality_windows"] == 20
    assert result["word_count"] == 2
    assert result["long_pauses"] == []
    assert result["coverage_fraction"] == 0.6


@pytest.mark.parametrize("words,duration", [([(2, 1)], 3), ([(0, 4)], 3), ([], 0), ([(float("nan"), 1)], 3)])
def test_invalid_word_times_rejected(words, duration):
    with pytest.raises(ValueError):
        word_metrics(words, duration)


def waveform():
    rng = np.random.default_rng(42)
    samples = rng.normal(0, 0.001, 5 * RATE).astype(np.float32)
    samples[RATE:] += (0.1 * np.sin(2 * np.pi * 160 * np.arange(4 * RATE) / RATE)).astype(np.float32)
    mask = np.arange(len(samples) // FRAME) >= RATE // FRAME
    return samples, mask


def test_snr_is_explicitly_a_blind_estimate():
    samples, mask = waveform()
    result = quality(samples, mask)
    assert result["quality"] == "ok"
    assert result["snr_db"] > 30
    assert result["snr_method"] == "speech_nonspeech_power_estimate"
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("mode", ["silence", "clip", "no_noise_reference", "noise"])
def test_degraded_or_unidentifiable_quality_is_gated(mode):
    samples, mask = waveform()
    if mode == "silence":
        samples[:] = 0
    elif mode == "clip":
        samples[:RATE] = 1
    elif mode == "no_noise_reference":
        mask[:] = True
    else:
        samples = np.random.default_rng(1).normal(0, 0.1, len(samples))
    assert quality(samples, mask)["quality"] == "low_audio_quality"


def test_actual_acoustic_extractor_on_stable_tone():
    pytest.importorskip("librosa", reason="Install requirements-audio.txt in the isolated audio environment")
    pytest.importorskip("parselmouth", reason="Install requirements-audio.txt in the isolated audio environment")
    samples = (0.1 * np.sin(2 * np.pi * 160 * np.arange(5 * RATE) / RATE)).astype(np.float32)
    result = PraatLibrosaFeatures().measure(samples)
    assert result["f0_mean_hz"] == pytest.approx(160, abs=1)
    assert result["jitter_local_ratio"] < 0.001
    assert result["shimmer_local_ratio"] < 0.001
    assert len(result["mfcc_mean"]) == 13
    assert len(result["mfcc_variance"]) == 13
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize(
    "reference",
    [
        "https://example.test/recording",
        f"s3://other/{KEY}",
        f"s3://private/{PREFIX}../audio",
        f"s3://private/{KEY}?token=synthetic",
        f"s3://private/{PREFIX}nested//audio",
    ],
)
def test_object_reference_cannot_escape_bucket_or_tenant(reference):
    with pytest.raises(Rejected):
        object_key(reference, "private", PREFIX)


def test_storage_download_is_bounded_and_etag_pinned(tmp_path):
    store = ObjectStore.__new__(ObjectStore)
    store.bucket = "private"
    store.client = Mock()
    store.client.head_object.return_value = {"ContentLength": 3, "ETag": "synthetic", "ServerSideEncryption": "AES256"}
    body = Mock()
    body.__enter__ = Mock(return_value=body)
    body.__exit__ = Mock(return_value=False)
    body.read.side_effect = [b"abc", b""]
    store.client.get_object.return_value = {"Body": body}
    digest = store.download(KEY, tmp_path / "source", 3, 3)
    assert len(digest) == 64
    store.client.get_object.assert_called_once_with(Bucket="private", Key=KEY, IfMatch="synthetic")
    with pytest.raises(Rejected):
        store.download(KEY, tmp_path / "too-big", 2)


@pytest.mark.asyncio
async def test_default_off_never_connects(monkeypatch):
    connect = Mock(side_effect=AssertionError("unexpected_connection"))
    monkeypatch.setattr(worker.redis, "from_url", connect)
    await worker.run(AudioSettings(AUDIO_ANALYTICS_ENABLED=False))
    connect.assert_not_called()


def test_settings_fail_closed_when_enabled():
    with pytest.raises(ValidationError):
        AudioSettings(AUDIO_ANALYTICS_ENABLED=True)


class Database:
    def __init__(self, row):
        self.row = row
        self.connection = SimpleNamespace(execute=AsyncMock(side_effect=self.execute))
        self.statements = []

    async def execute(self, query, *args):
        self.statements.append(str(query))
        return SimpleNamespace(mappings=lambda: SimpleNamespace(one_or_none=lambda: self.row))

    def begin(self):
        connection = self.connection

        class Transaction:
            async def __aenter__(self):
                return connection

            async def __aexit__(self, *args):
                pass

        return Transaction()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"is_active": False},
        {"consent_withdrawn_at": WHEN},
        {"consent_user_id": UUID(int=4)},
        {"recording_url": "s3://private/other"},
        {"room_ended_at": None},
        {"media_status": "active"},
    ],
)
async def test_live_consent_and_recording_binding_are_enforced(change):
    row = record()
    row.update(change)
    db = Database(row)
    with pytest.raises(Rejected):
        async with authorized(db, event()):
            raise AssertionError("unauthorized_entry")


@pytest.mark.asyncio
async def test_final_authorization_locks_short_transaction():
    db = Database(record())
    async with authorized(db, event(), lock=True) as row:
        assert row["is_active"]
    assert "FOR SHARE OF i, a, c, u" in db.statements[-1]
    assert ":tenant_id" in db.statements[-1]


@pytest.mark.asyncio
async def test_ready_event_during_commit_retries_without_weakening_consent():
    row = {**record(), "media_status": "closing", "recording_url": None}
    with pytest.raises(RecordingCommitPending):
        async with authorized(Database(row), event()):
            pytest.fail("pending recording was authorized")
    row["consent_withdrawn_at"] = WHEN
    with pytest.raises(Rejected):
        async with authorized(Database(row), event()):
            pytest.fail("revoked consent was authorized")


def test_model_identity_uses_content_not_size_or_mtime(tmp_path):
    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "tokenizer.json").write_text("{}")
    (tmp_path / "vocabulary.txt").write_text("synthetic")
    (tmp_path / "model.bin").write_bytes(b"one")
    first = worker.model_fingerprint(tmp_path)
    (tmp_path / "model.bin").write_bytes(b"two")
    assert first != worker.model_fingerprint(tmp_path)


def test_job_identity_covers_runtime_sources_and_processing_settings(monkeypatch):
    monkeypatch.setattr(worker, "runtime_identity", lambda: "runtime-one")
    first = worker.job_identity("manifest", {"audio": "original"}, "model", {"denoise": False})
    assert first != worker.job_identity("changed", {"audio": "original"}, "model", {"denoise": False})
    assert first != worker.job_identity("manifest", {"audio": "changed"}, "model", {"denoise": False})
    assert first != worker.job_identity("manifest", {"audio": "original"}, "changed", {"denoise": False})
    assert first != worker.job_identity("manifest", {"audio": "original"}, "model", {"denoise": True})
    monkeypatch.setattr(worker, "runtime_identity", lambda: "runtime-two")
    assert first != worker.job_identity("manifest", {"audio": "original"}, "model", {"denoise": False})


def test_ffmpeg_preserves_sample_count_and_isolates_selected_channel(tmp_path):
    import shutil
    import wave
    from app.audio_analytics.engine import decode

    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg binary required for real channel isolation")
    time_axis = np.arange(2 * RATE) / RATE
    candidate = 0.1 * np.sin(2 * np.pi * 160 * time_axis)
    interviewer = 0.1 * np.sin(2 * np.pi * 320 * time_axis)
    stereo = np.stack([candidate, interviewer], axis=1)
    source = tmp_path / "stereo.wav"
    with wave.open(str(source), "wb") as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(RATE)
        stream.writeframes((stereo * 32767).astype("<i2").tobytes())
    output = decode(source, tmp_path / "isolated.wav", 0)
    assert len(output) == len(candidate)
    assert isinstance(output, np.ndarray)
    assert np.corrcoef(candidate, output)[0, 1] > 0.999
    spectrum = np.abs(np.fft.rfft(output))
    assert spectrum[320] > spectrum[640] * 1000


@pytest.mark.asyncio
async def test_atomic_completion_is_idempotent_and_fenced():
    pytest.importorskip("lupa", reason="Install requirements-audio-dev.txt for Redis Lua execution")
    fakeredis = pytest.importorskip("fakeredis.aioredis")
    client = fakeredis.FakeRedis(decode_responses=True)
    try:
        await client.xgroup_create(worker.STREAM, worker.GROUP, id="0", mkstream=True)
        first = await client.xadd(worker.STREAM, {"event_type": "INTERVIEW_RECORDING_READY"})
        second = await client.xadd(worker.STREAM, {"event_type": "INTERVIEW_RECORDING_READY"})
        await client.xreadgroup(worker.GROUP, "synthetic", {worker.STREAM: ">"}, count=2)
        await client.set(worker.LEASE, "current", px=30000)

        async def complete(token, message):
            return await client.eval(
                worker.COMPLETE,
                4,
                worker.LEASE,
                "dedupe",
                "audio-analytics-results",
                worker.STREAM,
                token,
                worker.GROUP,
                message,
                TENANT,
                INTERVIEW,
                "s3://private/result",
                "audio-descriptive-v1",
                "f" * 64,
            )

        assert await complete("stale", first) == -1
        assert await client.xlen("audio-analytics-results") == 0
        assert await complete("current", first) == 1
        assert await complete("current", second) == 1
        assert await client.xlen("audio-analytics-results") == 1
        assert (await client.xpending(worker.STREAM, worker.GROUP))["pending"] == 0
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_retry_exhaustion_dead_letter_is_atomic():
    pytest.importorskip("lupa", reason="Install requirements-audio-dev.txt for Redis Lua execution")
    fakeredis = pytest.importorskip("fakeredis.aioredis")
    client = fakeredis.FakeRedis(decode_responses=True)
    try:
        await client.xgroup_create(worker.STREAM, worker.GROUP, id="0", mkstream=True)
        message = await client.xadd(worker.STREAM, {"event_type": "INTERVIEW_RECORDING_READY"})
        await client.xreadgroup(worker.GROUP, "synthetic", {worker.STREAM: ">"})
        await client.set(worker.LEASE, "current", px=30000)
        assert (
            await client.eval(
                worker.FAIL,
                3,
                worker.LEASE,
                "failed",
                worker.STREAM,
                "current",
                worker.GROUP,
                message,
                "processing_failed",
            )
            == 1
        )
        items = await client.xrange("failed")
        assert len(items) == 1
        assert set(items[0][1]) == {"event_type", "source_id", "code"}
        assert (await client.xpending(worker.STREAM, worker.GROUP))["pending"] == 0
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_revocation_kills_running_engine_before_reading_result(monkeypatch, tmp_path):
    class Process:
        returncode = None
        pid = 1234567

        async def wait(self):
            self.returncode = 1
            return 1

        def kill(self):
            self.returncode = 1

    process = Process()
    monkeypatch.setattr(worker.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    kill_group = Mock(side_effect=lambda *args: process.kill())
    monkeypatch.setattr(worker.os, "killpg", kill_group, raising=False)
    consent_check = AsyncMock(side_effect=Rejected("recording_not_authorized"))
    with pytest.raises(Rejected, match="recording_not_authorized"):
        await worker.engine_process({"threads": 1}, tmp_path, 600, worker.asyncio.Event(), consent_check)
    assert process.returncode == 1
    assert not (tmp_path / "result.json").exists()


def test_result_schema_rejects_scores_and_low_quality_features():
    from app.audio_analytics.results import Result, Window

    with pytest.raises(ValidationError):
        Window.model_validate(
            {
                "start_sec": 0,
                "end_sec": 5,
                "quality": "low_audio_quality",
                "snr_db": 0,
                "diagnostic": None,
                "acoustics": {"stress_score": 80},
            }
        )
    assert "stress_score" not in json.dumps(Result.model_json_schema())
    assert Result.model_json_schema()["additionalProperties"] is False


def test_chunked_asr_has_bounded_inputs_and_unique_midpoint_ownership():
    from app.audio_analytics.engine import transcribe_words

    calls = []

    class Model:
        def transcribe(self, audio, **options):
            calls.append(len(audio) / RATE)
            if len(calls) == 1:
                # The last word belongs to the next ownership region.
                values = [(27.5, 28.5), (1, 2)]
                language = "en"
            else:
                values = [(0.5, 1.5), (2, 3)]
                language = "fa"
            words = [SimpleNamespace(start=a, end=b, word="synthetic") for a, b in values]
            return iter([SimpleNamespace(words=words)]), SimpleNamespace(language=language)

    audio = np.zeros(56 * RATE, dtype=np.float32)
    words, invalid, language = transcribe_words(Model(), audio, np.ones(len(audio) // FRAME, dtype=bool))
    assert max(calls) <= 30
    assert words == [(1, 2), (27.5, 28.5), (29, 30)]
    assert invalid == 0
    assert language == "mixed"


def test_long_audio_uses_bounded_windows_and_preserves_boundary_speech(tmp_path, monkeypatch):
    import wave
    from app.audio_analytics import engine

    path = tmp_path / "long.wav"
    monkeypatch.setattr(engine, "RATE", 10)
    monkeypatch.setattr(engine.subprocess, "run", Mock())
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 10, 0, "NONE", ""))
        wav.writeframes(np.full(18610, 16384, dtype="<i2").tobytes())
    audio = engine.decode(tmp_path / "input.flac", path, 0)
    assert isinstance(audio, engine.WaveSlices)

    def detect(samples, vad_options):
        assert len(samples) <= 3020
        assert np.all(samples == 0.5)
        return [{"start": 0, "end": len(samples)}]

    assert engine.speech_segments(audio, detect, None) == [{"start": 0, "end": 18610}]
    monkeypatch.setattr(engine, "MAX_AUDIO_SECONDS", 1860)
    with pytest.raises(ValueError, match="duration_out_of_bounds"):
        engine.decode(tmp_path / "input.flac", path, 0)


def test_chunked_asr_skips_silence():
    from app.audio_analytics.engine import transcribe_words

    model = Mock()
    words, invalid, language = transcribe_words(
        model, np.zeros(30 * RATE, dtype=np.float32), np.zeros(1500, dtype=bool)
    )
    assert (words, invalid, language) == ([], 0, "und")
    model.transcribe.assert_not_called()


def test_batched_asr_preserves_word_times_and_requests_bounded_multilingual_batches():
    from app.audio_analytics.engine import transcribe_words

    model = Mock()
    model.transcribe.return_value = (
        iter([SimpleNamespace(words=[SimpleNamespace(start=2, end=2.3, word="آزمون")])]),
        SimpleNamespace(language="fa"),
    )
    audio = np.zeros(60 * RATE, dtype=np.float32)
    words, invalid, language = transcribe_words(model, audio, np.ones(3000, dtype=bool), batched=True)
    assert words == [(2, 2.3)]
    assert (invalid, language) == (0, "fa")
    options = model.transcribe.call_args.kwargs
    assert options["word_timestamps"] and options["multilingual"]
    assert options["batch_size"] == 4
    assert options["chunk_length"] == 15
    assert options["without_timestamps"] is False


@pytest.mark.parametrize(
    "changes",
    [
        {"tenant_id": str(UUID(int=999))},
        {"consent_version": "other"},
        {"consent_accepted_at": "2026-01-02T00:00:00+00:00"},
    ],
)
def test_manifest_identity_and_consent_cannot_be_substituted(changes):
    data = manifest_data()
    data.update(changes)
    with pytest.raises(Rejected):
        validate_manifest(event(), record(), Manifest.model_validate(data), "private")


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked", [False, True])
async def test_worker_pipeline_publishes_only_after_final_consent(monkeypatch, revoked):
    pytest.importorskip("lupa", reason="Install requirements-audio-dev.txt for Redis Lua execution")
    fakeredis = pytest.importorskip("fakeredis.aioredis")
    client = fakeredis.FakeRedis(decode_responses=True)
    paths = []
    writes = []
    deleted = []

    @asynccontextmanager
    async def authorize(database, item, lock=False):
        if revoked and lock:
            raise Rejected("recording_not_authorized")
        yield record()

    def download(key, destination, limit, expected=None):
        paths.append(destination)
        destination.write_bytes(json.dumps(manifest_data()).encode() if key.endswith("manifest.json") else b"a" * 20)
        return "a" * 64

    store = SimpleNamespace(
        check_private=Mock(),
        download=download,
        write_result=lambda key, content: writes.append((key, content)),
        delete_result=lambda key: deleted.append(key),
    )
    measure = AsyncMock(return_value={"timings": {}})
    monkeypatch.setattr(worker, "authorized", authorize)
    monkeypatch.setattr(worker, "engine_process", measure)
    monkeypatch.setattr(worker, "job_identity", lambda *args: "f" * 64)
    monkeypatch.setattr(worker, "runtime_identity", lambda: "b" * 64)
    settings = AudioSettings(INTERVIEW_RECORDING_S3_BUCKET="private", AUDIO_MODEL_PATH="synthetic-local-model")
    try:
        await client.xgroup_create(worker.STREAM, worker.GROUP, id="0", mkstream=True)
        await client.set(worker.LEASE, "current", px=30000)
        for attempt in range(2 if not revoked else 1):
            message = await client.xadd(worker.STREAM, event())
            await client.xreadgroup(worker.GROUP, "synthetic", {worker.STREAM: ">"})
            call = worker.process(
                client, None, store, settings, message, event(), "current", worker.asyncio.Event(), "a" * 64
            )
            if revoked:
                with pytest.raises(Rejected, match="recording_not_authorized"):
                    await call
            else:
                await call
        assert len(writes) == 1
        assert len(deleted) == (1 if revoked else 0)
        assert measure.await_count == 1
        assert await client.xlen("audio-analytics-results") == (0 if revoked else 1)
        assert all(not path.exists() for path in paths)
    finally:
        await client.aclose()
