"""اجرای یک ردیف از آزمون کیفیت در کانتینر مستقل با مدل ها و ورودی های فقط خواندنی."""

import contextlib
import csv
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from app.video_analytics.__main__ import main

ROOT = Path("/models/preview")
CGROUP = Path("/sys/fs/cgroup")
EXTRAS = ("overexposure", "blur", "combined", "freeze", "edge", "roll", "two_faces", "low_resolution")


def fixture(source, number, variant):
    dest = "/tmp/sample.mp4"
    if source.name == "portrait.mp4":
        image = cv2.imread("/models/portrait-test.jpg")
        dims = (int(image.shape[1] * 480 / image.shape[0]) // 2 * 2, 480)
        portrait = cv2.resize(image, dims)
        writer = cv2.VideoWriter(dest, cv2.VideoWriter_fourcc(*"mp4v"), 25, dims)
        for i in range(75):
            writer.write(portrait if i < 50 else np.zeros_like(portrait))
        writer.release()
        return dest
    if not variant and not 5 <= number <= 9:
        return str(source)
    cap = cv2.VideoCapture(str(source))
    fps = cap.get(cv2.CAP_PROP_FPS)
    width, height = int(cap.get(3)), int(cap.get(4))
    if not variant:
        cap.set(cv2.CAP_PROP_POS_MSEC, 1000 * (230, 545, 860, 1018, 1176)[number - 5])
    dims = (224, 126) if variant == "low_resolution" else (width, height)
    writer = cv2.VideoWriter(dest, cv2.VideoWriter_fourcc(*"mp4v"), fps, dims)
    assert writer.isOpened()
    for i in range(round(fps * (6 if variant else 15))):
        ok, image = cap.read()
        assert ok
        if variant == "overexposure":
            image = cv2.convertScaleAbs(image, alpha=0.1, beta=228)
        elif variant in ("blur", "combined"):
            image = cv2.GaussianBlur(image, (35, 35), 9)
            if variant == "combined":
                image = cv2.convertScaleAbs(image, alpha=0.1)
        elif variant == "freeze":
            if i == 0:
                first = image.copy()
            image = first
        elif variant == "edge":
            shift = round(width * 0.6 * i / (fps * 6))
            image = cv2.warpAffine(image, np.float32([[1, 0, shift], [0, 1, 0]]), dims)
        elif variant == "roll":
            image = cv2.warpAffine(image, cv2.getRotationMatrix2D((width / 2, height / 2), 55, 1), dims)
        elif variant == "two_faces":
            image = np.hstack([image[:, width // 4 : 3 * width // 4]] * 2)
        elif variant == "low_resolution":
            image = cv2.resize(image, dims)
        writer.write(image)
    cap.release()
    writer.release()
    return dest


class Output:
    def __init__(self):
        self.samples = self.bad = self.detected = 0
        self.last = -1
        self.memory = []
        self.summary = None

    def write(self, line):
        if not line.strip():
            return
        record = json.loads(line)
        if "summary" in record:
            self.summary = record["summary"]
        for row in record.get("samples", []):
            now = row["timestamp_ms"]
            assert now > self.last and row["timeline_ms"] == now + 1250
            self.last = now
            self.samples += 1
            self.detected += row["face_status"] == "single_face"
            quality = row["visual_quality"]
            if quality["status"] == "insufficient_visual_data":
                self.bad += 1
                assert quality["interval_id"]
            unavailable = set(quality["unavailable_modules"])
            assert unavailable == {k for k, v in quality["modules"].items() if v == 0}
            assert all((row[name] is None) == (name in unavailable) for name in quality["modules"])
            if now >= 300000 * (len(self.memory) + 1):
                self.memory.append(round(int((CGROUP / "memory.current").read_text()) / 1048576, 2))


def benchmark(number):
    with (ROOT / "movement-benchmark.csv").open(encoding="utf-8-sig") as file:
        rows = list(csv.reader(file))[1:]
    assert len(rows) == 19 and 1 <= number <= len(rows) + len(EXTRAS)
    variant = EXTRAS[number - 20] if number > 19 else None
    name, scenario, fps = rows[9 if variant else number - 1][:3]
    assert Path(name).name == name
    path = fixture(ROOT / name, number, variant)
    sys.argv = [
        "video",
        path,
        "--fps",
        fps,
        "--offset-ms",
        "1250",
        "--face-model",
        "/models/face_landmarker.task",
        "--pose-model",
        "/models/pose_landmarker_lite.task",
    ]
    output = Output()
    start = time.monotonic()
    with contextlib.redirect_stdout(output):
        assert main() == 0
    elapsed = time.monotonic() - start
    quality = output.summary["visual_quality"]
    assert output.samples == output.summary["frames_sampled"]
    assert (output.bad, output.detected) == (quality["insufficient_frames"], quality["single_faces"])
    assert quality["warning"] == (10 * output.bad > 3 * output.samples)
    print(
        json.dumps(
            dict(
                number=number,
                scenario=variant or scenario,
                fps=int(fps),
                samples=output.samples,
                last_ms=output.last,
                seconds=round(elapsed, 2),
                peak_mib=round(int((CGROUP / "memory.peak").read_text()) / 1048576, 2),
                memory_5min_mib=output.memory,
                **quality,
            )
        )
    )


if __name__ == "__main__":
    benchmark(int(sys.argv[1]))
