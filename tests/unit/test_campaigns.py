import json

import pytest
from pydantic import ValidationError

from app.genai.campaigns import validate
from app.schemas.campaigns import Message, Idea, Transition, render


@pytest.mark.parametrize(
    "body", ["<script>bad</script>", '<img src="x">', "<p style=x>hi</p>", "{{email}}", "<strong></em>", "<br>"]
)
def test_template_rejects_unsafe(body):
    with pytest.raises(ValidationError):
        Message(body=body, subject="موضوع")


def test_render_and_headers():
    message = Message(body="<p>{{name}} {{organization}}</p>", subject="{{job}}")
    result = render(message, "<svg>", "{{name}}", "Hi\r\nBcc: other")
    assert "&lt;svg&gt;" in result["html"] and "<svg>" not in result["html"]
    assert "{{name}}" in result["html"] and "\n" not in result["subject"]
    with pytest.raises(ValidationError):
        Message(body="hi", subject="Hi\r\nBcc: other")


def test_no_free_text_or_naive_time():
    with pytest.raises(ValidationError):
        Idea.model_validate(dict(goal="community", tone="formal", profile="private"))
    with pytest.raises(ValidationError):
        Transition.model_validate(dict(revision=1, scheduled_at="2026-01-01T10:00:00"))


def test_production_mail_settings(monkeypatch):
    from app.tasks.campaign_delivery import validate_transport
    from app.core.config import settings

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "FRONTEND_ORIGIN", "https://example.org")
    monkeypatch.setattr(settings, "CAMPAIGN_API_ORIGIN", "")
    monkeypatch.setattr(settings, "SMTP_FROM_EMAIL", "no-reply@ats-smart.local")
    with pytest.raises(RuntimeError):
        validate_transport()
    monkeypatch.setattr(settings, "SMTP_FROM_EMAIL", "no-reply@example.org")
    monkeypatch.setattr(settings, "SMTP_USERNAME", "test")
    monkeypatch.setattr(settings, "SMTP_USE_TLS", False)
    with pytest.raises(RuntimeError):
        validate_transport()
    monkeypatch.setattr(settings, "SMTP_USE_TLS", True)
    validate_transport()


async def test_copy_single_flight_and_cache(monkeypatch):
    import asyncio
    import fakeredis
    import httpx
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.genai import campaigns

    calls = []
    store = fakeredis.FakeAsyncRedis(decode_responses=True)
    monkeypatch.setenv("GAPGPT_API_KEY", "synthetic")
    monkeypatch.setenv("GAPGPT_MODEL", "gpt-5-nano")

    async def discover(self):
        calls.append("get")
        if len(calls) == 1:
            raise httpx.ConnectError("offline")
        return {"eligible": ["gpt-5-nano"]}

    async def post(self, url, **kwargs):
        calls.append("post")
        await asyncio.sleep(0.05)
        body = json.dumps(
            dict(subject="فرصت شغلی", body="سلام {{name}} از {{organization}} برای ادامه ارتباط دعوت می‌کنیم.")
        )
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "model": "gpt-5-nano",
                "choices": [{"finish_reason": "stop", "message": {"content": body}}],
                "usage": {"total_tokens": 19, "cost": 0.00001},
            },
        )

    monkeypatch.setattr(campaigns.GapGPT, "discover", discover)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    args = (Idea(goal="community", tone="formal"), SimpleNamespace(tenant="sample"), store)
    results = await asyncio.gather(campaigns.generate(*args), campaigns.generate(*args), return_exceptions=True)
    assert sum(isinstance(x, HTTPException) and x.status_code == 429 for x in results) == 1
    assert (await campaigns.generate(*args))["cached"]
    assert calls == ["get", "get", "post"]
    await store.aclose()


def test_ai_copy():
    copy = dict(subject="فرصت شغلی", body="سلام {{name}} از {{organization}} برای ادامه ارتباط دعوت می‌کنیم.")
    assert validate(json.dumps(copy)).body == copy["body"]
    for extra in ["https://example.org", "تضمین", "<br>", "{{secret}}"]:
        with pytest.raises(ValueError):
            validate(json.dumps(dict(copy, body=copy["body"] + extra)))
