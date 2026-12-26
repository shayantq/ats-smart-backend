from types import SimpleNamespace
from unittest.mock import AsyncMock

from livekit import api
import pytest

from app.interview_media import composite
from app.audio_analytics.timing import MediaClock


def test_only_candidate_pair_and_delayed_publish():
    def track(source, kind):
        return api.TrackInfo(sid=str(source), source=source, type=kind)

    mic = track(api.TrackSource.MICROPHONE, api.TrackType.AUDIO)
    video = track(api.TrackSource.CAMERA, api.TrackType.VIDEO)
    other = SimpleNamespace(identity="staff", tracks=[mic, video])
    candidate = SimpleNamespace(
        identity="applicant",
        tracks=[
            mic,
            track(api.TrackSource.SCREEN_SHARE, api.TrackType.VIDEO),
            track(api.TrackSource.SCREEN_SHARE_AUDIO, api.TrackType.AUDIO),
        ],
    )
    assert composite.candidate_pair([other, candidate], "applicant") is None
    assert composite.candidate_pair([other, candidate], "applicant", allow_single=True) == [mic.sid, ""]
    candidate.tracks.append(video)
    assert composite.candidate_pair([other, candidate], "applicant") == [mic.sid, video.sid]
    mic.muted = True
    assert composite.candidate_pair([other, candidate], "applicant", allow_single=True) == ["", video.sid]
    video.muted = True
    assert composite.candidate_pair([other, candidate], "applicant", allow_single=True) is None
    mic.muted = video.muted = False
    candidate.tracks.append(video)
    assert composite.candidate_pair([candidate], "applicant") is None
    assert composite.candidate_pair([candidate], "applicant", allow_single=True) is None


def info(job):
    return api.EgressInfo(
        room_name="room",
        egress_id="eg",
        status=api.EgressStatus.EGRESS_ACTIVE,
        track_composite=api.TrackCompositeEgressRequest(
            room_name="room",
            audio_track_id="a",
            video_track_id="v",
            file_outputs=[api.EncodedFileOutput(filepath=job["key"])],
        ),
    )


@pytest.mark.parametrize("consent,pair", [(False, ["a", "v"]), (True, None), (True, ["a", "next"])])
async def test_stop_on_withdrawal_disconnect_or_replacement(consent, pair):
    job = composite.new_job("prefix/", ["a", "v"])
    provider = AsyncMock()
    await composite.advance(provider, "room", [job], pair, [info(job)], consent)
    provider.stop_egress.assert_awaited_once_with("eg")
    assert job["status"] == "ending"


async def test_unknown_start_waits_until_room_is_gone():
    job = composite.new_job("prefix/", ["a", "v"])
    job["status"] = "uncertain"
    await composite.advance(AsyncMock(), "room", [job], None, [], True)
    assert job["status"] == "uncertain"
    await composite.advance(AsyncMock(), "room", [job], None, [], True, room_missing=True)
    assert job["status"] == "discarded"


async def test_other_room_or_egress_cannot_claim_file():
    job = composite.new_job("prefix/", ["a", "v"])
    event = info(job)
    assert not composite.matches(event, "different", job)
    job["egress_id"] = "different"
    assert not composite.matches(event, "room", job)
    job["egress_id"] = "eg"
    event.status = api.EgressStatus.EGRESS_COMPLETE
    event.file_results.add(filename="wrong.mp4")
    await composite.advance(AsyncMock(), "room", [job], None, [event], True)
    assert job["status"] == "discarded"


def test_long_media_clock_keeps_offset_and_end():
    clock = MediaClock.model_validate(composite.clock("interview", 21_333_333, 7199_555_555_555))
    assert clock.problem is None
    assert clock.anchors[0].shared_ns == 21_333_333
    assert clock.anchors[-1].shared_ns == 7199_576_888_888
    assert len(clock.anchors) <= 256


async def test_discontinuous_file_is_not_mapped(monkeypatch):
    def invalid(*args):
        raise ValueError("invalid_composite_clock")

    monkeypatch.setattr(composite, "materialize", invalid)
    jobs = [{"status": "complete"}]
    assert not await composite.prepare(None, jobs, "prefix/", "id")
    assert jobs[0]["status"] == "invalid"
