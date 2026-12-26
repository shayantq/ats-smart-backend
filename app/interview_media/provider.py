"""ارتباط محدود به اتاق و ترک مشخص با سرویس LiveKit."""

import json
from datetime import timedelta
from urllib.parse import urlsplit

import aiohttp
from livekit import api

from app.core.config import settings


class MediaUnavailable(RuntimeError):
    """پیکربندی یا سرویس ضبط برای عملیات مورد نظر آماده نیست."""


def video_configured() -> bool:
    if not settings.INTERVIEW_VIDEO_ENABLED:
        return False
    internal = urlsplit(settings.INTERVIEW_LIVEKIT_URL)
    public = urlsplit(settings.INTERVIEW_LIVEKIT_PUBLIC_URL)
    local = settings.ENVIRONMENT == "development" and public.hostname in {"localhost", "127.0.0.1", "::1"}
    return bool(
        settings.INTERVIEW_LIVEKIT_API_KEY
        and len(settings.INTERVIEW_LIVEKIT_API_SECRET) >= 32
        and internal.hostname
        and internal.scheme in {"http", "https", "ws", "wss"}
        and public.hostname
        and not (internal.username or public.username or public.query or public.fragment)
        and (public.scheme == "wss" or (local and public.scheme == "ws"))
    )


def _verifier() -> api.TokenVerifier:
    if not video_configured():
        raise MediaUnavailable("video_unavailable")
    return api.TokenVerifier(
        settings.INTERVIEW_LIVEKIT_API_KEY, settings.INTERVIEW_LIVEKIT_API_SECRET, leeway=timedelta(0)
    )


def room_token(room: str, identity: str, tenant_id: str, interview_id: str) -> str:
    if not video_configured():
        raise MediaUnavailable("video_unavailable")
    return (
        api.AccessToken(settings.INTERVIEW_LIVEKIT_API_KEY, settings.INTERVIEW_LIVEKIT_API_SECRET)
        .with_identity(identity)
        .with_metadata(json.dumps({"tenant_id": tenant_id, "interview_id": interview_id}))
        .with_ttl(timedelta(seconds=settings.INTERVIEW_ROOM_TOKEN_TTL_SECONDS))
        .with_grants(
            api.VideoGrants(
                room=room,
                room_join=True,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=False,
                can_publish_sources=["camera", "microphone", "screen_share"],
                can_update_own_metadata=False,
            )
        )
        .to_jwt()
    )


def verify_room_token(token: str, room: str, identity: str, tenant_id: str, interview_id: str) -> bool:
    try:
        claims = _verifier().verify(token)
        return bool(
            claims.identity == identity
            and claims.video
            and claims.video.room_join
            and claims.video.room == room
            and json.loads(claims.metadata) == {"tenant_id": tenant_id, "interview_id": interview_id}
        )
    except Exception:
        return False


def receive_webhook(body: bytes, authorization: str):
    return api.WebhookReceiver(_verifier()).receive(body.decode("utf-8"), authorization.removeprefix("Bearer "))


class LiveKitProvider:
    def _client(self):
        if not video_configured():
            raise MediaUnavailable("video_unavailable")
        # شروع Egress پس از پاسخ نامطمئن نباید به‌طور پنهان دوباره ارسال شود.
        return api.LiveKitAPI(
            settings.INTERVIEW_LIVEKIT_URL,
            settings.INTERVIEW_LIVEKIT_API_KEY,
            settings.INTERVIEW_LIVEKIT_API_SECRET,
            timeout=aiohttp.ClientTimeout(total=12),
            failover=False,
        )

    async def create_room(self, room: str):
        async with self._client() as client:
            return await client.room.create_room(
                api.CreateRoomRequest(name=room, empty_timeout=600, departure_timeout=120, max_participants=2)
            )

    async def participants(self, room: str):
        async with self._client() as client:
            try:
                return (await client.room.list_participants(api.ListParticipantsRequest(room=room))).participants
            except api.TwirpError as error:
                if error.code == api.TwirpErrorCode.NOT_FOUND:
                    return None
                raise

    async def delete_room(self, room: str) -> None:
        async with self._client() as client:
            try:
                await client.room.delete_room(api.DeleteRoomRequest(room=room))
            except api.TwirpError as error:
                if error.code != api.TwirpErrorCode.NOT_FOUND:
                    raise

    async def list_egress(self, room: str):
        async with self._client() as client:
            items = []
            cursor = ""
            while True:
                request = api.ListEgressRequest(room_name=room)
                request.page_token.token = cursor
                page = await client.egress.list_egress(request)
                items.extend(page.items)
                next_cursor = page.next_page_token.token
                if not next_cursor or next_cursor == cursor:
                    return items
                cursor = next_cursor

    async def start_composite(self, room: str, audio: str, video: str, path: str):
        if audio == video:
            raise MediaUnavailable("invalid_candidate_pair")
        output = api.EncodedFileOutput(
            file_type=api.EncodedFileType.MP4,
            filepath=path,
            disable_manifest=True,
            s3=api.S3Upload(
                bucket=settings.INTERVIEW_RECORDING_S3_BUCKET,
                endpoint=settings.INTERVIEW_RECORDING_S3_ENDPOINT,
                region=settings.INTERVIEW_RECORDING_S3_REGION,
                access_key=settings.INTERVIEW_RECORDING_S3_ACCESS_KEY,
                secret=settings.INTERVIEW_RECORDING_S3_SECRET_KEY,
                force_path_style=bool(settings.INTERVIEW_RECORDING_S3_ENDPOINT),
            ),
        )
        async with self._client() as client:
            return await client.egress.start_track_composite_egress(
                api.TrackCompositeEgressRequest(
                    room_name=room,
                    audio_track_id=audio,
                    video_track_id=video,
                    file_outputs=[output],
                    advanced=api.EncodingOptions(
                        width=640,
                        height=360,
                        framerate=24,
                        video_codec=api.VideoCodec.H264_MAIN,
                        video_bitrate=800,
                        key_frame_interval=2,
                        audio_codec=api.AudioCodec.AAC,
                        audio_frequency=48000,
                        audio_bitrate=96,
                    ),
                )
            )

    async def start_track(self, room: str, track_id: str, path: str):
        async with self._client() as client:
            return await client.egress.start_track_egress(
                api.TrackEgressRequest(
                    room_name=room,
                    track_id=track_id,
                    file=api.DirectFileOutput(
                        filepath=path,
                        disable_manifest=True,
                        s3=api.S3Upload(
                            bucket=settings.INTERVIEW_RECORDING_S3_BUCKET,
                            endpoint=settings.INTERVIEW_RECORDING_S3_ENDPOINT,
                            region=settings.INTERVIEW_RECORDING_S3_REGION,
                            access_key=settings.INTERVIEW_RECORDING_S3_ACCESS_KEY,
                            secret=settings.INTERVIEW_RECORDING_S3_SECRET_KEY,
                            force_path_style=bool(settings.INTERVIEW_RECORDING_S3_ENDPOINT),
                        ),
                    ),
                )
            )

    async def stop_egress(self, egress_id: str) -> None:
        async with self._client() as client:
            try:
                await client.egress.stop_egress(api.StopEgressRequest(egress_id=egress_id))
            except api.TwirpError as error:
                if error.code not in {api.TwirpErrorCode.NOT_FOUND, api.TwirpErrorCode.FAILED_PRECONDITION}:
                    raise
