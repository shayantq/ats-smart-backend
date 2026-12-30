"""کنترل رضایت، هویت اتاق و فایل‌های لازم برای تحویل ضبط."""

from types import SimpleNamespace
from app.models import Interview
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from livekit import api

from app.core.config import settings
from app.interview_media.provider import room_token, verify_room_token
from app.interview_media.rooms import has_consent, participant_identity, utc_now
from app.interview_media.worker import verified_tracks
from app.interview_media.provider import MediaUnavailable
from app.interview_media.provider import LiveKitProvider
from app.interview_media.storage import RecordingStorage
from app.schemas.interview_rooms import CONSENT_VERSION, InterviewConsent


@pytest.fixture
def video_settings(monkeypatch):
    monkeypatch.setattr(settings, "INTERVIEW_VIDEO_ENABLED", True)
    monkeypatch.setattr(settings, "INTERVIEW_LIVEKIT_URL", "http://localhost:7880")
    monkeypatch.setattr(settings, "INTERVIEW_LIVEKIT_PUBLIC_URL", "wss://video.example.invalid")
    monkeypatch.setattr(settings, "INTERVIEW_LIVEKIT_API_KEY", "synthetic-test")
    monkeypatch.setattr(settings, "INTERVIEW_LIVEKIT_API_SECRET", "synthetic-test-secret-0123456789abcdef")


def test_room_token_rejects_other_room_tenant_interview_or_actor(video_settings):
    claims = ["synthetic-room", "candidate-synthetic", str(uuid4()), str(uuid4())]
    token = room_token(*claims)
    assert verify_room_token(token, *claims)
    for index in range(len(claims)):
        altered = claims.copy()
        altered[index] = "different"
        assert not verify_room_token(token, *altered)
    assert not verify_room_token(token + "invalid", *claims)


@pytest.mark.parametrize("role", ["candidate", "interviewer"])
def test_participant_token_allows_screen_video_only_in_bound_room(video_settings, role):
    identity = participant_identity(role, uuid4())
    room, tenant, interview = "synthetic-room", str(uuid4()), str(uuid4())
    token = room_token(room, identity, tenant, interview)
    claims = api.TokenVerifier(settings.INTERVIEW_LIVEKIT_API_KEY, settings.INTERVIEW_LIVEKIT_API_SECRET).verify(token)
    grants = claims.video
    assert grants and grants.room_join and grants.room == room and claims.identity == identity
    assert grants.can_publish and grants.can_subscribe
    assert grants.can_publish_sources is not None
    assert set(grants.can_publish_sources) == {"camera", "microphone", "screen_share"}
    assert "screen_share_audio" not in grants.can_publish_sources
    assert not grants.can_publish_data and not grants.can_update_own_metadata
    assert not any((grants.room_admin, grants.room_create, grants.room_list, grants.room_record, grants.ingress_admin))
    assert not verify_room_token(token, room, identity, str(uuid4()), interview)


def test_consent_requires_both_explicit_booleans():
    with pytest.raises(ValidationError):
        InterviewConsent.model_validate(dict(recording="true", ai_analysis=True, version=CONSENT_VERSION))
    with pytest.raises(ValidationError):
        InterviewConsent.model_validate(dict(recording=True, version=CONSENT_VERSION))


def test_consent_is_bound_to_candidate_version_and_withdrawal():
    candidate = uuid4()
    interview = Interview(
        consent_accepted_at=None, consent_user_id=candidate, consent_version=CONSENT_VERSION, consent_withdrawn_at=None
    )
    assert not has_consent(interview, candidate)
    interview.consent_accepted_at = utc_now()
    assert has_consent(interview, candidate)
    assert not has_consent(interview, uuid4())
    interview.consent_version = "unknown"
    assert not has_consent(interview, candidate)
    interview.consent_version = CONSENT_VERSION
    interview.consent_withdrawn_at = utc_now()
    assert not has_consent(interview, candidate)


@pytest.mark.parametrize("status", ["pending", "starting", "uncertain", "recording", "ending", "failed"])
def test_ready_requires_all_tracks_verified(status):
    assert not verified_tracks({"a": {"kind": "audio", "status": "verified"}, "v": {"kind": "video", "status": status}})


def test_ready_requires_separate_audio_and_video():
    assert not verified_tracks({})
    assert not verified_tracks({"a": {"kind": "audio", "status": "verified"}})
    assert verified_tracks({"a": {"kind": "audio", "status": "verified"}, "v": {"kind": "video", "status": "verified"}})


@pytest.mark.parametrize("metadata", [{"ContentLength": 10}, {"ContentLength": 0, "ServerSideEncryption": "AES256"}])
def test_recording_rejects_plaintext_or_empty_objects(metadata):
    storage = RecordingStorage.__new__(RecordingStorage)
    storage.bucket = "synthetic-recordings"
    storage.client = SimpleNamespace(head_object=lambda **kwargs: metadata)
    with pytest.raises(MediaUnavailable):
        storage._verify_object("synthetic-track")


def test_recording_verifies_encryption_and_positive_size():
    storage = RecordingStorage.__new__(RecordingStorage)
    storage.bucket = "synthetic-recordings"
    storage.client = SimpleNamespace(
        head_object=lambda **kwargs: {"ContentLength": 42, "ServerSideEncryption": "AES256"}
    )
    assert storage._verify_object("synthetic-track") == 42


async def test_egress_pagination_uses_protocol_token_message(monkeypatch):
    pages = [
        api.ListEgressResponse(items=[api.EgressInfo(egress_id="synthetic-1")], next_page_token={"token": "next"}),
        api.ListEgressResponse(items=[api.EgressInfo(egress_id="synthetic-2")]),
    ]
    fetch = AsyncMock(side_effect=pages)

    @asynccontextmanager
    async def client():
        yield SimpleNamespace(egress=SimpleNamespace(list_egress=fetch))

    provider = LiveKitProvider()
    monkeypatch.setattr(provider, "_client", client)
    result = await provider.list_egress("synthetic-room")
    assert [item.egress_id for item in result] == ["synthetic-1", "synthetic-2"]
    assert [call.args[0].page_token.token for call in fetch.await_args_list] == ["", "next"]


@pytest.mark.parametrize("reason", ["missing", "withdrawn", "other_candidate", "old_version", "inactive", "accepted"])
async def test_worker_records_only_candidate_tracks_with_current_consent(monkeypatch, reason):
    from app.interview_media import worker

    candidate = uuid4()
    interview = Interview(
        id=uuid4(),
        tenant_id=uuid4(),
        room_id="synthetic-room",
        interviewer_id=uuid4(),
        media_status="active",
        media_state={},
        room_ended_at=None,
        consent_accepted_at=utc_now(),
        consent_user_id=candidate,
        consent_version=CONSENT_VERSION,
        consent_withdrawn_at=None,
    )
    if reason == "missing":
        interview.consent_accepted_at = None
    elif reason == "withdrawn":
        interview.consent_withdrawn_at = utc_now()
    elif reason == "other_candidate":
        interview.consent_user_id = uuid4()
    elif reason == "old_version":
        interview.consent_version = "unknown"
    result = SimpleNamespace(one_or_none=lambda: (interview, candidate, reason != "inactive"), scalar_one=lambda: True)
    db = SimpleNamespace(execute=AsyncMock(return_value=result), commit=AsyncMock(), refresh=AsyncMock())

    @asynccontextmanager
    async def session():
        yield db

    audio = SimpleNamespace(sid="candidate-audio", source=api.TrackSource.MICROPHONE, type=api.TrackType.AUDIO)
    video = SimpleNamespace(sid="candidate-video", source=api.TrackSource.CAMERA, type=api.TrackType.VIDEO)
    screen = SimpleNamespace(sid="candidate-screen", source=api.TrackSource.SCREEN_SHARE, type=api.TrackType.VIDEO)
    screen_audio = SimpleNamespace(
        sid="screen-audio", source=api.TrackSource.SCREEN_SHARE_AUDIO, type=api.TrackType.AUDIO
    )
    interviewer_video = SimpleNamespace(
        sid="interviewer-video", source=api.TrackSource.CAMERA, type=api.TrackType.VIDEO
    )

    async def start(room, sid, path):
        return api.EgressInfo(
            egress_id=f"egress-{sid}",
            room_name=room,
            status=api.EgressStatus.EGRESS_ACTIVE,
            track=api.TrackEgressRequest(room_name=room, track_id=sid, file=api.DirectFileOutput(filepath=path)),
        )

    provider = SimpleNamespace(
        participants=AsyncMock(
            return_value=[
                SimpleNamespace(
                    identity=participant_identity("candidate", candidate), tracks=[audio, video, screen, screen_audio]
                ),
                SimpleNamespace(
                    identity=participant_identity("interviewer", interview.interviewer_id), tracks=[interviewer_video]
                ),
            ]
        ),
        list_egress=AsyncMock(return_value=[]),
        start_track=AsyncMock(side_effect=start),
        stop_egress=AsyncMock(),
    )
    monkeypatch.setattr(worker, "AsyncSessionLocal", session)
    monkeypatch.setattr(worker.settings, "INTERVIEW_COMPOSITE_ENABLED", False)
    monkeypatch.setattr(worker, "LiveKitProvider", lambda: provider)
    monkeypatch.setattr(worker, "RecordingStorage", lambda: SimpleNamespace(check_bucket=AsyncMock()))
    await worker.reconcile(interview.id)
    if reason == "accepted":
        assert provider.start_track.await_count == 2
        assert {call.args[1] for call in provider.start_track.await_args_list} == {audio.sid, video.sid}
        assert interview.media_state is not None
        assert set(interview.media_state["tracks"]) == {audio.sid, video.sid}
    else:
        provider.start_track.assert_not_awaited()
        assert interview.media_state is not None
        assert not interview.media_state["tracks"]
