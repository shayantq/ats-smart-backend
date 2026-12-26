"""قرارداد پخش با پایگاه دادهٔ آزمون و جایگزین محلی ذخیره‌ساز."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
import hashlib

import pytest

from app.audio_analytics.contracts import Manifest
from app.audio_analytics.references import recording_digest
from app.core.security import _create_token
from app.interview_analytics import playback
from app.interview_analytics.recording import fuse_recording
from app.interview_analytics.report import build_report
from app.interview_analytics.fusion import FusionConfig
from app.interview_media.worker import build_manifest
from app.models import InterviewAnalytics
from tests.integration.conftest import auth_headers
from tests.integration import test_interview_analytics_api as fixtures
from tests.unit.test_interview_fusion import frame, stream
from tests.unit.test_recording_sync import state


case = fixtures.case


@pytest.fixture
async def recording(case, db_session, monkeypatch, client):
    row = case.row
    media = state(("audio", 0, 2371), ("video", 371, 2000))
    prefix = f"interviews/{row.tenant_id.hex}/{row.id.hex}/{row.room_id}/"
    for t in media["tracks"].values():
        t["key"] = prefix + t["key"].split("/")[-1]
    doc = Manifest.model_validate(build_manifest(row, media))
    row.media_state = media
    row.recording_url = f"s3://private/{prefix}manifest.json"
    digest = recording_digest(row.recording_url, row.consent_accepted_at)
    samples = []
    for t in (0, 500, 1500):
        sample = frame(t, None)
        sample["presentation"] = dict(
            pts=t, first_pts=0, time_base_num=1, time_base_den=1000, file_start_us=0, media_ms=t, seek_ms=t
        )
        samples.append(sample)
    audio = dict(
        tenant_id=str(row.tenant_id),
        interview_id=str(row.id),
        tracks=[
            dict(
                track_index=0,
                duration_sec=2.371,
                windows=[
                    dict(start_sec=0, end_sec=1, quality="ok", rms_dbfs=0, snr_db=20),
                    dict(start_sec=1, end_sec=2, quality="low_audio_quality", snr_db=0),
                ],
            )
        ],
    )
    result = fuse_recording(
        manifest=doc,
        duration_ms=2371,
        video_by_index={1: stream(*samples)},
        audio=audio,
        config=FusionConfig(video_fps=2),
    )
    report = build_report(result, recording_ref=digest)
    case.content = bytes(range(100))
    hashes = {"1": [hashlib.sha256(case.content).hexdigest()]}
    report["module_quality"]["playback"] = playback.bind(media, digest, hashes)
    case.report = InterviewAnalytics(
        tenant_id=row.tenant_id,
        interview_id=row.id,
        status="completed",
        completed_at=datetime.now(timezone.utc),
        **report,
    )
    db_session.add(case.report)
    await db_session.commit()
    monkeypatch.setattr(playback.settings, "INTERVIEW_RECORDING_S3_BUCKET", "private")

    def get(**kwargs):
        assert kwargs["Key"] == doc.tracks[1].key and kwargs["Range"] == "bytes=0-99"
        assert kwargs["IfMatch"] == "version"
        return {"Body": BytesIO(case.content)}

    storage = SimpleNamespace(
        bucket="private",
        check_private=lambda: None,
        client=SimpleNamespace(
            head_object=lambda **kw: dict(
                ContentLength=len(case.content), ServerSideEncryption="AES256", ETag="version"
            ),
            get_object=get,
        ),
    )
    monkeypatch.setattr(playback, "ObjectStore", lambda _: storage)
    case.url = case.path + "playback/1"
    case.scope = dict(
        media_state=media,
        recording_url=row.recording_url,
        room_id=row.room_id,
        consent_accepted_at=row.consent_accepted_at,
    )
    case.part = playback.resolve(case.report, case.scope)[0]
    case.headers = {**auth_headers(case.hr), "X-Recording-Identity": case.part["identity"]}
    return case


async def test_contract_and_range(recording, client):
    c = recording
    r = await client.get(c.path, headers=auth_headers(c.hr))
    body = r.json()
    assert body["playback_verified"] and body["playback_parts"] == [c.part]
    assert c.part["ranges"] == [[371, 1371], [1871, 2371]]
    assert c.part["anchors"][0] == [0, 371]
    assert "s3://" not in r.text and "hashes" not in r.text and "egress_id" not in r.text
    rows = [e for e in body["evidence"] if e["kind"] == "audio"]
    assert rows[0]["rms_dbfs"] == 0 and rows[1]["rms_dbfs"] is None
    for actor in (c.hr, c.admin, c.assigned):
        headers = {**c.headers, **auth_headers(actor)}
        assert (await client.head(c.url, headers=headers)).status_code == 204
        r = await client.get(c.url, headers={**headers, "Range": "bytes=5-14"})
        assert r.status_code == 206 and r.content == c.content[5:15]
        assert r.headers["content-range"] == "bytes 5-14/100" and "no-store" in r.headers["cache-control"]
    assert (await client.get(c.url, headers=c.headers)).content == c.content
    assert (await client.get(c.url, headers={**c.headers, "Range": "bytes=-5"})).content == c.content[-5:]
    for value in ("bytes=100-", "bytes=9-3", "bytes=0-1,4-7", "bytes=-"):
        assert (await client.get(c.url, headers={**c.headers, "Range": value})).status_code == 416


async def test_blocked_access(recording, client, make_tenant, make_user):
    c = recording
    _, outsider = await make_tenant()
    for actor, code in [(c.candidate, 403), (outsider, 404), (await make_user(role="Interviewer"), 404)]:
        assert (await client.get(c.url, headers={**c.headers, **auth_headers(actor)})).status_code == code
    expired, _ = _create_token(str(c.hr.id), timedelta(seconds=-300), "access")
    assert (await client.get(c.url, headers={**c.headers, "Authorization": "Bearer " + expired})).status_code == 401
    assert (await client.get(c.url)).status_code == 401
    assert (await client.get(c.url, headers={**c.headers, "X-Recording-Identity": "wrong"})).status_code == 404
    assert (await client.get(c.path + "playback/0", headers=c.headers)).status_code == 404
    c.content = bytes(100)
    assert (await client.get(c.url, headers=c.headers)).status_code == 404
    c.content = b""
    assert (await client.get(c.url, headers=c.headers)).status_code == 404
    assert (await client.head(c.url, headers=c.headers)).status_code == 404


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("consent_withdrawn_at", datetime.now(timezone.utc), 403),
        ("consent_version", "old", 403),
        ("recording_url", None, 404),
        ("media_status", "closing", 404),
    ],
)
async def test_recheck_each_request(recording, db_session, client, field, value, code):
    c = recording
    setattr(c.row, field, value)
    await db_session.commit()
    assert (await client.get(c.url, headers=c.headers)).status_code == code
    assert (await client.head(c.url, headers=c.headers)).status_code == code


async def test_invalid_provenance(recording):
    c = recording
    q = c.report.module_quality
    proof = q.pop("playback")
    assert not playback.resolve(c.report, c.scope)
    q["playback"] = proof
    for r in c.report.evidence:
        if r["kind"] == "video":
            r["source"]["presentation"]["seek_ms"] += 500
    assert not playback.resolve(c.report, c.scope)
    for r in c.report.evidence:
        if r["kind"] == "video":
            r["source"]["presentation"]["seek_ms"] -= 500
    assert playback.resolve(c.report, c.scope)
    c.scope["media_state"]["tracks"]["T1"]["key"] = "other"
    assert not playback.resolve(c.report, c.scope)
