"""قرارداد ورودی افزونه و دادهٔ استخراج‌شده از سند."""

import re
import unicodedata
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.schemas.linkedin import clean, profile_url, AuthorizedFields, LinkedInProfile
from app.schemas.resume_parsing import EducationEntry, WorkExperienceEntry


def normalized(value: str) -> str:
    result = clean(value, 500)
    if not result:
        raise ValueError("متن نامعتبر است")
    return result


Text = Annotated[str, Field(max_length=500), AfterValidator(normalized)]
Skill = Annotated[str, Field(max_length=100), AfterValidator(normalized)]
EntryText = Annotated[str, Field(max_length=300), AfterValidator(normalized)]


def telephone(raw: str) -> str:
    number = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in raw)
    number = re.sub(r"[\s().-]", "", number)
    if not re.fullmatch(r"\+?[0-9]{7,15}", number):
        raise ValueError("تلفن نامعتبر است")
    return number


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @model_validator(mode="after")
    def not_empty(self):
        if not any(getattr(self, key) for key in type(self).model_fields):
            raise ValueError("داده‌ای دریافت نشد")
        return self


class Employment(Strict):
    company: EntryText | None = None
    job_title: EntryText | None = None
    duration: EntryText | None = None


class Study(Strict):
    university: EntryText | None = None
    degree: EntryText | None = None


class ProfileInput(Strict):
    full_name: Text | None = Field(default=None, max_length=201)
    first_name: Skill | None = None
    last_name: Skill | None = None
    headline: Text | None = None
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=40)
    linkedin_url: str | None = Field(default=None, max_length=2048)
    skills: list[Skill] | None = Field(default=None, max_length=200)
    experience: list[Employment] | None = Field(default=None, max_length=100)
    education: list[Study] | None = Field(default=None, max_length=60)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value):
        return telephone(value) if value is not None else None

    @field_validator("linkedin_url")
    @classmethod
    def validate_url(cls, value):
        if value is None:
            return None
        result = profile_url(value if "://" in value else "https://" + value)
        if not result:
            raise ValueError("پیوند پروفایل نامعتبر است")
        return result

    def extended(self):
        return AuthorizedFields(
            headline=self.headline,
            skills=self.skills,
            linkedin_url=self.linkedin_url,
            experience=(
                [WorkExperienceEntry(**x.model_dump()) for x in self.experience]
                if self.experience is not None
                else None
            ),
            education=(
                [EducationEntry(**x.model_dump()) for x in self.education] if self.education is not None else None
            ),
        )


class Submission(Strict):
    pool_id: UUID
    profile: ProfileInput


class ImportedProfile(LinkedInProfile):
    phone: str | None = None
    extraction: dict[str, str | int]
    recognized_skills: list[str]
