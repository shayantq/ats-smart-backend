"""قرارداد تصمیم انسانی و شواهد پیشنهاد استخر استعداد."""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    computed_field,
    model_validator,
)

from app.core.state_machine import ApplicationStatus
from app.schemas.talent_pools import Filters, Input


class ThresholdInput(Input):
    threshold: Annotated[StrictInt, Field(ge=0, le=100)] | None


class ThresholdView(BaseModel):
    threshold: int | None
    comparison: Literal["gt"] = "gt"
    stage_only: bool


class RecommendationFilters(Filters):
    status: Literal["pending", "dismissed", "added", "all"] = "pending"
    application_id: UUID | None = None
    candidate_id: UUID | None = None


class Enrollment(Input):
    pool_id: UUID
    consent_granted_at: AwareDatetime | None = None
    consent_expires_at: AwareDatetime | None = None
    consent_version: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00]+$")]
        | None
    ) = None

    @model_validator(mode="after")
    def check_consent(self) -> Self:
        if not any((self.consent_granted_at, self.consent_expires_at, self.consent_version)):
            return self
        if (
            not self.consent_granted_at
            or not self.consent_expires_at
            or not self.consent_version
            or self.consent_granted_at >= self.consent_expires_at
        ):
            raise ValueError("بازهٔ رضایت نامعتبر است.")
        return self


def reasons(previous: str, score: int | None, threshold: int | None) -> list[str]:
    matched = []
    if previous == ApplicationStatus.TECHNICAL_INTERVIEW.value:
        matched.append("technical_interview")
    if previous == ApplicationStatus.HR_INTERVIEW.value:
        matched.append("hr_interview")
    if score is not None and threshold is not None and 0 <= threshold < score <= 100:
        matched.append("above_threshold")
    return matched


class RecommendationView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID = Field(description="شناسهٔ همان رویداد رد در تاریخچهٔ درخواست")
    application_id: UUID
    candidate_id: UUID
    previous_status: str
    new_status: Literal["Rejected"] = "Rejected"
    score_snapshot: int | None
    threshold_snapshot: int | None
    status: Literal["pending", "dismissed", "added"]
    created_at: datetime
    resolved_by: UUID | None
    resolved_at: datetime | None
    membership_id: UUID | None

    @computed_field
    @property
    def eligibility_reasons(self) -> list[str]:
        return reasons(self.previous_status, self.score_snapshot, self.threshold_snapshot)
