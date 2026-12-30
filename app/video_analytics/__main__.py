"""اجرای مستقل نمونه گیری و گزارش زمان ها بدون ذخیره تصاویر."""

import argparse
import json
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path
from threading import Lock

import cv2

from .sampling import Sample, SamplingError, sample_video
from .quality import QualityMonitor, Thresholds
from .movement import MovementTracker
from .pose import UpperBodyTracker


def _measure(frame, row, estimate, pose):
    if estimate is not None and pose is not None and frame.bgr.dtype == "uint8":
        frame = replace(frame, shared_rgb=frame.as_rgb())
    if estimate is not None:
        row.update(estimate(frame))
    if pose is not None:
        row.update(pose(frame))


def report_batch(batch: tuple[Sample, ...], *, estimate=None, pose=None, quality=None, reset=None) -> None:
    timestamps = []
    for frame in batch:
        row = {"index": frame.frame_index, "timestamp_ms": frame.timestamp_ms, "timeline_ms": frame.timeline_ms}
        if frame.presentation is not None:
            row["presentation"] = frame.presentation
        prepared = quality.precheck(frame) if quality is not None else None
        if prepared is not None and prepared[2].shared:
            if estimate is not None:
                row.update(face_status="skipped_quality", head_pose=None, gaze_proxy=None, facial_movement=None)
            if pose is not None:
                row.update(pose_status="skipped_quality", upper_body=None)
        else:
            _measure(frame, row, estimate, pose)
        if quality is not None:
            issues = quality.inspect(frame, row, prepared)
            del prepared
            quality.record(row, issues)
            if reset:
                for name in row["visual_quality"]["unavailable_modules"]:
                    if name in reset:
                        reset[name]()
        timestamps.append(row)
    print(json.dumps({"samples": timestamps}, allow_nan=False))


class ModelSession:
    """دو مدل مستقل از زمان، برای پردازش ترتیبی چند ویدیو در یک پردازش."""

    def __init__(self):
        self._lock = Lock()
        self._stack = None
        self._models = {}

    def __enter__(self):
        if self._stack is not None:
            raise RuntimeError("session_already_open")
        self._stack = ExitStack()
        return self

    def __exit__(self, *exc):
        self._models.clear()
        stack, self._stack = self._stack, None
        if stack is not None:
            stack.__exit__(*exc)

    @contextmanager
    def job(self):
        if self._stack is None or not self._lock.acquire(blocking=False):
            raise RuntimeError("model_session_unavailable")
        try:
            yield self
        finally:
            self._lock.release()

    def get(self, name, path, factory):
        # مسیرها در طول عمر جلسه فقط خواندنی هستند. تغییر فایل نیاز به جلسه تازه دارد.
        if self._stack is None:
            raise RuntimeError("session_not_open")
        info = path.stat()
        key = path.resolve(), info.st_ino, info.st_size, info.st_mtime_ns
        if name not in self._models:
            self._models[name] = key, self._stack.enter_context(factory(path))
        existing, estimate = self._models[name]
        if existing != key:
            raise SamplingError("model_changed")
        return estimate


def main(session=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--fps", type=float, default=3)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--offset-ms", type=float)
    parser.add_argument("--face-model", type=Path, help="مسیر محلی مدل Face Landmarker نسخه ۱")
    parser.add_argument("--pose-model", type=Path, help="مسیر محلی مدل Pose Landmarker Lite نسخه ۱")
    parser.add_argument("--quality-config", type=Path, help="فایل JSON آستانه های اختیاری کیفیت")
    args = parser.parse_args()
    if not 2 <= args.fps <= 5:
        parser.error("نرخ نمونه گیری باید بین ۲ و ۵ باشد")
    cv2.setLogLevel(0)
    try:
        with ExitStack() as stack:
            if session is None:
                session = stack.enter_context(ModelSession())
            stack.enter_context(session.job())
            config = json.loads(args.quality_config.read_text(encoding="utf-8-sig")) if args.quality_config else {}
            try:
                quality = QualityMonitor(args.fps, Thresholds(**config))
            except TypeError as exc:
                raise SamplingError("invalid_quality_config") from exc
            movement = MovementTracker(args.fps)
            body = UpperBodyTracker(args.fps)

            reset = {"facial_movement": movement.reset, "upper_body": body.reset}

            estimate = pose = None

            def consume(batch):
                nonlocal estimate, pose
                if estimate is None and args.face_model is not None:
                    from .face import face_estimator

                    model = session.get("face", args.face_model, face_estimator)
                    estimate = partial(model, movement=movement, quality=quality)
                if pose is None and args.pose_model is not None:
                    from .pose import pose_estimator

                    model = session.get("pose", args.pose_model, partial(pose_estimator, fps=args.fps))
                    pose = partial(model, tracker=body)
                report_batch(batch, estimate=estimate, pose=pose, quality=quality, reset=reset)

            stats = sample_video(
                args.source, consume, fps=args.fps, batch_size=args.batch_size, offset_ms=args.offset_ms
            )
    except SamplingError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    except (ValueError, OSError, cv2.error, RuntimeError, ImportError):
        print('{"error":"invalid_video_or_configuration"}', file=sys.stderr)
        return 1
    print(json.dumps({"summary": {**asdict(stats), "visual_quality": quality.summary()}}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
