"""نمای عمومی گزارش؛ ارجاع به شواهد فقط در محدوده همین گزارش معتبر است."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError

from app.interview_analytics.report import REGISTRY, VERSION

Code = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")]
Score = Annotated[float, Field(ge=0, le=100)]
Text = Annotated[str, Field(pattern=r"^[^/\\:<>]+$", max_length=4096)]


class AnalyticsState(BaseModel):
    interview_id: UUID
    status: Literal["pending", "processing", "failed", "unavailable"]


class Interval(BaseModel):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)


class Segment(Interval):
    audio_id: int | None
    video_id: int | None
    pause_ids: list[int]
    gaps: list[Literal["audio", "video"]]


class Window(Interval):
    segments: list[Segment]


class Presentation(BaseModel):
    first_pts: int
    time_base_num: int = Field(gt=0)
    time_base_den: int = Field(gt=0)
    file_start_us: int | None
    pts: int | None = None
    media_ms: float | None = None
    seek_ms: float | None = None


class Source(BaseModel):
    presentation: Presentation | None = None
    track_index: int | None = None
    segment_index: int | None = None
    timestamp_ms: float | None = None
    start_sec: float | None = None
    end_sec: float | None = None
    uncertainty_ms: float | None = None


class Evidence(Interval):
    id: int
    kind: Literal["audio", "video", "pause"]
    source: Source
    quality: Code | None = None
    snr_db: float | None = None
    rms_dbfs: float | None = None
    confidence: Score | None = None
    face_status: Code | None = None
    issues: list[Code] = Field(default_factory=list)
    supported: bool | None = None


class Tag(Interval):
    code: Code
    category: Code
    modality: Literal["audio", "video", "multimodal"]
    rule_version: Code
    label: Text
    evidence_ids: list[int] = Field(min_length=1)
    recording_ref: Code
    change_at_ms: int | None = None
    delta_db: float | None = None


class Summary(BaseModel):
    language: Literal["fa", "en"]
    text: Text
    duration_ms: int
    usable_ms: dict[Literal["audio", "video"], int]
    recording_ref: Code


class Confidence(BaseModel):
    audio: Score | None
    video: Score | None
    overall: Score | None
    source_video: Score | None = None


class Track(BaseModel):
    track_index: int
    duration_sec: float | None = None
    coverage_fraction: float | None = None
    recording_wpm: float | None = None
    wpm_good_quality_windows: float | None = None


class Modules(BaseModel):
    audio_tracks: list[Track]
    video_modules: dict[Literal["upper_body", "facial_movement", "head_pose", "gaze_proxy"], Score | None]


class PlaybackPart(BaseModel):
    has_audio: bool = False
    index: int
    identity: Code
    size: int
    duration_ms: float
    anchors: list[tuple[float, float]]
    ranges: list[tuple[float, float]]


class CompletedAnalytics(BaseModel):
    interview_id: UUID
    status: Literal["completed"]
    completed_at: datetime
    analysis_version: Code
    tags: list[Tag]
    evidence: list[Evidence]
    summary: Summary
    timeline: list[Window]
    quality_confidence: Confidence
    module_quality: Modules
    synchronization: Literal["synchronized", "unavailable"]
    limitations: list[Code]
    playback_verified: bool
    playback_parts: list[PlaybackPart] = Field(default_factory=list)


AnalyticsResponse = CompletedAnalytics | AnalyticsState


def public_report(report, row=None):
    if report.status != "completed":
        return AnalyticsState(interview_id=report.interview_id, status=report.status)
    try:
        if report.analysis_version != VERSION:
            raise ValueError
        modules = report.module_quality
        sync = modules.get("synchronization") or {}
        verified = (
            sync.get("status") == "synchronized"
            and not sync.get("reason")
            and report.summary.get("synchronization") == "synchronized"
        )
        # حذف رونوشت اندازه گیری ها از برچسب ها و نگهداری یک نسخه از هر شاهد
        evidence = [r for r in report.evidence if r.get("start_ms") is not None and r.get("end_ms") is not None]
        ids = {r["id"] for r in evidence}
        tags = []
        for tag in report.tags:
            rule = REGISTRY[tag["code"]]
            if rule.modality == "multimodal" and not verified:
                raise ValueError
            refs = [e["id"] for e in tag["evidence"]]
            if (
                not ids.issuperset(refs)
                or tag["recording_ref"] != report.summary["recording_ref"]
                or tag["modality"] != rule.modality
                or not 0 <= tag["start_ms"] < tag["end_ms"] <= report.summary["duration_ms"]
            ):
                raise ValueError
            tags.append({**tag, "evidence_ids": refs})
        from app.interview_analytics.playback import resolve

        parts = resolve(report, row) if verified and row is not None else []
        return CompletedAnalytics(
            interview_id=report.interview_id,
            status="completed",
            completed_at=report.completed_at,
            analysis_version=report.analysis_version,
            tags=tags,
            evidence=evidence,
            summary=report.summary,
            timeline=report.timeline,
            quality_confidence=report.quality_confidence,
            module_quality=modules,
            synchronization="synchronized" if verified else "unavailable",
            limitations=modules["limitations"],
            playback_verified=bool(parts),
            playback_parts=parts,
        )
    except (KeyError, TypeError, ValueError, AttributeError, ValidationError):
        return AnalyticsState(interview_id=report.interview_id, status="unavailable")
