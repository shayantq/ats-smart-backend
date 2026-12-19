"""قرارداد اتاق داخلی و رضایت داوطلب."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

CONSENT_VERSION = "interview-recording-ai-v1"


class InterviewConsent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recording: StrictBool
    ai_analysis: StrictBool
    version: Literal["interview-recording-ai-v1"]


class RoomState(BaseModel):
    interview_id: uuid.UUID
    role: Literal["candidate", "interviewer"]
    media_status: str
    can_join: bool
    consent_version: str = CONSENT_VERSION
    consent_status: Literal["pending", "accepted", "declined", "withdrawn"]
    consent_accepted_at: datetime | None = None
    recording_status: Literal["idle", "starting", "recording", "stopping", "finalizing", "ready", "unavailable"]
    participants: list[Literal["candidate", "interviewer"]] = Field(default_factory=list)


class RoomJoinResponse(BaseModel):
    server_url: str
    token: str
    room_id: str
    state: RoomState


class MyInterviewRoom(BaseModel):
    interview_id: uuid.UUID
    scheduled_at: datetime | None
    job_title: str
    room_link: str
    media_status: str


class RoomSocketAuthentication(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access_token: str = Field(min_length=1, max_length=8192)
    room_token: str = Field(min_length=1, max_length=8192)
