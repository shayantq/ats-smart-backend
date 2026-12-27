import json

import fitz
from pymupdf.utils import new_page, insert_text
import pytest
from pydantic import ValidationError

from app.core.linkedin_parser import parse, InvalidDocument
from app.schemas.linkedin_import import ProfileInput


def document(active=False, blank=False, encrypted=False):
    with fitz.open() as pdf:
        page = new_page(pdf)
        if not blank:
            insert_text(page, (230, 40), "Jane Smith", fontsize=24)
            insert_text(page, (230, 65), "Software Engineer")
            insert_text(
                page,
                (230, 110),
                "Experience\nAcme Corp\nDeveloper\nJanuary 2021 - Present\n"
                "Beta Inc\nTester\n2018 - 2020\nEducation\nState University\nBachelor of Science",
            )
            insert_text(
                page,
                (20, 50),
                "Contact\njane@example.org\n+1 (202) 555-0182\nwww.linkedin.com/in/jane\n"
                "Top Skills\nFastAPI\nSQL\nfastapi",
            )
        if active:
            pdf.embfile_add("note", b"data")
        if encrypted:
            mode = getattr(fitz, "PDF_ENCRYPT_AES_256")
            return pdf.tobytes(encryption=mode, owner_pw="owner", user_pw="user")
        return pdf.tobytes()


def test_layout():
    profile = parse("pdf", document())
    assert profile.name == "Jane Smith" and profile.headline == "Software Engineer"
    assert profile.linkedin_url == "https://www.linkedin.com/in/jane"
    assert profile.phone == "+12025550182" and profile.email == "jane@example.org"
    assert profile.extraction["pages"] == 1 and profile.provenance["experience"] == "pdf.experience"
    assert profile.experience and [(e.company, e.job_title) for e in profile.experience] == [
        ("Acme Corp", "Developer"),
        ("Beta Inc", "Tester"),
    ]
    assert profile.education and profile.education[0].university == "State University"
    assert profile.skills == ["FastAPI", "SQL"] and "Python" not in profile.recognized_skills
    assert "FastAPI" in profile.recognized_skills


@pytest.mark.parametrize("flag", ["active", "blank", "encrypted", "broken"])
def test_invalid_pdf(flag):
    data = b"%PDF-1.7\nbroken\n%%EOF" if flag == "broken" else document(**{flag: True})
    with pytest.raises((InvalidDocument, ValidationError)):
        parse("pdf", data)


def test_two_pages_and_missing_identity():
    with fitz.open() as pdf:
        page = new_page(pdf)
        insert_text(page, (230, 50), "Experience\nAcme\nEngineer\n2019 - 2020")
        insert_text(page, (20, 50), "Top Skills\nPython")
        insert_text(new_page(pdf), (230, 40), "Beta\nLead\n2020 - Present")
        profile = parse("pdf", pdf.tobytes())
    assert profile.name is None and profile.headline is None and profile.email is None
    assert profile.experience and [r.company for r in profile.experience] == ["Acme", "Beta"]
    assert profile.skills == ["Python"]


def test_undated_and_partial():
    with fitz.open() as pdf:
        page = new_page(pdf)
        insert_text(
            page,
            (30, 40),
            "Headline: Test Engineer\nExperience\nEngineer at Acme\n" "Contact\nhttps://evil.linkedin.com/in/bad",
        )
        profile = parse("pdf", pdf.tobytes())
    assert profile.headline == "Test Engineer" and profile.name is None and profile.linkedin_url is None
    assert profile.experience and profile.experience[0].company == "Acme"
    assert profile.experience[0].duration is None


def test_partial_and_persian():
    profile = parse(
        "json", json.dumps({"first_name": " سارا ", "phone": "۰۹۱۲۱۲۳۴۵۶۷", "skills": ["SQL", "sql"]}).encode()
    )
    assert profile.name is None and profile.last_name is None and profile.first_name == "سارا"
    assert profile.phone == "09121234567" and profile.skills == ["SQL"]
    assert profile.email_verified is None and profile.experience is None
    assert profile.provenance["phone"] == "json.phone"


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"skills": []},
        {"phone": "abc"},
        {"education": [{}]},
        {"full_name": " "},
        {"linkedin_url": "https://evil.org/in/test"},
        {"email": "bad"},
        {"consent_state": "granted"},
        {"skills": ["A" * 101]},
    ],
)
def test_bad_input(data):
    with pytest.raises(ValidationError):
        ProfileInput.model_validate(data)
