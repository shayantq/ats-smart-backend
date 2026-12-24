"""شمارش مستقل نمونه های ویدیو در ظرف فایل، بدون رمزگشایی یا فرض نرخ ثابت."""

from .sampling import SamplingError


def _read(stream, n):
    value = stream.read(n)
    if len(value) != n:
        raise SamplingError("video_incomplete")
    return value


def _integer(stream, n):
    if not 1 <= n <= 8:
        raise SamplingError("video_end_unverified")
    return int.from_bytes(_read(stream, n), "big")


def _vint(stream, *, identifier=False):
    first = _integer(stream, 1)
    length = 9 - first.bit_length()
    if length > (4 if identifier else 8):
        raise SamplingError("video_decode_failed")
    value = int.from_bytes(bytes([first]) + _read(stream, length - 1), "big")
    if identifier:
        return value
    value -= 1 << (7 * length)
    return None if value == (1 << (7 * length)) - 1 else value


def _elements(stream, end):
    while stream.tell() < end:
        key = _vint(stream, identifier=True)
        size = _vint(stream)
        if size is None:
            # مرز عنصر نامعلوم بدون فهرست مستقل قابل اثبات نیست.
            raise SamplingError("video_end_unverified")
        stop = stream.tell() + size
        if stop > end:
            raise SamplingError("video_incomplete")
        yield key, stop
        stream.seek(stop)


def _track(stream, end):
    video = None
    for key, stop in _elements(stream, end):
        if key != 0xAE:
            continue
        fields = {}
        for tag, limit in _elements(stream, stop):
            if tag in (0xD7, 0x83):
                fields[tag] = _integer(stream, limit - stream.tell())
        if fields.get(0x83) == 1:
            if video is not None or not fields.get(0xD7):
                raise SamplingError("video_end_unverified")
            video = fields[0xD7]
    return video


def _block(stream, end, video):
    track = _vint(stream)
    if track is None or end - stream.tell() < 4:
        raise SamplingError("video_incomplete")
    if track != video:
        return 0
    flags = _read(stream, 3)[2]
    # فریم نامرئی نمایش داده نمی شود. بسته بندی چند فریم در یک بلوک تایید نشده است.
    if flags & 6:
        raise SamplingError("video_end_unverified")
    return int(not flags & 8)


def _webm(stream, size):
    count = 0
    video = None
    for key, end in _elements(stream, size):
        if key != 0x18538067:
            continue
        for tag, stop in _elements(stream, end):
            if tag == 0x1654AE6B:
                video = _track(stream, stop)
            elif tag == 0x1F43B675:
                if not video:
                    raise SamplingError("video_end_unverified")
                for kind, limit in _elements(stream, stop):
                    if kind == 0xA3:
                        count += _block(stream, limit, video)
                    elif kind == 0xA0:
                        for item, bound in _elements(stream, limit):
                            if item == 0xA1:
                                count += _block(stream, bound, video)
    return count


def _boxes(stream, end):
    while stream.tell() < end:
        start = stream.tell()
        size = _integer(stream, 4)
        kind = _read(stream, 4)
        if size == 1:
            size = _integer(stream, 8)
        stop = start + size if size else end
        if stop > end or stop < stream.tell():
            raise SamplingError("video_incomplete")
        yield kind, stop
        stream.seek(stop)


def _mp4(stream, size):
    # جدول نمونه های ترک ویدیو مستقل از مدت فایل و نرخ متوسط است.
    count = None
    for key, end in _boxes(stream, size):
        if key == b"moof":
            raise SamplingError("video_end_unverified")
        if key != b"moov":
            continue
        for track, stop in _boxes(stream, end):
            if track != b"trak":
                continue
            for media, bound in _boxes(stream, stop):
                if media != b"mdia":
                    continue
                video = False
                samples = None
                for field, limit in _boxes(stream, bound):
                    if field == b"hdlr" and limit - stream.tell() >= 12:
                        video = _read(stream, 12)[8:] == b"vide"
                    elif field == b"minf":
                        samples = _sample_table(stream, limit)
                if video:
                    if count is not None or not samples:
                        raise SamplingError("video_end_unverified")
                    count = samples
    return count


def _sample_table(stream, end):
    for kind, stop in _boxes(stream, end):
        if kind == b"stbl":
            for key, limit in _boxes(stream, stop):
                if key in (b"stsz", b"stz2") and limit - stream.tell() >= 12:
                    _read(stream, 8)
                    return _integer(stream, 4)
    return None


def container_frames(source):
    try:
        with source.open("rb", buffering=262144) as stream:
            size = stream.seek(0, 2)
            stream.seek(0)
            webm = _read(stream, 4) == b"\x1aE\xdf\xa3"
            stream.seek(0)
            count = (_webm if webm else _mp4)(stream, size)
            if not count:
                raise SamplingError("video_end_unverified")
            return count
    except OSError as exc:
        raise SamplingError("video_end_unverified") from exc
