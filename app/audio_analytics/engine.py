"""Bounded subprocess entry point; no network model downloads or transcript persistence."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import wave

import numpy as np

from .contracts import MAX_AUDIO_SECONDS, VERSION, Manifest, Turn, quality_aware_speech, turn_intervals
from .features import FRAME, RATE, FeatureExtractor, PraatLibrosaFeatures, quality
from .results import Result
from app.media_pts import probe


class WaveSlices:
    """فقط پنجرهٔ مورد نیاز را از فایل موقت PCM به حافظه می‌آورد."""

    def __init__(self, path, length):
        self.path = path
        self.length = length

    def __len__(self):
        return self.length

    def __getitem__(self, span):
        start, stop, step = span.indices(self.length)
        if step != 1 or stop < start:
            raise ValueError("invalid_decoded_range")
        with wave.open(str(self.path)) as wav:
            wav.setpos(start)
            samples = np.frombuffer(wav.readframes(stop - start), dtype="<i2")
        if len(samples) != stop - start:
            raise ValueError("short_decoded_audio")
        return samples.astype(np.float32) / 32768


def speech_segments(audio, detect, options):
    if not isinstance(audio, WaveSlices):
        return detect(audio, vad_options=options)
    segments = []
    stride = 300 * RATE
    for start in range(0, len(audio), stride):
        stop = min(start + stride, len(audio))
        left, right = max(0, start - RATE), min(len(audio), stop + RATE)
        for item in detect(audio[left:right], vad_options=options):
            begin = max(start, left + int(item["start"]))
            end = min(stop, left + int(item["end"]))
            if end <= begin:
                continue
            if segments and begin == segments[-1]["end"]:
                segments[-1]["end"] = end
            else:
                segments.append({"start": begin, "end": end})
    return segments


def decode(source: Path, destination: Path, channel: int, denoise: bool = False):
    filters = f"asetpts=PTS-STARTPTS,pan=mono|c0=c{channel},aresample={RATE}"
    if denoise:
        filters += ",afftdn"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-threads",
            "1",
            "-protocol_whitelist",
            "file,pipe",
            "-format_whitelist",
            "wav,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,ogg,mp3,flac,aac",
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-af",
            filters,
            "-t",
            str(MAX_AUDIO_SECONDS + 1),
            "-c:a",
            "pcm_s16le",
            str(destination),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=90,
    )
    with wave.open(str(destination)) as wav:
        if wav.getframerate() != RATE or wav.getnchannels() != 1 or wav.getsampwidth() != 2:
            raise ValueError("invalid_decoded_format")
        if not 0 < wav.getnframes() <= MAX_AUDIO_SECONDS * RATE:
            raise ValueError("duration_out_of_bounds")
        if wav.getnframes() > 1800 * RATE:
            return WaveSlices(destination, wav.getnframes())
        return np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32) / 32768


def audio_clock(source, decoded_samples):
    clock, _ = probe(source, audio=True)
    if abs(clock["sample_count"] * RATE - decoded_samples * clock["sample_rate"]) > clock["sample_rate"]:
        clock["continuous"] = False
    return clock


def transcribe_words(
    model,
    audio: np.ndarray | WaveSlices,
    speech_mask: np.ndarray,
    batched: bool = False,
    batch_size: int = 4,
    observe=None,
):
    """28-second ownership regions with one-second context on each side.

    Only the owning region retains each word midpoint. This bounds Whisper's
    spectrogram allocation independently of the recording length.
    """
    words = []
    languages = set()
    invalid = 0
    duration = len(audio) / RATE
    stride = len(audio) if batched else 28 * RATE
    for begin in range(0, len(audio), stride):
        end = min(begin + stride, len(audio))
        if not speech_mask[begin // FRAME : end // FRAME].any():
            continue
        left, right = (0, len(audio)) if batched else (max(0, begin - RATE), min(len(audio), end + RATE))
        batch_options = (
            {
                "batch_size": batch_size,
                "multilingual": True,
                "chunk_length": 15,
                "without_timestamps": False,
            }
            if batched
            else {}
        )
        transcription, info = model.transcribe(
            audio[left:right],
            word_timestamps=True,
            vad_filter=True,
            beam_size=1,
            condition_on_previous_text=False,
            temperature=0.0,
            **batch_options,
        )
        languages.add(info.language)
        for segment in transcription:
            for word in segment.words or []:
                if not any(c.isalnum() for c in word.word):
                    continue
                start, stop = float(word.start) + left / RATE, float(word.end) + left / RATE
                if not 0 <= start < stop <= duration:
                    invalid += 1
                    if observe is not None and batched:
                        observe(word.word, None, None)
                    continue
                if begin / RATE <= (start + stop) / 2 < end / RATE:
                    if observe is not None:
                        observe(word.word, start, stop)
                    words.append((start, stop))
    language = next(iter(languages)) if len(languages) == 1 else "mixed" if languages else "und"
    return words, invalid, language


def cpu_threads(spec: dict) -> int:
    limit = 2
    requested = spec.get("threads", 1)
    if isinstance(requested, bool) or not isinstance(requested, int) or not 1 <= requested <= limit:
        raise ValueError("invalid_thread_count")
    return requested


def analyze(
    spec: dict,
    extractor: FeatureExtractor | None = None,
    audit_records: list | None = None,
    speech_records: list | None = None,
) -> dict:
    from faster_whisper import BatchedInferencePipeline, WhisperModel
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    start = time.perf_counter()
    manifest = Manifest.model_validate(spec["manifest"])
    model_path = Path(spec["model_path"])
    if not model_path.is_dir():
        raise ValueError("model_unavailable")
    threads = cpu_threads(spec)
    model = WhisperModel(
        str(model_path), device="cpu", compute_type="int8", cpu_threads=threads, num_workers=1, local_files_only=True
    )
    mode = spec.get("asr_mode", "batched")
    if mode not in {"batched", "context_chunks"}:
        raise ValueError("invalid_asr_mode")
    recognizer = BatchedInferencePipeline(model) if mode == "batched" else model
    timings = {
        "model_load_sec": time.perf_counter() - start,
        "decode_sec": 0.0,
        "vad_sec": 0.0,
        "transcription_sec": 0.0,
        "features_sec": 0.0,
    }
    extractor = extractor or PraatLibrosaFeatures()
    observer = None
    attempt_records = []
    audit_characters = 0
    if audit_records is not None:
        from .evaluation import tokens, token_hash

        audit_key = bytes.fromhex(spec["evaluation_hmac_key"])
        if len(audit_key) != 32:
            raise ValueError("invalid_evaluation_key")

        def record_word(text, begin, end):
            nonlocal audit_characters
            normalized = tokens(text)
            for token in normalized:
                audit_characters += len(token)
                if audit_characters > 150000:
                    raise ValueError("character_audit_too_large")
                if len(audit_records) + len(attempt_records) >= 20000:
                    raise ValueError("evaluation_too_large")
                attempt_records.append(
                    {
                        "token": token_hash(token, audit_key),
                        "start_sec": begin,
                        "end_sec": end,
                        "shared_interval": len(normalized) > 1,
                        "characters": [token_hash("char:" + c, audit_key) for c in token],
                    }
                )

        observer = record_word

    tracks = []
    recovery_diagnostics = set()
    duration_by_role = {"candidate": 0.0, "interviewer": 0.0}
    measured_turns = []
    clocks_valid = True
    for index, track in enumerate(manifest.tracks):
        if track.kind != "audio":
            continue
        source = Path(spec["files"][track.key])
        tick = time.perf_counter()
        raw = decode(source, source.parent / f"raw-{index}.wav", track.channel)
        clock = audio_clock(source, len(raw))
        clocks_valid &= clock["continuous"]
        duration = len(raw) / RATE
        if speech_records is not None:
            speech_records.append(
                {
                    "kind": "track",
                    "track_index": index,
                    "role": track.role,
                    "duration_sec": duration,
                    "offset_sec": track.offset_sec,
                }
            )
        duration_by_role[track.role] += duration
        if duration_by_role[track.role] > MAX_AUDIO_SECONDS:
            raise ValueError("duration_out_of_bounds")
        prepared = raw
        if spec.get("denoise", False) and track.role == "candidate":
            prepared = decode(source, source.parent / f"asr-{index}.wav", track.channel, True)
        timings["decode_sec"] += time.perf_counter() - tick
        tick = time.perf_counter()
        segments = speech_segments(raw, get_speech_timestamps, VadOptions(min_silence_duration_ms=200))
        mask = np.zeros(len(raw) // FRAME, dtype=bool)
        for segment in segments:
            first = (int(segment["start"]) + FRAME - 1) // FRAME
            last = int(segment["end"]) // FRAME
            mask[first:last] = True
            if speech_records is not None:
                speech_records.append(
                    {
                        "kind": "speech",
                        "track_index": index,
                        "role": track.role,
                        "start_sec": int(segment["start"]) / RATE,
                        "end_sec": int(segment["end"]) / RATE,
                    }
                )
            if track.offset_sec is not None:
                measured_turns.append(
                    Turn(
                        role=track.role,
                        start_sec=track.offset_sec + int(segment["start"]) / RATE,
                        end_sec=track.offset_sec + int(segment["end"]) / RATE,
                    )
                )
        timings["vad_sec"] += time.perf_counter() - tick
        if track.role != "candidate":
            # Interviewer audio contributes timing only, never candidate features.
            del raw
            continue
        tick = time.perf_counter()
        attempt_records = []
        previous_character_count = audit_characters
        track_mode = "context_chunks" if isinstance(prepared, WaveSlices) else mode
        words, invalid_words, language = transcribe_words(
            recognizer if track_mode == "batched" else model,
            prepared,
            mask,
            track_mode == "batched",
            spec.get("batch_size", 4),
            observer,
        )
        initial_invalid_words = invalid_words
        if track_mode == "batched" and invalid_words > 0 and invalid_words >= len(words):
            # وقتی دست‌کم نیمی از زمان‌ها نامعتبرند، یک بازخوانی مستقل با پنجرهٔ محدود انجام می‌شود.
            original_records, original_character_count = attempt_records, audit_characters
            attempt_records, audit_characters = [], previous_character_count
            try:
                retry_words, retry_invalid, retry_language = transcribe_words(model, prepared, mask, False, 1, observer)
            except Exception:
                retry_words, retry_invalid, retry_language = [], invalid_words, language
            if retry_words and retry_invalid < invalid_words:
                words, invalid_words, language = retry_words, retry_invalid, retry_language
                track_mode = "context_chunks"
                recovery_diagnostics.add("batched_timestamp_fallback_selected")
            else:
                attempt_records, audit_characters = original_records, original_character_count
                recovery_diagnostics.add("batched_timestamp_fallback_unavailable")
        if audit_records is not None:
            audit_records.extend(attempt_records)
        timings["transcription_sec"] += time.perf_counter() - tick
        windows = []
        tick = time.perf_counter()
        for begin in range(0, len(raw), RATE * 5):
            end = min(begin + RATE * 5, len(raw))
            samples = raw[begin:end]
            local_mask = mask[begin // FRAME : end // FRAME]
            if len(local_mask) == 0:
                status = {
                    "quality": "low_audio_quality",
                    "snr_db": None,
                    "diagnostic": "window_too_short",
                    "quality_reasons": ["window_too_short"],
                    "snr_threshold_db": spec.get("min_snr_db", 10.0),
                }
            else:
                status = quality(samples, local_mask, spec.get("min_snr_db", 10.0))
            features = None
            if status["quality"] == "ok":
                features = extractor.measure(samples)
            windows.append(
                {
                    "start_sec": begin / RATE,
                    "end_sec": end / RATE,
                    "timeline_start_sec": (
                        track.offset_sec + begin / RATE
                        if track.offset_sec is not None and clock["continuous"]
                        else None
                    ),
                    **status,
                    "acoustics": features,
                }
            )
        timings["features_sec"] += time.perf_counter() - tick
        bad = [w for w in windows if w["quality"] != "ok"]
        metrics = quality_aware_speech(words, windows, duration)
        tracks.append(
            {
                "track_index": index,
                "duration_sec": duration,
                "language": language,
                "timeline_offset_sec": track.offset_sec,
                "presentation": clock,
                "speech": metrics,
                "invalid_word_timestamp_count": invalid_words,
                "initial_invalid_word_timestamp_count": initial_invalid_words,
                "transcription_mode": track_mode,
                "speech_diagnostic": "partial_quality_coverage" if bad else None,
                "word_timestamps": [
                    {"start_sec": a, "end_sec": b}
                    for a, b in words
                    if not any(a < w["end_sec"] and b > w["start_sec"] for w in bad)
                ],
                "windows": windows,
            }
        )
    timings["engine_total_sec"] = time.perf_counter() - start
    audio_tracks = [t for t in manifest.tracks if t.kind == "audio"]
    can_align = {t.role for t in audio_tracks} == {"candidate", "interviewer"} and all(
        t.offset_sec is not None for t in audio_tracks
    )
    turns, timing_source = manifest.turns, manifest.timing_source
    if not turns and can_align:
        turns, timing_source = measured_turns, "synchronized_vad"
    if not clocks_valid:
        turns, timing_source = [], "unavailable"
        recovery_diagnostics.add("audio_pts_discontinuity")
    diagnostics = ["missing_timeline_offset"] if any(t["timeline_offset_sec"] is None for t in tracks) else []
    if not any(t.role == "interviewer" for t in audio_tracks):
        diagnostics.append("interviewer_track_not_persisted")
    diagnostics.extend(sorted(recovery_diagnostics))
    track_modes = {t["transcription_mode"] for t in tracks}
    effective_mode = next(iter(track_modes)) if len(track_modes) == 1 else "mixed" if track_modes else mode
    timing = turn_intervals(turns, timing_source, any(t.role == "interviewer" for t in audio_tracks))
    result = {
        "version": VERSION,
        "tenant_id": str(manifest.tenant_id),
        "interview_id": str(manifest.interview_id),
        "tracks": tracks,
        "turn_taking": timing,
        "turn_taking_latency": (
            {"mean_ms": timing["mean_ms"], "variance_ms2": timing["variance_ms2"], "n_turns": len(timing["intervals"])}
            if timing["status"] == "available"
            else None
        ),
        "turn_timing_source": timing_source,
        "diagnostics": diagnostics,
        "timings": timings,
        "denoise_for_asr_only": bool(spec.get("denoise", False)),
        "transcription_mode": effective_mode,
        "attribution_method": "authenticated_separate_tracks",
        "attribution_accuracy": None,
        "attribution_diagnostic": "not_measured_against_labeled_audio",
    }
    return Result.model_validate(result).model_dump(mode="json", exclude_none=False)


def main():
    spec_path = None
    try:
        spec_path = Path(sys.argv[1])
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        audit = [] if "evaluation_hmac_key" in spec else None
        speech = [] if spec.get("verify_attribution") is True else None
        result = analyze(spec, audit_records=audit, speech_records=speech)
        spec_path.with_name("result.json").write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
        if audit is not None:
            spec_path.with_name("evaluation-audit.json").write_text(
                json.dumps(audit, allow_nan=False), encoding="utf-8"
            )
        if speech is not None:
            spec_path.with_name("speech-audit.json").write_text(json.dumps(speech, allow_nan=False), encoding="utf-8")
    except Exception as error:
        # Native library exceptions can contain paths and transcript fragments.
        if spec_path is not None:
            spec_path.with_name("error.json").write_text(
                json.dumps({"exception_class": type(error).__name__}), encoding="utf-8"
            )
        sys.exit(1)


if __name__ == "__main__":
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    main()
