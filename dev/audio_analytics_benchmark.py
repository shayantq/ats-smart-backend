"""Storage-inclusive local benchmark; numeric reports and HMAC-only transient hypotheses."""

import argparse
import asyncio
from contextlib import ExitStack, suppress
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import tempfile
import time
from uuid import UUID
import wave

import numpy as np

from app.audio_analytics.contracts import VERSION
from app.audio_analytics.engine import decode
from app.audio_analytics.evaluation import Reference, assess, repeat_stability
from app.audio_analytics.storage import ENCRYPTION
from app.audio_analytics.worker import engine_process, model_fingerprint, storage_io
from dev.audio_benchmark_support import (
    add_noise,
    cgroup_snapshot,
    configured_store,
    emulated_store,
    report_destination,
    resource_checks,
    write_report,
)
from dev.audio_fixture_verification import (
    attribution_metrics,
    consume_observation,
    fixture_file,
    load_fixture,
)


def prepare_source(
    source: Path, directory: Path, noise_kind: str | None, noise_file: Path | None, snr_db: float | None
) -> tuple[Path, dict | None]:
    if noise_kind not in {None, "pink", "file"}:
        raise ValueError("invalid_noise_kind")
    if noise_kind is None:
        if noise_file is not None or snr_db is not None:
            raise ValueError("noise_kind_required")
        return source.resolve(), None
    if snr_db is None:
        raise ValueError("added_snr_required")
    clean = decode(source, directory / "clean.wav", 0)
    if noise_kind == "file":
        if noise_file is None:
            raise ValueError("noise_file_required")
        noise = decode(noise_file, directory / "noise.wav", 0)
    else:
        seed = np.random.default_rng(42).normal(size=16000 * 10)
        spectrum = np.fft.rfft(seed)
        spectrum /= np.sqrt(np.maximum(np.arange(len(spectrum)), 1))
        noise = np.fft.irfft(spectrum, n=len(seed)).astype(np.float32)
    mixed, metadata = add_noise(clean, noise, snr_db)
    metadata["kind"] = noise_kind
    metadata["noise_looped_to_recording_length"] = len(noise) < len(clean)
    destination = directory / "augmented.wav"
    with wave.open(str(destination), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes((mixed * 32767).astype("<i2").tobytes())
    return destination, metadata


async def round_trip(
    spec: dict,
    directory: Path,
    source: Path | dict[str, Path],
    store,
    input_key: str | dict[str, str],
    result_key: str,
    timeout: int,
    lost: asyncio.Event,
    audit: list | None,
    speech_audit: list | None = None,
) -> tuple[dict, dict]:
    total_start = time.perf_counter()
    timings = {"storage_check_sec": 0.0, "download_sec": 0.0, "upload_sec": 0.0, "job_started_at_unix": time.time()}
    if store is not None:
        tick = time.perf_counter()
        await storage_io(store.check_private)
        timings["storage_check_sec"] = time.perf_counter() - tick
    tick = time.perf_counter()
    sources = source if isinstance(source, dict) else {spec["manifest"]["tracks"][0]["key"]: source}
    input_keys = input_key if isinstance(input_key, dict) else {next(iter(sources)): input_key}
    files = {}
    for index, (key, media) in enumerate(sources.items()):
        target = directory / f"source-{index}.media"
        if store is None:
            await storage_io(shutil.copyfile, media, target)
        else:
            await storage_io(store.download, input_keys[key], target, 256 * 1024 * 1024, media.stat().st_size)
        files[key] = str(target)
    timings["download_sec"] = time.perf_counter() - tick
    spec["files"] = files
    tick = time.perf_counter()
    result = await engine_process(
        spec, directory, timeout, lost, lambda: asyncio.sleep(0), audit_sink=audit, speech_sink=speech_audit
    )
    timings["engine_wall_sec"] = time.perf_counter() - tick
    tick = time.perf_counter()
    if store is not None:
        encoded = json.dumps(result, allow_nan=False, separators=(",", ":")).encode()
        await storage_io(store.write_result, result_key, encoded)
    timings["upload_sec"] = time.perf_counter() - tick if store is not None else 0.0
    timings["total_sec"] = time.perf_counter() - total_start
    timings["job_finished_at_unix"] = time.time()
    tick = time.perf_counter()
    if store is not None:
        consumed = directory / "consumer-result.json"
        await storage_io(store.download, result_key, consumed, 16 * 1024 * 1024)
        payload = consumed.read_bytes()
    else:
        payload = json.dumps(result, allow_nan=False).encode()
    consume_observation(payload, UUID(spec["manifest"]["tenant_id"]), UUID(spec["manifest"]["interview_id"]))
    timings["consumer_validation_sec_outside_job_timer"] = time.perf_counter() - tick
    return result, timings


async def monitored_run(spec, directory, source, store, input_key, result_key, timeout, audit, speech_audit=None):
    import psutil

    lost = asyncio.Event()
    before = cgroup_snapshot()
    peak_rss = peak_tree = 0
    minimum_free = psutil.virtual_memory().available
    parent = psutil.Process()
    task = asyncio.create_task(
        round_trip(spec, directory, source, store, input_key, result_key, timeout, lost, audit, speech_audit)
    )
    try:
        deadline = time.monotonic() + timeout + 100
        while not task.done():
            rss = 0
            for child in parent.children(recursive=True):
                with suppress(psutil.NoSuchProcess, psutil.AccessDenied):
                    rss += child.memory_info().rss
            peak_rss = max(peak_rss, rss)
            peak_tree = max(peak_tree, rss + parent.memory_info().rss)
            minimum_free = min(minimum_free, psutil.virtual_memory().available)
            if minimum_free < 3 * 1024**3:
                lost.set()
            if time.monotonic() > deadline:
                raise TimeoutError("benchmark_deadline")
            await asyncio.sleep(0.1)
        result, timings = await task
        after = cgroup_snapshot()
        return (
            result,
            timings,
            {
                "peak_child_rss_bytes": peak_rss,
                "peak_process_tree_rss_bytes": peak_tree,
                "min_host_available_bytes": minimum_free,
                "cgroup_before": before,
                "cgroup_after": after,
                "resource_limits": resource_checks(before, after),
            },
        )
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def benchmark(
    source: Path | None,
    model: Path,
    threads: int,
    output: Path,
    timeout: int,
    fixture_kind: str,
    expected_words: int | None,
    *,
    storage_mode: str = "none",
    settings_file: Path | None = None,
    allow_remote_storage: bool = False,
    reference_path: Path | None = None,
    repeats: int = 1,
    noise_kind: str | None = None,
    noise_file: Path | None = None,
    snr_db: float | None = None,
    fixture_path: Path | None = None,
):
    import psutil

    output = report_destination(output)
    if not 1 <= repeats <= 3 or not 30 <= timeout <= 1800:
        raise ValueError("invalid_benchmark_bounds")
    model_hash = model_fingerprint(model)
    if psutil.virtual_memory().available < 3 * 1024**3:
        raise ValueError("insufficient_host_memory")
    bundle = load_fixture(fixture_path) if fixture_path is not None else None
    if bundle is not None:
        candidate = next(t for t in bundle.tracks if t.role == "candidate")
        source = fixture_file(fixture_path.parent, candidate.audio_file)
        linked_reference = (
            fixture_file(fixture_path.parent, candidate.reference_file) if candidate.reference_file else None
        )
        if reference_path is not None and (linked_reference is None or reference_path.resolve() != linked_reference):
            raise ValueError("fixture_reference_conflict")
        reference_path = linked_reference
        fixture_kind = "modular_fixture"
    if source is None:
        raise ValueError("source_or_fixture_required")
    reference = None
    if reference_path is not None:
        if reference_path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("reference_too_large")
        reference = Reference.model_validate_json(reference_path.read_bytes())
        if bundle is not None and (bundle.kind == "consented_human") != (reference.kind == "consented_human"):
            raise ValueError("fixture_reference_provenance_mismatch")
    tenant, interview = str(UUID(int=1)), str(UUID(int=2))
    key = f"interviews/{UUID(tenant).hex}/{UUID(interview).hex}/synthetic/candidate.wav"
    report = {
        "algorithm_version": VERSION,
        "fixture_kind": fixture_kind,
        "platform": platform.system(),
        "cpu": platform.processor(),
        "logical_cpus": os.cpu_count(),
        "threads": threads,
        "compute_profile": "limited_threads",
        "asr_model_sha256": model_hash,
        "storage_mode": storage_mode,
        "cache_state": "new_engine_process_os_cache_uncontrolled",
        "core_api_latency_verified": False,
        "attribution_accuracy_verified": False,
        "reviewed_bilingual_fixture_available": bool(
            reference
            and reference.reviewed
            and reference.kind == "consented_human"
            and {w.language for w in reference.words} == {"fa", "en"}
        ),
        "runs": [],
        "status": "running",
    }
    observations = []
    with tempfile.TemporaryDirectory(prefix="ats-audio-benchmark-") as directory_name, ExitStack() as stack:
        directory = Path(directory_name)
        prepared, noise_metadata = prepare_source(source, directory, noise_kind, noise_file, snr_db)
        sources = {key: prepared}
        manifest_tracks = [{"kind": "audio", "key": key, "bytes": prepared.stat().st_size}]
        if bundle is not None:
            sources, manifest_tracks = {}, []
            for index, track in enumerate(bundle.tracks):
                media = prepared if track.role == "candidate" else fixture_file(fixture_path.parent, track.audio_file)
                media_key = f"interviews/{UUID(tenant).hex}/{UUID(interview).hex}/synthetic/track-{index}.media"
                sources[media_key] = media
                manifest_tracks.append(
                    {
                        "kind": "audio",
                        "key": media_key,
                        "bytes": media.stat().st_size,
                        "role": track.role,
                        "offset_sec": track.offset_sec,
                    }
                )
        report["noise_injection"] = noise_metadata
        if storage_mode == "emulator":
            store = stack.enter_context(emulated_store(directory))
        elif storage_mode == "s3" and settings_file is not None:
            store = configured_store(settings_file, allow_remote_storage)
        elif storage_mode == "none":
            store = None
        else:
            raise ValueError("storage_configuration_required")
        prefix = "audio-benchmark/" + secrets.token_hex(16) + "/"
        input_keys = {media_key: prefix + f"input-{i}.media" for i, media_key in enumerate(sources)}
        created = []
        try:
            if store is not None:
                for media_key, file in sources.items():
                    input_key = input_keys[media_key]
                    created.append(input_key)
                    with file.open("rb") as media:
                        await storage_io(
                            lambda: store.client.put_object(Bucket=store.bucket, Key=input_key, Body=media)
                        )
                    head = await storage_io(lambda: store.client.head_object(Bucket=store.bucket, Key=input_key))
                    if head.get("ServerSideEncryption") not in ENCRYPTION:
                        raise ValueError("seed_encryption_not_asserted")
            report["transport_tls_verified"] = store is not None
            report["at_rest_encryption_evidence"] = (
                "emulated_sse_metadata_only"
                if storage_mode == "emulator"
                else "server_asserted_sse_head_metadata" if store is not None else "UNVERIFIED"
            )
            for index in range(repeats):
                run_dir = directory / f"run-{index}"
                run_dir.mkdir()
                secret = secrets.token_bytes(32)
                spec = {
                    "manifest": {
                        "version": 2 if bundle is not None else 1,
                        "tenant_id": tenant,
                        "interview_id": interview,
                        "consent_version": "interview-recording-ai-v1",
                        "consent_accepted_at": "2026-01-01T00:00:00+00:00",
                        "tracks": manifest_tracks,
                    },
                    "model_path": str(model.resolve()),
                    "threads": threads,
                    "denoise": False,
                    "min_snr_db": 10.0,
                }
                audit = [] if reference is not None else None
                speech_audit = [] if bundle is not None else None
                if bundle is not None:
                    spec["verify_attribution"] = True
                if reference is not None:
                    spec["evaluation_hmac_key"] = secret.hex()
                result_key = prefix + f"result-{index}.json"
                if store is not None:
                    created.append(result_key)
                started = time.time()
                result, timings, resources = await monitored_run(
                    spec, run_dir, sources, store, input_keys, result_key, timeout, audit, speech_audit
                )
                ended = time.time()
                duration = sum(t["duration_sec"] for t in result["tracks"])
                if reference is not None and abs(duration - reference.duration_sec) > 0.05:
                    raise ValueError("reference_duration_mismatch")
                windows = [w for t in result["tracks"] for w in t["windows"]]
                accepted = sum(len(t["word_timestamps"]) for t in result["tracks"])
                record = {
                    "started_at_unix": timings.get("job_started_at_unix", started),
                    "finished_at_unix": timings.get("job_finished_at_unix", ended),
                    "duration_sec": duration,
                    "total_sec": timings["total_sec"],
                    "real_time_factor": timings["total_sec"] / duration,
                    "under_180_sec": timings["total_sec"] <= 180,
                    "duration_is_30min": abs(duration - 1800) < 0.05,
                    "storage_inclusive": store is not None,
                    "timings": {**result["timings"], **timings},
                    "windows": len(windows),
                    "quality_accepted_windows": sum(w["quality"] == "ok" for w in windows),
                    "accepted_words": accepted,
                    "invalid_word_timestamp_count": sum(t["invalid_word_timestamp_count"] for t in result["tracks"]),
                    "expected_words": expected_words,
                    "word_count_matches_expected": accepted == expected_words if expected_words is not None else None,
                    "detected_languages": [t["language"] for t in result["tracks"]],
                    "turn_taking_status": result["turn_taking"]["status"],
                    "turn_taking_latency": result["turn_taking_latency"],
                    "consumer_contract_validated": True,
                    **resources,
                }
                grading_start = time.perf_counter()
                record["attribution"] = attribution_metrics(bundle, speech_audit or [])
                if reference is None:
                    record["evaluation"] = {"status": "UNVERIFIED_no_reference"}
                else:
                    record["evaluation"], aligned = assess(reference, audit, secret, windows)
                    observations.append(aligned)
                record["evaluation_sec_outside_job_timer"] = time.perf_counter() - grading_start
                report["runs"].append(record)
                write_report(output, report)
                for stage in ("download_sec", "decode_sec", "transcription_sec", "features_sec", "upload_sec"):
                    print(json.dumps({"run": index, "stage": stage, "seconds": record["timings"][stage]}), flush=True)
            report["timestamp_repeatability"] = (
                repeat_stability(observations, len(reference.words))
                if reference is not None
                else {"status": "UNVERIFIED_no_reference"}
            )
            report["status"] = "completed"
        except Exception as error:
            report["status"] = "failed"
            report["failure_class"] = type(error).__name__
            write_report(output, report)
            raise
        finally:
            cleanup_errors = 0
            if store is not None:
                for item in created:
                    try:
                        await storage_io(store.delete_result, item)
                    except Exception:
                        cleanup_errors += 1
            report["cleanup_errors"] = cleanup_errors
            if cleanup_errors:
                report["status"] = "failed_cleanup"
            write_report(output, report)
    print(
        json.dumps(
            {
                "status": report["status"],
                "runs": len(report["runs"]),
                "total_sec": [r["total_sec"] for r in report["runs"]],
                "under_180_sec": [r["under_180_sec"] for r in report["runs"]],
            }
        )
    )
    return report


def main():
    parser = argparse.ArgumentParser()
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--source", type=Path)
    inputs.add_argument("--fixture", type=Path)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--threads", type=int, choices=[1, 2], default=1)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--fixture-kind", choices=["operator_supplied", "synthetic_tts"], default="operator_supplied")
    parser.add_argument("--expected-words", type=int)
    parser.add_argument("--storage", choices=["none", "emulator", "s3"], default="none")
    parser.add_argument("--settings-file", type=Path)
    parser.add_argument("--allow-remote-storage", action="store_true")
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--noise", choices=["pink", "file"])
    parser.add_argument("--noise-file", type=Path)
    parser.add_argument("--snr-db", type=float)
    parser.add_argument("--enforce-180", action="store_true")
    args = parser.parse_args()
    try:
        report = asyncio.run(
            benchmark(
                args.source,
                args.model,
                args.threads,
                args.output,
                args.timeout,
                args.fixture_kind,
                args.expected_words,
                storage_mode=args.storage,
                settings_file=args.settings_file,
                allow_remote_storage=args.allow_remote_storage,
                reference_path=args.reference,
                repeats=args.repeats,
                noise_kind=args.noise,
                noise_file=args.noise_file,
                snr_db=args.snr_db,
                fixture_path=args.fixture,
            )
        )
        if report["status"] != "completed":
            raise SystemExit(1)
        if args.enforce_180 and any(
            not r["duration_is_30min"] or not r["storage_inclusive"] or not r["under_180_sec"] for r in report["runs"]
        ):
            raise SystemExit(2)
    except Exception as error:
        print(json.dumps({"benchmark_failed": type(error).__name__}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
