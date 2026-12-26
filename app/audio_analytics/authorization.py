"""Read existing interview consent and provenance, using short transactions."""

from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID

from sqlalchemy import text

from .contracts import Manifest
from .storage import Rejected, object_key

AUTHORIZATION = """
SELECT i.room_id, i.recording_url, i.media_state, i.consent_version,
       i.consent_accepted_at, i.consent_user_id, i.consent_withdrawn_at,
       i.room_ended_at, i.media_status, c.user_id, u.is_active, u.role
FROM interviews AS i
JOIN applications AS a ON a.id = i.application_id AND a.tenant_id = i.tenant_id
JOIN candidates AS c ON c.id = a.candidate_id
JOIN users AS u ON u.id = c.user_id
WHERE i.id = :interview_id AND i.tenant_id = :tenant_id
"""


class RecordingCommitPending(RuntimeError):
    """رویداد ضبط آماده است و تراکنش نهایی هنوز دیده نمی‌شود."""


@asynccontextmanager
async def authorized(engine, event: dict, lock: bool = False):
    try:
        params = {"interview_id": UUID(event["interview_id"]), "tenant_id": UUID(event["tenant_id"])}
    except (ValueError, KeyError, TypeError):
        raise Rejected("invalid_event") from None
    async with engine.begin() as connection:
        await connection.execute(text("SET LOCAL statement_timeout = '5000'"))
        await connection.execute(text("SET LOCAL lock_timeout = '3000'"))
        query = AUTHORIZATION + (" FOR SHARE OF i, a, c, u" if lock else "")
        row = (await connection.execute(text(query), params)).mappings().one_or_none()
        if (
            row is None
            or not row["is_active"]
            or row["role"] != "Candidate"
            or not row["consent_accepted_at"]
            or row["consent_withdrawn_at"] is not None
            or row["consent_user_id"] != row["user_id"]
            or row["consent_version"] != "interview-recording-ai-v1"
            or not row["room_ended_at"]
        ):
            raise Rejected("recording_not_authorized")
        if not lock and row["media_status"] == "closing" and row["recording_url"] is None:
            raise RecordingCommitPending("recording_commit_pending")
        if row["media_status"] not in {"ready", "recorded"} or row["recording_url"] != event.get("recording_url"):
            raise Rejected("recording_not_authorized")
        yield dict(row)


def validate_manifest(event: dict, row: dict, manifest: Manifest, bucket: str) -> str:
    if str(manifest.tenant_id) != event["tenant_id"] or str(manifest.interview_id) != event["interview_id"]:
        raise Rejected("manifest_identity_mismatch")
    if manifest.consent_version != row["consent_version"]:
        raise Rejected("manifest_consent_mismatch")
    try:
        accepted = datetime.fromisoformat(manifest.consent_accepted_at)
    except ValueError:
        raise Rejected("manifest_consent_mismatch") from None
    if accepted != row["consent_accepted_at"]:
        raise Rejected("manifest_consent_mismatch")
    prefix = f"interviews/{manifest.tenant_id.hex}/{manifest.interview_id.hex}/{row['room_id']}/"
    object_key(event["recording_url"], bucket, prefix)
    state = row["media_state"] or {}
    sync = manifest.synchronization
    if (sync.model_dump(mode="json") if sync else None) != state.get("synchronization"):
        raise Rejected("unverified_timing_provenance")
    if sync:
        for segment, track in zip(sync.segments, manifest.tracks):
            bound = state.get("tracks", {}).get(segment.track_id, {})
            if bound.get("key") != track.key or bound.get("egress_id") != segment.egress_id:
                raise Rejected("unverified_track_provenance")
    verified = {t["key"]: t for t in state.get("tracks", {}).values() if t.get("status") == "verified" and t.get("key")}
    if any(t.get("composite_id") for t in verified.values()) and (
        not sync or set(verified) != {t.key for t in manifest.tracks}
    ):
        raise Rejected("incomplete_composite_binding")
    if sum(t.bytes for t in manifest.tracks if t.kind == "audio") > 512 * 1024 * 1024:
        raise Rejected("input_too_large")
    for track in manifest.tracks:
        object_key(f"s3://{bucket}/{track.key}", bucket, prefix)
        source = verified.get(track.key, {})
        if (
            source.get("kind") != track.kind
            or source.get("bytes") != track.bytes
            or source.get("role", "candidate") != track.role
            or source.get("offset_sec") != track.offset_sec
            or source.get("channel", 0) != track.channel
        ):
            raise Rejected("unverified_track_provenance")
    # Future timing producers must commit the same metadata alongside the recording.
    if [t.model_dump() for t in manifest.turns] != state.get("turns", []) or manifest.timing_source != state.get(
        "timing_source", "unavailable"
    ):
        raise Rejected("unverified_timing_provenance")
    return prefix
