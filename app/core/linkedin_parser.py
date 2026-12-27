"""استخراج از خروجی چاپی لینکدین و نگاشت ورودی افزونه در worker."""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from app.core.resume_parser import _get_spacy_model
from app.core.skill_graph import count_skill_mentions
from app.schemas.linkedin import LinkedInProfile, clean, profile_url, with_authorized_fields
from app.schemas.linkedin_import import ProfileInput, ImportedProfile, telephone


class InvalidDocument(Exception):
    pass


def read_pdf(data: bytes):
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).with_name("linkedin_pdf.py"))],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=22,
            env={k: os.environ[k] for k in ("SystemRoot", "WINDIR", "TEMP", "TMP", "LANG") if k in os.environ},
        )
        if proc.returncode == 2 or proc.returncode < 0:
            raise InvalidDocument()
        proc.check_returncode()
        return json.loads(proc.stdout)
    except (subprocess.TimeoutExpired, ValueError):
        raise InvalidDocument() from None


SECTIONS = {
    "experience": ("experience", "work experience", "employment history", "سوابق شغلی", "سوابق کاری", "تجربه کاری"),
    "skills": ("top skills", "skills", "مهارت‌ها", "مهارت ها", "مهارتها"),
    "education": ("education", "تحصیلات", "سوابق تحصیلی"),
    "contact": ("contact", "contact info", "اطلاعات تماس", "تماس"),
    "skip": (
        "summary",
        "about",
        "languages",
        "certifications",
        "honors-awards",
        "publications",
        "projects",
        "volunteer experience",
        "recommendations",
        "خلاصه",
        "زبان‌ها",
        "درباره من",
        "گواهینامه‌ها",
    ),
}
HEADERS = {label: k for k, labels in SECTIONS.items() for label in labels}
DATE = re.compile(r"\b(?:19|20|13|14)\d{2}\b.*?(?:[-–—]|\bto\b|تا).*?(?:\d{4}|present|current|اکنون|تاکنون)", re.I)
CONTACT = re.compile(r"(?i)(?<![\w./@=-])(?:https?://)?(?:(?:www|[a-z]{2})\.)?linkedin\.com/in/[\w%\-]+/?(?=$|[\s?#)])")
PHONE = re.compile(r"(?<!\w)(?:\+\d|\(?\d)[\d ().-]{5,30}\d(?!\w)")
EMAIL = re.compile(r"[\w.+-]{1,64}@[\w.-]{1,190}\.[a-zA-Z]{2,24}")
DEGREE = re.compile(r"\b(?:bachelor|master|ph\.?d|mba|[bm]\.?s[c.]?\b)|کارشناسی|دکتری|کاردانی", re.I)


def employment(lines):
    entries = []
    start = 0
    group = None
    for i, line in enumerate(lines):
        explicit = re.fullmatch(r"(.{1,100}?) at (.{1,100})", line)
        if explicit and (i + 1 == len(lines) or not DATE.search(lines[i + 1])):
            entries.append(dict(job_title=explicit[1], company=explicit[2]))
            start = i + 1
            group = None
            continue
        if not DATE.search(line):
            continue
        chunk = lines[start:i]
        start = i + 1
        if not chunk:
            continue
        title = chunk[-1]
        company = group
        if len(chunk) >= 2:
            group = None
            company = None
            if re.fullmatch(r"\d+\s+(?:years?|yrs?|months?|mos?|سال|ماه).*", chunk[-2], re.I):
                if len(chunk) > 2:
                    company = group = chunk[-3]
            else:
                company = chunk[-2]
        if " at " in title:
            title, company = title.split(" at ", 1)
        entries.append(dict(company=company, job_title=title, duration=line))
    return entries


def studies(lines):
    entries = []
    for line in lines:
        if DEGREE.search(line):
            if entries and "degree" not in entries[-1]:
                entries[-1]["degree"] = line
            else:
                entries.append({"degree": line})
        elif re.search("university|college|institute|school|دانشگاه|آموزشگاه", line, re.I):
            entries.append({"university": line})
    return entries


def from_pdf(data):
    doc = read_pdf(data)
    sections = {key: [] for key in SECTIONS}
    header = []
    section = None
    result = {}
    for page, font, raw in doc["lines"]:
        line = clean(raw, 300)
        if not line or re.fullmatch(r"Page \d+ of \d+", line, re.I):
            continue
        label = line.rstrip(":").casefold()
        if label in HEADERS:
            section = HEADERS[label]
            continue
        url = CONTACT.search(line)
        if url:
            target = url[0]
            link = profile_url(target if "://" in target else "https://" + target)
            if link:
                result.setdefault("linkedin_url", link)
            continue
        if section in (None, "contact"):
            email = EMAIL.search(line)
            if email:
                try:
                    result.setdefault("email", ProfileInput(email=email[0]).email)
                except ValidationError:
                    pass
                continue
            phone = PHONE.search(line)
            if (
                phone
                and not DATE.search(line)
                and (line.startswith(phone[0]) or section == "contact" or "phone" in label)
            ):
                try:
                    result.setdefault("phone", telephone(phone[0]))
                except ValueError:
                    pass
                continue
        if section:
            sections[section].append(line)
        elif label.startswith(("headline:", "عنوان حرفه‌ای:")):
            headline = line.split(":", 1)[1].strip()
            if headline:
                result.setdefault("headline", headline)
        elif page == 1:
            header.append((font, line))
    method = "none"
    if header:
        font, first = header[0]
        if re.fullmatch(r"[^\W\d_][^\d_@:/,|]{1,99}", first) and len(first.split()) <= 6:
            nlp = _get_spacy_model()
            person = nlp is not None and any(e.label_ == "PERSON" and e.text == first for e in nlp(first).ents)
            if person or (font >= 16 and len(first.split()) >= 2) or (len(header) >= 2 and font > header[1][0]):
                result["full_name"] = first
                method = "spacy" if person else "layout"
                if len(header) > 1 and not re.search(r",|(?:Area|Region)$", header[1][1]):
                    result.setdefault("headline", header[1][1])
    skills = [s.strip() for line in sections["skills"] for s in re.split("[,،;•]", line) if 0 < len(s.strip()) <= 100]
    for key, items in (
        ("skills", skills),
        ("education", studies(sections["education"])),
        ("experience", employment(sections["experience"])),
    ):
        if items:
            result[key] = items
    return ProfileInput.model_validate(result), {
        "pages": doc["pages"],
        "name_method": method,
        "parser": "linkedin-pdf-v1",
    }


def parse(kind: str, data: bytes, *, process_skills=True) -> ImportedProfile:
    meta: dict[str, str | int]
    if kind == "pdf":
        incoming, meta = from_pdf(data)
    else:
        incoming = ProfileInput.model_validate_json(data)
        meta = {"parser": f"linkedin-{kind}-v1"}
    raw = incoming.model_dump(exclude_none=True)
    base = LinkedInProfile(
        name=incoming.full_name,
        first_name=incoming.first_name,
        last_name=incoming.last_name,
        email=incoming.email,
        provenance={("name" if k == "full_name" else k): kind + "." + k for k in raw},
        restricted=[],
        invalid=[],
        retrieved_at=datetime.now(timezone.utc),
    )
    mapped = with_authorized_fields(base, incoming.extended(), allowed=frozenset(raw), source=kind)
    if mapped.invalid:
        raise InvalidDocument()
    recognized = sorted(count_skill_mentions("\n".join(mapped.skills or []))) if process_skills else []
    return ImportedProfile(**mapped.model_dump(), phone=incoming.phone, extraction=meta, recognized_skills=recognized)
