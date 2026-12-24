"""مرجع زمانی ترک های ضبط شده، مستقل از زمان ثبت درخواست و عملیات ذخیره سازی."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Ns = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
MAX_ANCHOR_GAP_NS = 60_000_000_000


class TimingModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FileTiming(TimingModel):
    """اطلاعات تشخیصی Egress؛ به تنهایی ساعت پخش نیست."""

    started_at: Ns | None
    ended_at: Ns | None
    duration: Ns | None


class Anchor(TimingModel):
    playback_ns: Ns
    shared_ns: Ns


class MediaClock(TimingModel):
    """فقط از تولیدکننده مورد اعتماد دارای نگاشت زمان رسانه دریافت می‌شود."""

    clock_id: str = Field(min_length=1, max_length=128)
    source: Literal["shared_media_pts", "verified_recorder_clock"]
    uncertainty_ns: Ns
    continuous: bool = Field(strict=True)
    anchors: list[Anchor] = Field(min_length=2, max_length=256)

    @property
    def problem(self):
        first = self.anchors[0]
        if first.playback_ns or not self.continuous:
            return "discontinuous_media"
        sparse = False
        for a, b in zip(self.anchors, self.anchors[1:]):
            if a.playback_ns >= b.playback_ns or a.shared_ns >= b.shared_ns:
                return "nonmonotonic_clock"
            if abs(b.shared_ns - first.shared_ns - b.playback_ns) > self.uncertainty_ns:
                return "clock_drift"
            sparse |= b.playback_ns - a.playback_ns > MAX_ANCHOR_GAP_NS
        if sparse:
            return "sparse_clock_anchors"
        if self.uncertainty_ns >= self.anchors[-1].playback_ns:
            return "insufficient_clock_precision"
        return None


class Segment(TimingModel):
    track_id: str = Field(min_length=1, max_length=128)
    egress_id: str = Field(min_length=1, max_length=128)
    file_timing: FileTiming | None
    media: MediaClock | None


def resolve(segments):
    clocks = [s.media for s in segments]
    if not clocks or any(c is None for c in clocks):
        return None, "missing_media_clock"
    if len({(c.clock_id, c.source) for c in clocks}) != 1:
        return None, "different_clocks"
    problems = {c.problem for c in clocks}
    # خرابی قطعی یک ترک را پشت کمبود نقاط کنترل ترک دیگر پنهان نکنیم.
    for reason in (
        "nonmonotonic_clock",
        "discontinuous_media",
        "clock_drift",
        "insufficient_clock_precision",
        "sparse_clock_anchors",
    ):
        if reason in problems:
            return None, reason
    return min(c.anchors[0].shared_ns for c in clocks), None


class Synchronization(TimingModel):
    timebase: Literal["ns"]
    origin_ns: Ns | None
    status: Literal["unavailable", "synchronized"]
    reason: str | None
    segments: list[Segment] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def consistent(self):
        origin, reason = resolve(self.segments)
        if (self.origin_ns, self.reason, self.status) != (origin, reason, "unavailable" if reason else "synchronized"):
            raise ValueError("inconsistent_media_clock")
        for key in ("track_id", "egress_id"):
            if len({getattr(s, key) for s in self.segments}) != len(self.segments):
                raise ValueError("duplicate_segment")
        return self

    def offset_ns(self, index):
        if self.origin_ns is None:
            return None
        return self.segments[index].media.anchors[0].shared_ns - self.origin_ns


def recording_sync(tracks):
    segments = [
        Segment(track_id=sid, egress_id=t["egress_id"], file_timing=t.get("file_timing"), media=t.get("media_clock"))
        for sid, t in tracks.items()
    ]
    origin, reason = resolve(segments)
    return Synchronization(
        timebase="ns",
        origin_ns=origin,
        status="unavailable" if reason else "synchronized",
        reason=reason,
        segments=segments,
    )
