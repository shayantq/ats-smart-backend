"""Validated, text-free recording and measurement contracts."""

import math
from statistics import mean, pvariance
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .timing import Synchronization

VERSION = "audio-descriptive-v7"
MAX_AUDIO_SECONDS = 7200


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Turn(Contract):
    role: Literal["candidate", "interviewer"]
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)

    @model_validator(mode="after")
    def ordered(self):
        if self.end_sec <= self.start_sec:
            raise ValueError("invalid_interval")
        return self


class Track(Contract):
    kind: Literal["audio", "video"]
    key: str = Field(min_length=1, max_length=1024)
    bytes: int = Field(gt=0, le=2147483648)
    role: Literal["candidate", "interviewer"] = "candidate"
    offset_sec: float | None = Field(default=None, ge=0)
    channel: int = Field(default=0, ge=0, le=7)


class Manifest(Contract):
    version: Literal[1, 2]
    tenant_id: UUID
    interview_id: UUID
    consent_version: str
    consent_accepted_at: str
    tracks: list[Track] = Field(min_length=1, max_length=32)
    turns: list[Turn] = Field(default_factory=list, max_length=20000)
    timing_source: Literal["unavailable", "synchronized_vad", "reviewed"] = "unavailable"
    synchronization: Synchronization | None = None

    @model_validator(mode="after")
    def supported(self):
        sync = self.synchronization
        if sync is not None:
            if self.version != 2 or len(sync.segments) != len(self.tracks):
                raise ValueError("invalid_segment_binding")
            for i, track in enumerate(self.tracks):
                ns = sync.offset_ns(i)
                if track.offset_sec != (None if ns is None else ns / 1_000_000_000):
                    raise ValueError("inconsistent_track_offset")
        video_only = (
            self.version == 2
            and sync is not None
            and sync.origin_ns is not None
            and all(t.role == "candidate" and t.kind == "video" for t in self.tracks)
        )
        if not video_only and not any(t.role == "candidate" and t.kind == "audio" for t in self.tracks):
            raise ValueError("missing_candidate_audio")
        if self.version == 1 and (
            self.turns
            or self.timing_source != "unavailable"
            or any(t.role != "candidate" or t.offset_sec is not None for t in self.tracks)
        ):
            raise ValueError("invalid_legacy_timing")
        if len({t.key for t in self.tracks}) != len(self.tracks):
            raise ValueError("duplicate_track")
        if self.timing_source != "unavailable" and (
            not self.turns or any(t.offset_sec is None for t in self.tracks if t.kind == "audio")
        ):
            raise ValueError("missing_timeline_offset")
        return self


def turn_intervals(turns: list[Turn], timing_source: str, interviewer_track_present: bool | None = None) -> dict:
    """Measure speaker transitions; a turn does not identify a question."""
    diagnostics = []
    if not any(t.role == "interviewer" for t in turns):
        diagnostics.append(
            "missing_synchronized_turns"
            if interviewer_track_present and timing_source == "unavailable"
            else "no_interviewer_speech" if interviewer_track_present else "missing_interviewer_track"
        )
    if timing_source == "unavailable" and "missing_synchronized_turns" not in diagnostics:
        diagnostics.append("missing_synchronized_turns")
    if diagnostics:
        return {
            "status": diagnostics[0],
            "intervals": [],
            "mean_ms": None,
            "variance_ms2": None,
            "diagnostics": diagnostics,
        }
    ordered = sorted(turns, key=lambda t: (t.start_sec, t.end_sec, t.role))
    merged: list[Turn] = []
    for turn in ordered:
        if merged and turn.role == merged[-1].role:
            merged[-1] = Turn(
                role=turn.role, start_sec=merged[-1].start_sec, end_sec=max(merged[-1].end_sec, turn.end_sec)
            )
        else:
            merged.append(turn)
    gaps = []
    for previous, current in zip(merged, merged[1:]):
        if previous.role == "interviewer" and current.role == "candidate":
            delta = (current.start_sec - previous.end_sec) * 1000
            gaps.append({"start_sec": current.start_sec, "gap_ms": delta, "overlap": delta < 0})
    values = [g["gap_ms"] for g in gaps]
    return {
        "status": "available" if values else "no_speaker_transition",
        "intervals": gaps,
        "mean_ms": mean(values) if values else None,
        "variance_ms2": pvariance(values) if values else None,
        "diagnostics": [] if values else ["no_speaker_transition"],
    }


def word_metrics(words: list[tuple[float, float]], duration_sec: float, pause_sec: float = 2.0) -> dict:
    if not math.isfinite(duration_sec) or duration_sec <= 0 or not math.isfinite(pause_sec) or pause_sec <= 0:
        raise ValueError("invalid_duration")
    ordered = sorted(words)
    merged = []
    for start, end in ordered:
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= duration_sec):
            raise ValueError("invalid_word_timestamp")
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    pauses = [
        {"start_sec": left[1], "end_sec": right[0], "pause_sec": right[0] - left[1]}
        for left, right in zip(merged, merged[1:])
        if right[0] - left[1] >= pause_sec
    ]
    return {
        "word_count": len(words),
        "recording_wpm": 60 * len(words) / duration_sec,
        "duration_sec": duration_sec,
        "long_pauses": pauses,
        "pause_mean_sec": mean([p["pause_sec"] for p in pauses]) if pauses else None,
        "pause_variance_sec2": pvariance([p["pause_sec"] for p in pauses]) if pauses else None,
    }


def quality_aware_speech(words: list[tuple[float, float]], windows: list[dict], duration_sec: float) -> dict:
    bad = [w for w in windows if w["quality"] != "ok"]
    usable = [(a, b) for a, b in words if not any(a < w["end_sec"] and b > w["start_sec"] for w in bad)]
    analyzed = sum(w["end_sec"] - w["start_sec"] for w in windows if w["quality"] == "ok")
    metrics = word_metrics(usable, duration_sec)
    metrics["long_pauses"] = [
        p
        for p in metrics["long_pauses"]
        if not any(p["start_sec"] < w["end_sec"] and p["end_sec"] > w["start_sec"] for w in bad)
    ]
    pauses = [p["pause_sec"] for p in metrics["long_pauses"]]
    metrics["pause_mean_sec"] = mean(pauses) if pauses else None
    metrics["pause_variance_sec2"] = pvariance(pauses) if pauses else None
    metrics["recording_wpm"] = metrics["recording_wpm"] if not bad else None
    metrics.update(
        analyzed_duration_sec=analyzed,
        coverage_fraction=analyzed / duration_sec,
        wpm_good_quality_windows=60 * len(usable) / analyzed if analyzed > 0 else None,
    )
    return metrics
