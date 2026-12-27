"""ورودی و خروجی یادداشت‌ها، منشن‌ها و برچسب‌های داخلی."""

from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, StringConstraints, model_validator

from app.schemas.talent_pools import Description, Filters, Input

Content = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000, pattern=r"^[^\x00]+$")]
TagName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00]+$")]
Mentions = Annotated[list[UUID], Field(max_length=30)]


class NoteInput(Input):
    @model_validator(mode="after")
    def check_note(self) -> Self:
        fields = self.model_fields_set - {"expected_updated_at"}
        if not fields or any(getattr(self, k) is None for k in fields):
            raise ValueError("اطلاعات یادداشت کامل نیست.")
        ids = getattr(self, "mentions", None) or []
        if len(set(ids)) != len(ids):
            raise ValueError("هر همکار را فقط یک بار انتخاب کنید.")
        if getattr(self, "is_private", False) and ids:
            raise ValueError("یادداشت خصوصی نمی‌تواند منشن داشته باشد.")
        return self


class NoteCreate(NoteInput):
    application_id: UUID
    content: Content
    is_private: StrictBool = True
    mentions: Mentions = Field(default_factory=list)


class NotePatch(NoteInput):
    content: Content | None = None
    is_private: StrictBool | None = None
    mentions: Mentions | None = None
    expected_updated_at: AwareDatetime | None = None


class NoteView(BaseModel):
    id: UUID
    application_id: UUID
    candidate_id: UUID
    author_id: UUID
    content: str
    is_private: bool
    mentions: list[UUID]
    created_at: datetime
    updated_at: datetime


class NoteFilters(Filters):
    author_id: UUID | None = None
    is_private: bool | None = None
    mentioned_me: bool = False


class TagCreate(Input):
    name: TagName
    description: Description | None = None


class TagPatch(Input):
    name: TagName | None = None
    description: Description | None = None

    @model_validator(mode="after")
    def check_patch(self) -> Self:
        if not self.model_fields_set or ("name" in self.model_fields_set and self.name is None):
            raise ValueError("تغییر معتبر لازم است.")
        return self


class TagView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    description: str | None
    created_by: UUID
    created_at: datetime


class TagFilters(Filters):
    name: TagName | None = None
    created_by: UUID | None = None


class AssignTag(Input):
    tag_id: UUID
    application_id: UUID


class LinkFilters(Filters):
    candidate_id: UUID | None = None
    added_by: UUID | None = None


class LinkView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    candidate_id: UUID
    application_id: UUID
    tag_id: UUID
    added_by: UUID
    created_at: datetime
