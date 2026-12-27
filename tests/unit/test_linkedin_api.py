"""قرارداد پاسخ لینکدین و نگاشت اطلاعات قابل استفاده در ATS."""

from datetime import datetime, timezone
from email.utils import format_datetime

import httpx
import pytest
from fastapi import HTTPException

from app.core import linkedin_api as api
from app.schemas.linkedin import AuthorizedFields, map_userinfo, with_authorized_fields, profile_url
from app.schemas.resume_parsing import EducationEntry, WorkExperienceEntry


def test_partial_and_restricted_claims():
    data = {
        "name": "  علی   رضایی ",
        "family_name": " <b>رضایی</b> ",
        "email": "  Ali@EXAMPLE.ORG ",
        "email_verified": False,
        "headline": "unapproved",
        "skills": ["ignore"],
        "picture": "https://example.test/x",
    }
    result = map_userinfo(data, {"openid", "profile", "email"})
    assert result.email == "Ali@example.org" and result.email_verified is False
    assert result.first_name is None and result.last_name == "رضایی" and result.name == "علی رضایی"
    assert result.skills is None and result.headline is None and "headline" in result.restricted
    assert result.provenance["last_name"] == "userinfo.family_name"
    assert result.candidate_fields().model_dump(exclude_unset=True) == {"last_name": "رضایی"}
    assert "education" not in result.resume_fields().model_fields_set
    assert result.resume_fields().personal_info.email == result.email
    hidden = map_userinfo(data, {"openid"})
    assert hidden.provenance == {} and hidden.email is None and "email" in hidden.restricted
    assert "Ali" not in hidden.model_dump_json()


def test_invalid_and_missing_are_distinct():
    profile = map_userinfo(
        {"email": "wrong", "email_verified": "true", "given_name": "\x00bad", "name": 123},
        {"openid", "profile", "email"},
    )
    assert set(profile.invalid) == {"email", "email_verified", "first_name", "name"}
    assert not profile.provenance and "last_name" not in profile.invalid
    assert not profile.candidate_fields().model_fields_set


def test_authorized_mapping():
    profile = map_userinfo({}, {"openid"})
    fields = AuthorizedFields(
        headline="  مهندس    نرم‌افزار ",
        skills=[" Python ", "PYTHON", "C++", ""],
        linkedin_url="https://uk.linkedin.com/in/engineer-01/?tracking=private#top",
        experience=[WorkExperienceEntry(company=" A ", job_title=" Dev ")],
        education=[EducationEntry(university=" X ", degree="BSc")],
    )
    result = with_authorized_fields(
        profile,
        fields,
        allowed=frozenset({"headline", "linkedin_url", "skills", "experience", "education"}),
        source="approved",
    )
    assert result.linkedin_url == "https://www.linkedin.com/in/engineer-01"
    assert result.headline == "مهندس نرم‌افزار" and result.skills == ["Python", "C++"]
    assert result.provenance["skills"] == "approved.skills" and not profile.provenance
    assert result.candidate_fields().skills == result.skills
    resume = result.resume_fields()
    assert resume.work_experience[0].company == "A" and resume.education[0].university == "X"
    restricted = with_authorized_fields(profile, fields, allowed=frozenset({"skills"}), source="approved")
    assert restricted.experience is None and restricted.linkedin_url is None


@pytest.mark.parametrize(
    "url",
    [
        "https://linkedin.com.evil.test/in/x",
        "https://linkedin.com@evil.test/in/x",
        "https://www.linkedin.com/in/a%2Fb",
        "javascript:bad",
        "https://linkedin.com/jobs/a",
    ],
)
def test_profile_link_safety(url):
    assert profile_url(url) is None


def test_retry_after(monkeypatch):
    monkeypatch.setattr(api.time, "time", lambda: 1700000000)
    assert api.retry_after("14") == 14
    assert api.retry_after(format_datetime(datetime.fromtimestamp(1700000013, timezone.utc))) == 13
    assert api.retry_after("-1") is None
    assert api.retry_after("bad") is None


async def test_http_no_cookie_or_redirect():
    seen = []

    def handler(req):
        assert str(req.url) == api.USERINFO and "cookie" not in req.headers
        seen.append(req.headers["Authorization"])
        return httpx.Response(302, headers={"location": "https://other.invalid", "set-cookie": "private=1; Path=/"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as http:
        for value in ("one", "two"):
            assert await api.fetch(http, value) == (302, None, None)
    assert seen == ["Bearer one", "Bearer two"]


@pytest.mark.parametrize("body", [b"[]", b"{", b" " * 65537], ids=["array", "malformed", "oversize"])
async def test_invalid_profile_payload(body):
    def handler(req):
        return httpx.Response(200, headers={"content-type": "application/json"}, content=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(HTTPException) as exc:
            await api.fetch(http, "token")
    assert exc.value.status_code == 502
