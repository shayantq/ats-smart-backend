"""محتوای دعوت و محدودیت انتقال پیوند."""

from datetime import datetime, timezone

import pytest

from app.core.config import settings
from app.tasks.consent import message


def test_https_fragment_escaping_and_utc(monkeypatch):
    end = datetime(2031, 1, 1, tzinfo=timezone.utc)
    data = dict(
        organization="<company>",
        email="user@example.test",
        consent_state="expiring",
        policy=dict(purpose="<script>هدف</script>", duration_days=30),
    )
    monkeypatch.setattr(settings, "FRONTEND_ORIGIN", "http://unsafe.test")
    with pytest.raises(ValueError):
        message(data, "grant", "exit", end)
    monkeypatch.setattr(settings, "FRONTEND_ORIGIN", "https://example.test/")
    mail = message(data, "grant", "exit", end)
    assert end.isoformat() in mail["text_body"] and "تمدید" in mail["subject"]
    assert "<script>" not in mail["html_body"] and "&lt;company&gt;" in mail["html_body"]
    for token in ("grant", "exit"):
        assert "https://example.test/talent-consent/#" + token in mail["html_body"]
    assert mail["to_email"] not in mail["text_body"]
