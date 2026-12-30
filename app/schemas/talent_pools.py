"""قرارداد ورودی و خروجی مدیریت استخر استعداد."""

from datetime import datetime
from typing import Annotated, Generic, Literal, Self, TypeVar
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.core.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE

BULK_LIMIT = 200
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160, pattern=r"^[^\x00]+$")]
Source = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\x00]+$")]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000, pattern=r"^[^\x00]*$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PoolCreate(Input):
    name: Name
    description: Description | None = None


class PoolPatch(Input):
    name: Name | None = None
    description: Description | None = None

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        if not self.model_fields_set or ("name" in self.model_fields_set and self.name is None):
            raise ValueError("حداقل یک تغییر معتبر لازم است.")
        return self


class MemberAdd(Input):
    candidate_id: UUID
    application_id: UUID
    source: Source = "manual"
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
            raise ValueError("پایان رضایت باید بعد از آغاز آن باشد.")
        return self


def unique_ids(ids: list[UUID]) -> list[UUID]:
    if len(set(ids)) != len(ids):
        raise ValueError("شناسهٔ کارجو تکراری است.")
    return ids


class BulkAdd(Input):
    operation: Literal["add"]
    members: list[MemberAdd] = Field(min_length=1, max_length=BULK_LIMIT)

    @property
    def candidate_ids(self) -> list[UUID]:
        return [m.candidate_id for m in self.members]

    @model_validator(mode="after")
    def distinct(self) -> Self:
        unique_ids(self.candidate_ids)
        return self


class Selection(Input):
    candidate_ids: list[UUID] = Field(min_length=1, max_length=BULK_LIMIT)
    membership_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=BULK_LIMIT)

    @model_validator(mode="after")
    def distinct(self) -> Self:
        unique_ids(self.candidate_ids)
        return self


class BulkRemove(Selection):
    operation: Literal["remove"]


class BulkMove(Selection):
    operation: Literal["move"]
    destination_pool_id: UUID


class ChangeResult(BaseModel):
    operation: Literal["add", "remove", "move"]
    affected: int
    operation_id: UUID


class Filters(Input):
    limit: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)
    cursor: str | None = Field(default=None, min_length=1, max_length=320)
    direction: Literal["next", "prev"] = "next"
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.since and self.until and self.since >= self.until:
            raise ValueError("بازهٔ زمانی نامعتبر است.")
        if self.direction == "prev" and not self.cursor:
            raise ValueError("نشانگر صفحهٔ قبل لازم است.")
        return self


class PoolFilters(Filters):
    name: Name | None = None
    status: Literal["active", "archived", "all"] = "active"


class MemberFilters(Filters):
    candidate_id: UUID | None = None
    application_id: UUID | None = None
    added_by: UUID | None = None
    source: Source | None = None
    consent: Literal["valid", "pending", "expired", "all"] = "all"


class PoolView(BaseModel):
    member_count: int = 0
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    description: str | None
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None


class MemberView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    pool_id: UUID
    candidate_id: UUID
    application_id: UUID
    source: str
    added_by: UUID
    added_at: datetime
    consent_state: str
    consent_granted_at: datetime | None
    consent_expires_at: datetime | None
    consent_version: str | None


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    model_config = ConfigDict(from_attributes=True)
    items: list[T]
    next_cursor: str | None
    previous_cursor: str | None
    has_next: bool
    has_previous: bool


class DirectoryQuery(Input):
    applicants: bool = False
    search: str = Field(default="", max_length=120)
    limit: int = Field(default=80, ge=1, le=MAX_PAGE_SIZE)
    cursor: str | None = Field(default=None, max_length=400)
    tag: UUID | None = None
    source: Source | None = None
    job: UUID | None = None
    minimum: int | None = Field(default=None, ge=0, le=100)
    maximum: int | None = Field(default=None, ge=0, le=100)
    consent: Literal["all", "valid", "pending"] = "all"
    sort: Literal["newest", "oldest", "highest", "lowest"] = "newest"

    @model_validator(mode="after")
    def valid_range(self) -> Self:
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("بازهٔ امتیاز معتبر نیست.")
        return self


class DirectoryRow(BaseModel):
    id: UUID
    candidate_id: UUID | None
    application_id: UUID | None
    name: str | None
    source: str
    job: str | None
    score: int | None
    consent_state: str
    consent_expires_at: datetime | None
    added_at: datetime
    tags: list[str]


class DirectoryPage(BaseModel):
    items: list[DirectoryRow]
    next_cursor: str | None
