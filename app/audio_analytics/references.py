"""مرجع نتیجهٔ منتشرشده، محدود به همان ضبط و سازمان."""

from datetime import datetime, timezone
import hashlib
from uuid import UUID

from pydantic import Field

from .contracts import Contract


def recording_digest(reference: str, accepted_at: datetime) -> str:
    timestamp = accepted_at.astimezone(timezone.utc).isoformat()
    return hashlib.sha256(f"{reference}\0{timestamp}".encode()).hexdigest()


def result_index_key(tenant_id: UUID, interview_id: UUID, digest: str) -> str:
    return f"audio-analytics:latest:{tenant_id.hex}:{interview_id.hex}:{digest}"


class PublishedObservation(Contract):
    tenant_id: UUID
    interview_id: UUID
    recording_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    result_ref: str = Field(min_length=1, max_length=1024)
    job_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    algorithm_version: str = Field(pattern=r"^audio-descriptive-v\d+$", max_length=40)
