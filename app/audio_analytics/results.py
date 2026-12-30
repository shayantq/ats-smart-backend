"""Strict, finite, text-free JSON result schema in physical units."""

from typing import Literal
from uuid import UUID
import math
from statistics import mean, pvariance

from pydantic import ConfigDict, Field, model_validator

from .contracts import Contract, MAX_AUDIO_SECONDS


class Acoustics(Contract):
    f0_mean_hz: float | None = Field(default=None, gt=0)
    f0_std_hz: float | None = Field(default=None, ge=0)
    voiced_frame_fraction: float = Field(ge=0, le=1)
    jitter_local_ratio: float | None = Field(default=None, ge=0)
    shimmer_local_ratio: float | None = Field(default=None, ge=0)
    mfcc_mean: list[float] = Field(min_length=13, max_length=13)
    mfcc_variance: list[float] = Field(min_length=13, max_length=13)
    limitations: list[str]


class Window(Contract):
    model_config = ConfigDict(
        json_schema_extra={
            "allOf": [
                {
                    "if": {"properties": {"quality": {"const": "low_audio_quality"}}},
                    "then": {"properties": {"acoustics": {"type": "null"}}},
                }
            ]
        }
    )
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    timeline_start_sec: float | None = Field(default=None, ge=0)
    quality: Literal["ok", "low_audio_quality"]
    snr_db: float | None
    snr_method: Literal["speech_nonspeech_power_estimate", "nonzero_nonspeech_power_estimate"] = (
        "speech_nonspeech_power_estimate"
    )
    rms_dbfs: float | None = None
    clipped_fraction: float | None = Field(default=None, ge=0, le=1)
    diagnostic: str | None
    quality_reasons: list[str] = Field(default_factory=list)
    snr_threshold_db: float = Field(default=10.0, ge=0, le=40)
    speech_frames: int = Field(default=0, ge=0)
    noise_frames: int = Field(default=0, ge=0)
    noise_reference_frames: int = Field(default=0, ge=0)
    noise_floor_dbfs: float | None = None
    speech_plus_noise_dbfs: float | None = None
    acoustics: Acoustics | None

    @model_validator(mode="after")
    def gated(self):
        if self.end_sec <= self.start_sec or self.end_sec - self.start_sec > 5.000001:
            raise ValueError("invalid_window")
        if self.quality == "low_audio_quality" and self.acoustics is not None:
            raise ValueError("quality_gate_violated")
        if self.noise_reference_frames > self.noise_frames:
            raise ValueError("invalid_noise_reference_count")
        if self.snr_method == "nonzero_nonspeech_power_estimate":
            if self.noise_reference_frames < 10:
                raise ValueError("insufficient_nonsilent_noise_reference")
            if self.quality == "ok" and (self.snr_db is None or self.snr_db < self.snr_threshold_db):
                raise ValueError("quality_gate_violated")
        return self


class Pause(Contract):
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    pause_sec: float = Field(gt=0)


class Speech(Contract):
    word_count: int = Field(ge=0)
    recording_wpm: float | None = Field(default=None, ge=0)
    duration_sec: float = Field(gt=0, le=MAX_AUDIO_SECONDS)
    long_pauses: list[Pause]
    pause_mean_sec: float | None = Field(default=None, ge=0)
    pause_variance_sec2: float | None = Field(default=None, ge=0)
    analyzed_duration_sec: float = Field(ge=0)
    coverage_fraction: float = Field(ge=0, le=1)
    wpm_good_quality_windows: float | None = Field(default=None, ge=0)


class WordTime(Contract):
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)


class Presentation(Contract):
    first_pts: int
    time_base_num: int = Field(gt=0)
    time_base_den: int = Field(gt=0)
    sample_rate: int = Field(gt=0)
    sample_count: int = Field(gt=0)
    continuous: bool
    file_start_us: int | None


class TrackResult(Contract):
    presentation: Presentation | None = None
    track_index: int = Field(ge=0)
    duration_sec: float = Field(gt=0, le=MAX_AUDIO_SECONDS)
    language: str
    timeline_offset_sec: float | None = Field(default=None, ge=0)
    speech: Speech
    speech_diagnostic: str | None
    invalid_word_timestamp_count: int = Field(ge=0)
    initial_invalid_word_timestamp_count: int | None = Field(default=None, ge=0)
    transcription_mode: Literal["batched", "context_chunks"] | None = None
    word_timestamps: list[WordTime]
    windows: list[Window] = Field(min_length=1, max_length=MAX_AUDIO_SECONDS // 5)


class Gap(Contract):
    start_sec: float = Field(ge=0)
    gap_ms: float
    overlap: bool

    @model_validator(mode="after")
    def consistent(self):
        if self.overlap != (self.gap_ms < 0):
            raise ValueError("inconsistent_overlap_flag")
        return self


class TurnTaking(Contract):
    model_config = ConfigDict(
        json_schema_extra={
            "allOf": [
                {
                    "if": {"properties": {"status": {"const": "available"}}},
                    "then": {
                        "properties": {
                            "mean_ms": {"type": "number"},
                            "variance_ms2": {"type": "number"},
                            "intervals": {"minItems": 1},
                        }
                    },
                    "else": {
                        "properties": {
                            "mean_ms": {"type": "null"},
                            "variance_ms2": {"type": "null"},
                            "intervals": {"maxItems": 0},
                        }
                    },
                }
            ]
        }
    )
    status: Literal[
        "available",
        "missing_interviewer_track",
        "no_interviewer_speech",
        "missing_synchronized_turns",
        "no_speaker_transition",
    ]
    intervals: list[Gap]
    mean_ms: float | None
    variance_ms2: float | None = Field(default=None, ge=0)
    diagnostics: list[str]

    @model_validator(mode="after")
    def consistent(self):
        if self.status == "available":
            if not self.intervals or self.mean_ms is None or self.variance_ms2 is None:
                raise ValueError("missing_turn_measurements")
            values = [g.gap_ms for g in self.intervals]
            if not math.isclose(self.mean_ms, mean(values), rel_tol=1e-12, abs_tol=1e-6) or not math.isclose(
                self.variance_ms2, pvariance(values), rel_tol=1e-12, abs_tol=1e-6
            ):
                raise ValueError("inconsistent_turn_aggregates")
        elif self.intervals or self.mean_ms is not None or self.variance_ms2 is not None:
            raise ValueError("unavailable_turn_measurements")
        return self


class LatencySummary(Contract):
    mean_ms: float
    variance_ms2: float = Field(ge=0)
    n_turns: int = Field(ge=1)


class Result(Contract):
    model_config = ConfigDict(
        json_schema_extra={
            "allOf": [
                {
                    "if": {"properties": {"turn_taking": {"properties": {"status": {"const": "available"}}}}},
                    "then": {"properties": {"turn_taking_latency": {"type": "object"}}},
                    "else": {"properties": {"turn_taking_latency": {"type": "null"}}},
                }
            ]
        }
    )
    version: Literal["audio-descriptive-v6", "audio-descriptive-v7"]
    tenant_id: UUID
    interview_id: UUID
    tracks: list[TrackResult] = Field(min_length=1, max_length=32)
    turn_taking: TurnTaking
    turn_taking_latency: LatencySummary | None
    turn_timing_source: Literal["unavailable", "synchronized_vad", "reviewed"]
    diagnostics: list[str]
    timings: dict[str, float]
    denoise_for_asr_only: bool
    transcription_mode: Literal["batched", "context_chunks", "mixed"]
    attribution_method: Literal["authenticated_separate_tracks"]
    attribution_accuracy: None = None
    attribution_diagnostic: Literal["not_measured_against_labeled_audio"]
    asr_model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    job_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    runtime_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def latency_contract(self):
        summary = self.turn_taking_latency
        if self.turn_taking.status == "available":
            if summary is None or (
                summary.mean_ms != self.turn_taking.mean_ms
                or summary.variance_ms2 != self.turn_taking.variance_ms2
                or summary.n_turns != len(self.turn_taking.intervals)
            ):
                raise ValueError("inconsistent_turn_latency_summary")
        elif summary is not None:
            raise ValueError("missing_track_latency_must_be_null")
        return self
