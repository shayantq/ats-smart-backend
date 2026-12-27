"""نگاشت دادهٔ مجاز به نمای موقت پروفایل، بدون ایجاد حساب یا درخواست استخدام."""

import re
import unicodedata
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit, unquote, quote

from pydantic import BaseModel, ConfigDict, EmailStr, ValidationError

from app.core.sanitize import strip_html_tags
from app.schemas.candidates import CandidateProfileUpdateRequest
from app.schemas.resume_parsing import EducationEntry, ParsedResumeData, PersonalInfo, WorkExperienceEntry


class LinkedInProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["linkedin"] = "linkedin"
    retrieved_at: datetime
    first_name: str | None = None
    last_name: str | None = None
    name: str | None = None
    email: EmailStr | None = None
    email_verified: bool | None = None
    headline: str | None = None
    linkedin_url: str | None = None
    experience: list[WorkExperienceEntry] | None = None
    education: list[EducationEntry] | None = None
    skills: list[str] | None = None
    provenance: dict[str, str]
    restricted: list[str]
    invalid: list[str]

    def candidate_fields(self) -> CandidateProfileUpdateRequest:
        return CandidateProfileUpdateRequest(
            **{k: v for k, v in self.model_dump(include={"first_name", "last_name", "skills"}).items() if v is not None}
        )

    def resume_fields(self) -> ParsedResumeData:
        result = ParsedResumeData(personal_info=PersonalInfo(name=self.name, email=self.email))
        if self.experience is not None:
            result.work_experience = self.experience
        if self.education is not None:
            result.education = self.education
        return result


class AuthorizedFields(BaseModel):
    """قرارداد داخلی برای داده‌هایی که مجوزشان پیش از نگاشت بررسی شده است."""

    model_config = ConfigDict(extra="forbid")
    headline: str | None = None
    linkedin_url: str | None = None
    skills: list[str] | None = None
    experience: list[WorkExperienceEntry] | None = None
    education: list[EducationEntry] | None = None


def clean(value: object, limit: int = 100) -> str | None:
    if not isinstance(value, str):
        return None
    s = " ".join(strip_html_tags(unicodedata.normalize("NFC", value)).split())
    if not s or len(s) > limit or re.search(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", s):
        return None
    return s


def profile_url(value: str) -> str | None:
    try:
        url = urlsplit(value.strip())
        if url.scheme not in ("http", "https") or not re.fullmatch(
            r"(?:(?:www|[a-z]{2})\.)?linkedin\.com", url.netloc.lower()
        ):
            return None
        path = unquote(url.path, errors="strict")
        match = re.fullmatch(r"/in/([\w-]{1,200})/?", path)
        return "https://www.linkedin.com/in/" + quote(match[1]) if match else None
    except ValueError:
        return None


def map_userinfo(data: dict, scopes: set[str]) -> LinkedInProfile:
    values = {}
    provenance = {}
    restricted = list(AuthorizedFields.model_fields)
    invalid = []
    for field, claim in (
        ("name", "name"),
        ("first_name", "given_name"),
        ("last_name", "family_name"),
        ("email", "email"),
        ("email_verified", "email_verified"),
    ):
        required = "email" if field.startswith("email") else "profile"
        if required not in scopes:
            restricted.append(field)
            continue
        raw = data.get(claim)
        if raw is None:
            continue
        if field == "email_verified":
            value = raw if type(raw) is bool and values.get("email") else None
        elif field == "email":
            try:
                value = (
                    PersonalEmail(value=raw.strip()).value
                    if isinstance(raw, str) and not re.search(r"[<>\s]", raw.strip())
                    else None
                )
            except ValidationError:
                value = None
        else:
            value = clean(raw, 201 if field == "name" else 100)
        if value is None:
            invalid.append(field)
        else:
            values[field] = value
            provenance[field] = "userinfo." + claim
    return LinkedInProfile(
        **values, provenance=provenance, restricted=restricted, invalid=invalid, retrieved_at=datetime.now(timezone.utc)
    )


class PersonalEmail(BaseModel):
    value: EmailStr


def with_authorized_fields(
    profile: LinkedInProfile, fields: AuthorizedFields, *, allowed: frozenset[str], source: str
) -> LinkedInProfile:
    """آداپتور دارای مجوز، فیلدهای مجاز و نام منبع را تعیین می‌کند. مسیر OIDC این تابع را صدا نمی‌زند."""
    result = profile.model_copy(deep=True)
    for name in sorted(allowed.intersection(AuthorizedFields.model_fields)):
        if name in result.restricted:
            result.restricted.remove(name)
        raw = getattr(fields, name)
        if raw is None:
            continue
        if name == "linkedin_url":
            value = profile_url(raw)
        elif name == "headline":
            value = clean(raw, 500)
        elif name == "skills":
            unique = {}
            for skill in raw:
                label = clean(skill)
                if label:
                    unique.setdefault(label.casefold(), label)
            value = list(unique.values()) if unique or not raw else None
        else:
            entries = []
            for item in raw:
                keys = ("company", "job_title", "duration") if name == "experience" else ("degree", "university")
                parts = {k: clean(getattr(item, k), 300) for k in keys}
                if name == "education" and item.gpa is not None:
                    parts["gpa"] = item.gpa
                if any(v is not None for v in parts.values()):
                    entries.append(type(item)(**parts))
            value = entries if entries or not raw else None
        if value is None:
            result.invalid.append(name)
        else:
            setattr(result, name, value)
            result.provenance[name] = source + "." + name
    return result
