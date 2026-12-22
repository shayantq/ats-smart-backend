"""Reconstruct a seeded quality fixture and sweep thresholds without ASR or text."""

import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import time

import numpy as np

from app.audio_analytics.features import FRAME, RATE, quality
from app.audio_analytics.engine import decode
from dev.audio_analytics_benchmark import prepare_source
from dev.audio_benchmark_support import write_report


def inspect_quality(
    source: Path,
    output: Path,
    thresholds: list[float],
    noise_kind: str | None = None,
    noise_file: Path | None = None,
    added_snr_db: float | None = None,
) -> dict:
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    start = time.perf_counter()
    fingerprint = hashlib.sha256()
    with source.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            fingerprint.update(block)
    with tempfile.TemporaryDirectory(prefix="ats-quality-probe-") as name:
        folder = Path(name)
        prepared, injection = prepare_source(source, folder, noise_kind, noise_file, added_snr_db)
        raw = decode(prepared, folder / "quality.wav", 0)
        spans = get_speech_timestamps(raw, vad_options=VadOptions(min_silence_duration_ms=200))
        mask = np.zeros(len(raw) // FRAME, dtype=bool)
        for span in spans:
            mask[(int(span["start"]) + FRAME - 1) // FRAME : int(span["end"]) // FRAME] = True
        rows = []
        for threshold in thresholds:
            windows = []
            for begin in range(0, len(raw), RATE * 5):
                end = min(begin + RATE * 5, len(raw))
                if end - begin < FRAME:
                    continue
                windows.append(
                    {
                        "start_sec": begin / RATE,
                        "end_sec": end / RATE,
                        **quality(raw[begin:end], mask[begin // FRAME : end // FRAME], threshold),
                    }
                )
            rows.append({"threshold_db": threshold, "windows": windows})
        report = {
            "source_sha256": fingerprint.hexdigest(),
            "duration_sec": len(raw) / RATE,
            "noise_injection": injection,
            "threshold_sweep": rows,
            "elapsed_sec": time.perf_counter() - start,
            "calibration_status": "controlled_probe_not_reviewed_device_calibration",
        }
        write_report(output, report)
        return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--thresholds", type=float, nargs="+", default=[5, 10, 20])
    parser.add_argument("--noise", choices=["pink", "file"])
    parser.add_argument("--noise-file", type=Path)
    parser.add_argument("--snr-db", type=float)
    args = parser.parse_args()
    try:
        report = inspect_quality(args.source, args.output, args.thresholds, args.noise, args.noise_file, args.snr_db)
        print(
            json.dumps(
                {
                    "thresholds": [
                        {
                            "threshold_db": r["threshold_db"],
                            "low_windows": sum(w["quality"] == "low_audio_quality" for w in r["windows"]),
                            "snr_db": [w["snr_db"] for w in r["windows"]],
                            "reasons": [w["quality_reasons"] for w in r["windows"]],
                        }
                        for r in report["threshold_sweep"]
                    ]
                }
            )
        )
    except Exception as error:
        print(json.dumps({"probe_failed": type(error).__name__}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
