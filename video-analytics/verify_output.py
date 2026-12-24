"""اعتبارسنجی محلی خط خروجی دو مدل، بدون نگهداری ویدیو یا سری زمانی طولانی."""

import contextlib
import gc
import io
import json
import logging
import math
import os
import sys
import time
from collections import Counter
from pathlib import Path

import cv2

from app.video_analytics.__main__ import ModelSession, main

ROOT = Path("/models/preview")
OUT = Path("/results")
CGROUP = Path("/sys/fs/cgroup")
SCHEMA = json.loads(Path("/check/output.schema.json").read_text())["oneOf"]
MODULES = ("head_pose", "gaze_proxy", "facial_movement", "upper_body")


def validate(value, rule):
    """کنترل زیرمجموعه استفاده شده از قرارداد هر خط خروجی."""
    kind = rule["type"]
    if isinstance(kind, list):
        if value is None and "null" in kind:
            return
        kind = kind[0]
    if kind == "object":
        assert type(value) is dict and set(rule.get("required", [])) <= value.keys()
        for key, item in value.items():
            child = rule.get("properties", {}).get(key, rule["additionalProperties"])
            assert child, key
            validate(item, child)
    elif kind == "array":
        assert type(value) is list and rule.get("minItems", 0) <= len(value) <= rule.get("maxItems", math.inf)
        for item in value:
            validate(item, rule["items"])
    elif kind == "string":
        assert type(value) is str and ("enum" not in rule or value in rule["enum"])
    elif kind == "boolean":
        assert type(value) is bool
    else:
        assert kind in ("integer", "number")
        assert type(value) is int or (type(value) is float and kind == "number")
        assert math.isfinite(value) and rule.get("minimum", -math.inf) <= value <= rule.get("maximum", math.inf)


def memory():
    fields = {}
    for line in Path("/proc/self/status").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in ("VmRSS", "VmHWM", "RssAnon"):
            fields[key] = round(int(value.split()[0]) / 1024, 2)
        elif key == "Threads":
            fields[key] = int(value)
    for name in ("memory.current", "memory.peak"):
        fields[name] = round(int((CGROUP / name).read_text()) / 1048576, 2)
    fields["fds"] = len(os.listdir("/proc/self/fd"))
    return fields


def emit(**data):
    with (OUT / "checks.jsonl").open("a") as out:
        print(json.dumps(dict(pid=os.getpid(), **data), allow_nan=False), file=out)


class Stream:
    def __init__(self, name):
        self.name = name
        self.summary = None
        self.n = self.bad = self.batches = self.intervals = self.detected = 0
        self.idx = self.last = -1
        self.last_bad = False
        self.tick = self.total = self.peak = 0
        self.counts = Counter()
        self.causes = Counter()
        self.status = Counter()
        self.start = time.monotonic()

    def write(self, line):
        if not line.strip():
            return
        assert self.summary is None
        if self.name == "example":
            with (OUT / "example.ndjson").open("a") as out:
                print(line.strip(), file=out)
        record = json.loads(line)
        if "summary" in record:
            validate(record, SCHEMA[1])
            self.summary = record["summary"]
            return
        validate(record, SCHEMA[0])
        self.batches += 1
        for row in record["samples"]:
            now = row["timestamp_ms"]
            assert row["index"] > self.idx and now > self.last and row["timeline_ms"] == now + 1250
            for key in ("upper_body", "facial_movement"):
                dt = (row[key] or {}).get("interval_ms")
                if dt is not None:
                    assert self.last >= 0 and math.isclose(dt, now - self.last, abs_tol=0.001)
            self.last, self.idx = now, row["index"]
            self.n += 1
            q = row["visual_quality"]
            missing = {key for key in MODULES if row[key] is None}
            assert missing == set(q["unavailable_modules"]) == {k for k, v in q["modules"].items() if v == 0}
            assert abs(sum(q["modules"].values()) / 4 - q["confidence"]) < 0.011
            self.total += q["confidence"]
            self.status[row["face_status"]] += 1
            self.detected += row["face_status"] == "single_face"
            self.counts.update(k for k in MODULES if k not in missing)
            if row["upper_body"] and not row["head_pose"]:
                self.counts["body_without_head"] += 1
            if row["head_pose"] and not row["upper_body"]:
                self.counts["head_without_body"] += 1
            bad = bool(q["issues"])
            assert bad == (q["status"] == "insufficient_visual_data")
            self.bad += bad
            self.intervals += bad and not self.last_bad
            assert q["interval_id"] == (self.intervals if bad else None)
            self.last_bad = bad
            assert len(q["issues"]) == len(set(q["issues"]))
            self.causes.update(q["issues"])
            if now >= self.tick:
                self.tick += 60000
                stats = memory()
                self.peak = max(self.peak, stats["VmRSS"])
                emit(run=self.name, at_ms=now, elapsed=round(time.monotonic() - self.start, 2), **stats)

    def verify(self, warned):
        s = self.summary
        assert self.n == s["frames_sampled"] and self.batches == s["batches"] and self.idx < s["frames_read"]
        q = s["visual_quality"]
        assert q["single_faces"] == self.detected and q["intervals"] == self.intervals
        assert q["insufficient_frames"] == self.bad and q["issues"] == self.causes
        assert q["warning"] == warned == (10 * self.bad > 3 * self.n)
        ratio = self.bad / self.n
        assert q["insufficient_ratio"] == ratio
        assert abs(self.total / self.n - q["mean_frame_confidence"]) < 0.011
        assert abs(self.total / self.n * min(1, (1 - ratio) / 0.7) - q["confidence"]) < 0.011


def run(name, source, fps=2, *, session=None):
    cap = cv2.VideoCapture(str(source), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 1])
    try:
        dims = [int(cap.get(k)) for k in (3, 4)]
        expected = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    finally:
        cap.release()
    sys.argv = [
        "video",
        str(source),
        "--fps",
        str(fps),
        "--offset-ms",
        "1250",
        "--face-model",
        "/models/face_landmarker.task",
        "--pose-model",
        "/models/pose_landmarker_lite.task",
    ]
    emit(run=name, start=True, dimensions=dims, expected=expected, **memory())
    err = io.StringIO()
    logger = logging.getLogger("app.video_analytics.quality")
    warning = io.StringIO()
    handler = logging.StreamHandler(warning)
    logger.addHandler(handler)
    sink = Stream(name)
    try:
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(err):
            code = main(session)
    finally:
        logger.removeHandler(handler)
    elapsed = time.monotonic() - sink.start
    warned = "insufficient_visual_data" in warning.getvalue()
    error = None
    if code:
        assert sink.summary is None
        record = json.loads(next(line for line in err.getvalue().splitlines() if line.startswith('{"error"')))
        validate(record, SCHEMA[2])
        error = record["error"]
    else:
        sink.verify(warned)
    emit(
        run=name,
        done=True,
        code=code,
        error=error,
        seconds=round(elapsed, 2),
        samples=sink.n,
        last_ms=sink.last,
        last_index=sink.idx,
        insufficient=sink.bad,
        single=sink.detected,
        sampled_peak=sink.peak,
        available=sink.counts,
        issues=sink.causes,
        statuses=sink.status,
        warned=warned,
        summary=sink.summary,
        **memory(),
    )
    if name == "damaged":
        assert code and error in {"video_incomplete", "video_decode_failed", "video_end_unverified"}


def fixture(damaged):
    cap = cv2.VideoCapture(str(ROOT / "m4-baseline.mp4"))
    path = Path("/tmp/fixture.mp4")
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (640, 360))
    try:
        assert writer.isOpened()
        for _ in range(40 if damaged else 4):
            ok, frame = cap.read()
            assert ok
            writer.write(frame)
    finally:
        writer.release()
        cap.release()
    if damaged:
        data = path.read_bytes()
        end = data.index(b"moov") - 4
        middle = (data.index(b"mdat") + 4 + end) // 2
        path.write_bytes(data[:middle] + bytes(end - middle) + data[end:])
    return path


def verify(session):
    assert __debug__ and not (OUT / "checks.jsonl").exists()
    assert int((CGROUP / "memory.max").read_text()) == 512 * 1048576
    quota, period = map(int, (CGROUP / "cpu.max").read_text().split())
    assert quota == period
    for case in sys.argv[1:]:
        if case in ("example", "damaged"):
            run(case, fixture(case == "damaged"), 5, session=session)
        elif case == "strategy":
            source = ROOT / "strategy.webm"
            assert source.stat().st_size == 65604923
            run(case, source, 3, session=session)
        elif case in ("30", "60"):
            source = ROOT / f"accept{case}.webm"
            size = {"30": 304543644, "60": 541474806}[case]
            deadline = time.monotonic() + 1800
            while source.stat().st_size < size and time.monotonic() < deadline:
                time.sleep(5)
            assert source.stat().st_size == size
            run(case, source, session=session)
        else:
            assert case in ("occluded", "backlit", "lost", "dark", "baseline")
            run(case, ROOT / f"m4-{case}.mp4", 3, session=session)


if __name__ == "__main__":
    with ModelSession() as models:
        verify(models)
    emit(finished=True, **memory())
    emit(after_gc=gc.collect(), **memory())
