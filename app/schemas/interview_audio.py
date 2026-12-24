"""خروجی قابل نمایش برای مدیر و منابع انسانی."""

from typing import Literal

from app.audio_analytics.contracts import Contract
from app.audio_analytics.results import LatencySummary, Speech, TurnTaking, Window


class AudioAnalysisUnavailable(Contract):
    status: Literal["no_recording", "finalizing", "consent_required", "not_processed"]


class InterviewAudioTrack(Contract):
    track_index: int
    duration_sec: float
    speech: Speech
    windows: list[Window]


class AudioAnalysisReady(Contract):
    status: Literal["ready"] = "ready"
    tracks: list[InterviewAudioTrack]
    turn_taking: TurnTaking
    turn_taking_latency: LatencySummary | None


InterviewAudioAnalysis = AudioAnalysisReady | AudioAnalysisUnavailable
