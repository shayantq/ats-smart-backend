"""Only opaque capabilities leave the system. No caller-supplied redirect URLs."""

import html
import base64
import re
import time
from urllib.parse import urlsplit
from uuid import UUID

from app.core.config import settings
from app.core.crypto import decrypt_text, encrypt_text, PiiDecryptionError


def origin(api=False):
    base = settings.FRONTEND_ORIGIN.rstrip("/")
    if api and settings.CAMPAIGN_API_ORIGIN:
        base = settings.CAMPAIGN_API_ORIGIN.rstrip("/")
    parts = urlsplit(base)
    local = settings.ENVIRONMENT != "production" and parts.hostname in ("localhost", "127.0.0.1")
    if (
        not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?", base)
        or not parts.hostname
        or parts.scheme != "https"
        and not local
    ):
        raise ValueError("invalid_campaign_origin")
    return base


def capability(kind, rid, attempt, address):
    key = address if kind == "unsubscribe" else "-"
    payload = f"campaign4:{kind}:{rid}:{attempt}:{int(time.time())}:{key}"
    return str(encrypt_text(payload))


def decode(kind, token):
    try:
        if not re.fullmatch(r"[a-zA-Z0-9_=\-]{100,512}", token):
            return None
        if base64.urlsafe_b64encode(base64.urlsafe_b64decode(token)).decode() != token:
            return None
        raw = decrypt_text(token)
        if not raw:
            return None
        version, action, rid, attempt, issued, address = raw.split(":")
        if (
            version != "campaign4"
            or action != kind
            or (kind != "unsubscribe" and time.time() - int(issued) > 30 * 86400)
        ):
            return None
        return UUID(rid), UUID(attempt), address
    except (ValueError, PiiDecryptionError):
        return None


def message(target, attempt, address, track, invite):
    base = origin(True) + settings.API_V1_PREFIX + "/campaign-mail/"

    def link(kind):
        return base + kind + "/?token=" + capability(kind, target["recipient"], attempt, address)

    stop = link("unsubscribe")
    dest = link("click") if track else origin() + "/"
    label = "بررسی دعوت شغلی" if invite and track else "ورود به سامانه استخدام"
    pixel = f'<img width="1" height="1" alt="" src="{link("open")}">' if track else ""
    footer = (
        f'<footer dir="rtl"><a href="{html.escape(dest)}">{label}</a> · '
        f'<a href="{stop}">لغو دریافت پیام‌های کمپین</a>{pixel}</footer>'
    )
    plain = html.unescape(re.sub("<[^>]+>", " ", target["html"]))
    domain = settings.SMTP_FROM_EMAIL.split("@")[-1]
    return dict(
        to_email=target["email"],
        subject=target["subject"],
        html_body=target["html"] + footer,
        text_body=f"{plain}\n{label} {dest}\nلغو دریافت پیام‌های کمپین {stop}",
        unsubscribe=stop,
        message_id=f"<{attempt.hex}@{domain}>",
    )
