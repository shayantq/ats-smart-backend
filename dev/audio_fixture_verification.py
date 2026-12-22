"""Modular, explicitly labeled fixtures and time-weighted attribution evaluation."""

from collections import defaultdict
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.audio_analytics.contracts import Contract
from app.audio_analytics.results import Result


class FixtureTrack(Contract):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    role: Literal["candidate", "interviewer"]
    audio_file: str = Field(min_length=1, max_length=1024)
    duration_sec: float = Field(gt=0, le=1800)
    offset_sec: float | None = Field(default=None, ge=0)
    reference_file: str | None = Field(default=None, max_length=1024)


class SpeakerAnnotation(Contract):
    track_id: str
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    speaker: Literal["candidate", "interviewer", "silence", "overlap", "unknown"]


class FixtureBundle(Contract):
    version: Literal[1] = 1
    kind: Literal["consented_human", "synthetic"]
    reviewed: bool
    annotations_complete: bool = False
    tracks: list[FixtureTrack] = Field(min_length=1, max_length=2)
    annotations: list[SpeakerAnnotation] = Field(default_factory=list, max_length=12000)

    @model_validator(mode="after")
    def consistent(self):
        ids = {t.id: t for t in self.tracks}
        if len(ids) != len(self.tracks) or sum(t.role == "candidate" for t in self.tracks) != 1:
            raise ValueError("fixture_track_identity_invalid")
        for track in self.tracks:
            rows = [a for a in self.annotations if a.track_id == track.id]
            cursor = 0.0
            for row in rows:
                if row.start_sec < cursor or row.end_sec <= row.start_sec or row.end_sec > track.duration_sec:
                    raise ValueError("invalid_speaker_annotation")
                if self.annotations_complete and abs(row.start_sec - cursor) > 1e-6:
                    raise ValueError("incomplete_speaker_annotation")
                cursor = row.end_sec
            if self.annotations_complete and abs(cursor - track.duration_sec) > 1e-6:
                raise ValueError("incomplete_speaker_annotation")
        if any(a.track_id not in ids for a in self.annotations):
            raise ValueError("annotation_track_unknown")
        return self


def fixture_file(folder: Path, relative: str) -> Path:
    root = folder.resolve()
    value = Path(relative)
    resolved = (root / value).resolve()
    if value.is_absolute() or not resolved.is_relative_to(root) or not resolved.is_file():
        raise ValueError("fixture_file_outside_bundle_or_missing")
    return resolved


def load_fixture(path: Path) -> FixtureBundle:
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("fixture_manifest_too_large")
    fixture = FixtureBundle.model_validate_json(path.read_bytes())
    for track in fixture.tracks:
        fixture_file(path.parent, track.audio_file)
        if track.reference_file is not None:
            fixture_file(path.parent, track.reference_file)
    return fixture


def consume_observation(payload: bytes, tenant_id: UUID, interview_id: UUID) -> Result:
    """Schema/identity check only; callers still enforce current access and consent."""
    result = Result.model_validate_json(payload)
    if result.tenant_id != tenant_id or result.interview_id != interview_id:
        raise ValueError("consumer_identity_mismatch")
    return result


def attribution_metrics(fixture: FixtureBundle | None, audit: list[dict]) -> dict:
    if fixture is None or not fixture.annotations:
        return {
            "status": "UNVERIFIED_no_speaker_reference",
            "accuracy_fraction": None,
            "candidate_precision": None,
            "candidate_recall": None,
            "confusion_sec": None,
        }
    for row in audit:
        if (
            row.get("kind") not in {"track", "speech"}
            or not isinstance(row.get("track_index"), int)
            or not 0 <= row["track_index"] < len(fixture.tracks)
        ):
            raise ValueError("unexpected_speaker_audit_record")
    summaries = {r["track_index"]: r for r in audit if r.get("kind") == "track"}
    if len(summaries) != sum(r.get("kind") == "track" for r in audit):
        raise ValueError("duplicate_speaker_track_summary")
    confusion = defaultdict(float)
    excluded = unlabelled = 0.0
    total_duration = sum(t.duration_sec for t in fixture.tracks)
    for index, track in enumerate(fixture.tracks):
        summary = summaries.get(index)
        if summary is None or summary["role"] != track.role or abs(summary["duration_sec"] - track.duration_sec) > 0.05:
            raise ValueError("speaker_audit_duration_or_identity_mismatch")
        events = [(0.0, "boundary", "", 0), (track.duration_sec, "boundary", "", 0)]
        for label in fixture.annotations:
            if label.track_id == track.id:
                events.extend(
                    [(label.start_sec, "reference", label.speaker, 1), (label.end_sec, "reference", label.speaker, -1)]
                )
        for row in audit:
            if row.get("kind") != "speech" or row["track_index"] != index:
                continue
            begin, end, role = row["start_sec"], row["end_sec"], row["role"]
            if not 0 <= begin < end <= track.duration_sec or role not in {"candidate", "interviewer"}:
                raise ValueError("invalid_speaker_audit")
            events.extend([(begin, "prediction", role, 1), (end, "prediction", role, -1)])
        events.sort(key=lambda e: e[0])
        active_ref, active_pred = defaultdict(int), defaultdict(int)
        cursor = 0
        while cursor < len(events):
            stamp = events[cursor][0]
            while cursor < len(events) and events[cursor][0] == stamp:
                _, kind, role, count = events[cursor]
                if kind == "reference":
                    active_ref[role] += count
                elif kind == "prediction":
                    active_pred[role] += count
                cursor += 1
            if cursor == len(events):
                break
            duration = events[cursor][0] - stamp
            truth = next((r for r, count in active_ref.items() if count), None)
            predicted = {r for r, count in active_pred.items() if count}
            label = next(iter(predicted)) if len(predicted) == 1 else "ambiguous" if predicted else "none"
            if truth in {"unknown", "overlap"}:
                excluded += duration
            elif truth is None:
                unlabelled += duration
            else:
                confusion[f"{truth}_to_{label}"] += duration
    reference_speech = sum(v for k, v in confusion.items() if k.startswith(("candidate_to_", "interviewer_to_")))
    correct = confusion["candidate_to_candidate"] + confusion["interviewer_to_interviewer"]
    missed = confusion["candidate_to_none"] + confusion["interviewer_to_none"]
    wrong = reference_speech - correct - missed
    false_alarm = sum(v for k, v in confusion.items() if k.startswith("silence_to_") and k != "silence_to_none")
    candidate_ref = sum(v for k, v in confusion.items() if k.startswith("candidate_to_"))
    candidate_pred = sum(v for k, v in confusion.items() if k.endswith("_to_candidate"))
    accuracy = correct / reference_speech if reference_speech else None
    status = (
        "measured_reviewed_reference"
        if fixture.reviewed and fixture.kind == "consented_human"
        else "synthetic_fixture_measurement" if fixture.kind == "synthetic" else "UNVERIFIED_unreviewed_reference"
    )
    return {
        "status": status,
        "scope": "per_track_speech_time_with_explicit_silence_labels",
        "accuracy_fraction": accuracy,
        "exceeds_0_95_on_labeled_speech": accuracy > 0.95 if accuracy is not None else None,
        "reference_speech_sec": reference_speech,
        "correct_speaker_sec": correct,
        "speaker_confusion_sec": wrong,
        "missed_speech_sec": missed,
        "false_alarm_sec": false_alarm,
        "candidate_precision": confusion["candidate_to_candidate"] / candidate_pred if candidate_pred else None,
        "candidate_recall": confusion["candidate_to_candidate"] / candidate_ref if candidate_ref else None,
        "unknown_or_overlap_sec": excluded,
        "unlabelled_sec": unlabelled,
        "labelled_timeline_coverage_fraction": (total_duration - unlabelled) / total_duration,
        "annotations_complete": fixture.annotations_complete,
        "two_track_fixture": {t.role for t in fixture.tracks} == {"candidate", "interviewer"},
        "scorable_timeline_coverage_fraction": (total_duration - unlabelled - excluded) / total_duration,
        "confusion_sec": dict(confusion),
        "limitation": "track_attribution_does_not_identify_a_person_or_establish_room_wide_DER",
    }
