import html
import re
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Segment(Strict):
    pools: list[UUID] = Field(min_length=1)
    tags: list[UUID] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    min_years: float = Field(default=0, ge=0, le=100, allow_inf_nan=False)
    sources: list[str] = Field(default_factory=list)
    job_id: UUID | None = None

    @field_validator("skills", "sources")
    @classmethod
    def terms(cls, values):
        if any(not v or len(v) > 100 for v in values):
            raise ValueError("فیلتر نامعتبر است.")
        return list(dict.fromkeys(values))


SLOTS = re.compile(r"\{\{(name|organization|job)\}\}")
TAGS = ("p", "br", "strong", "em", "ul", "li", "ol", "h2")
TAG = re.compile(r"</?(?:p|br|strong|em|ul|li|ol|h2)>")


class Message(Strict):
    subject: str = Field(min_length=1, max_length=180)
    body: str = Field(min_length=1, max_length=20000)
    theme: Literal["teal", "indigo"] = "teal"

    @model_validator(mode="after")
    def safe(self):
        if re.search(r"[\r\n<>]", self.subject) or not TAG.sub("", self.body).strip():
            raise ValueError("موضوع یا متن نامعتبر است.")
        clean = SLOTS.sub("", self.subject) + " " + SLOTS.sub("", self.body)
        if re.search(r"[{}<>\x00-\x08\x0b\x0c\x0e-\x1f\u202a-\u202e]", TAG.sub("", clean)):
            raise ValueError("متغیر یا برچسب غیرمجاز است.")
        stack = []
        for tag in TAG.findall(self.body):
            if tag == "<br>":
                continue
            if tag.startswith("</"):
                if not stack or stack.pop() != tag[2:-1]:
                    raise ValueError("برچسب نامتوازن است.")
            else:
                stack.append(tag[1:-1])
        if stack:
            raise ValueError("برچسب بسته نشده است.")
        return self


class Draft(Message):
    name: str = Field(min_length=1, max_length=160)
    audience: Segment


class Edit(Draft):
    revision: int = Field(ge=1)


class Transition(Strict):
    audience_version: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    revision: int = Field(ge=1)
    scheduled_at: AwareDatetime | None = None


class Idea(Strict):
    goal: Literal["news", "opportunities", "community"]
    tone: Literal["formal", "friendly"]


def render(message: Message, name: str, organization: str, job: str):
    values = dict(name=name, organization=organization, job=job)

    def replace(token):
        return " ".join(values[token[1]].split())

    subject = SLOTS.sub(replace, message.subject)
    clean = html.escape(message.body)
    for tag in set(TAG.findall(message.body)):
        clean = clean.replace(html.escape(tag), tag)
    content = SLOTS.sub(lambda m: html.escape(replace(m)), clean)
    color = "#0f766e" if message.theme == "teal" else "#4338ca"
    body = (
        f'<section dir="rtl" lang="fa" style="background:white;color:#162338;line-height:2;'
        f'padding:24px;border-top:5px solid {color};white-space:pre-wrap;overflow-wrap:anywhere">'
        f'<strong style="color:{color}">{html.escape(organization)}</strong><div>{content}</div></section>'
    )
    return dict(subject=subject, html=body)
