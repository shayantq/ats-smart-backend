"""حرکت دوبعدی بالاتنه در مختصات تصویر، با مبدأ گوشه بالا و چپ."""

import hashlib
import math
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from .sampling import Sample, SamplingError

# https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task
MODEL_SHA256 = "59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a"


def _point(landmark, width, height):
    if not all(value is not None and 0.5 <= value <= 1 for value in (landmark.presence, landmark.visibility)):
        return None
    if not (0 <= landmark.x <= 1 and 0 <= landmark.y <= 1):
        return None
    return np.array([landmark.x * width, landmark.y * height])


def _motion(current, previous, seconds):
    if current is None:
        return None
    result = {"x_px": float(current[0]), "y_px": float(current[1]), "delta_px": None, "speed_px_s": None}
    if previous is not None:
        delta = current - previous
        result.update(delta_px=delta.tolist(), speed_px_s=float(np.linalg.norm(delta)) / seconds)
    return result


class UpperBodyTracker:
    """فقط مختصات نمونه قبلی نگه داشته می شود. راست و چپ مربوط به خود فرد است."""

    def __init__(self, fps):
        self.max_gap_ms = 1500 / fps
        self.reset()

    def reset(self):
        self.previous = {}
        self.last_ms = None
        self.anchor = None

    def measure(self, poses, width, height, timestamp_ms):
        if len(poses) != 1:
            self.reset()
            return {"pose_status": "multiple_poses" if poses else "no_pose", "upper_body": None}

        landmarks = poses[0]
        left, right, wrist_l, wrist_r, hip_l, hip_r = (
            _point(landmarks[i], width, height) for i in (11, 12, 15, 16, 23, 24)
        )
        center = tilt = span = torso = None
        if left is not None and right is not None and np.linalg.norm(right - left) >= 2:
            center = (left + right) / 2
            span = float(np.linalg.norm(right - left))
            # شیب خط شانه نسبت به افق، مثبت در جهت ساعتگرد تصویر
            dx, dy = right - left
            tilt = (math.degrees(math.atan2(dy, dx)) + 90) % 180 - 90
            if hip_l is not None and hip_r is not None:
                dx, dy = center - (hip_l + hip_r) / 2
                if math.hypot(dx, dy) >= 2:
                    torso = math.degrees(math.atan2(dx, -dy))

        # بدون اتصال مکانی دو شانه، مختصات فعلی معتبر است ولی سرعت قابل محاسبه نیست.
        continuous = False
        if (
            center is not None
            and left is not None
            and right is not None
            and span is not None
            and self.anchor is not None
        ):
            old_span, old_axis, shape = self.anchor
            continuous = (
                shape == (width, height)
                and 0 < timestamp_ms - self.last_ms <= self.max_gap_ms
                and 0.7 <= span / old_span <= 1.4
                and np.linalg.norm(center - self.previous["shoulder_center"]) <= old_span * 0.6
                and (right - left) @ old_axis >= 0.7 * span * old_span
            )
        if not continuous:
            self.reset()
        seconds = (timestamp_ms - self.last_ms) / 1000 if continuous else None
        points = {"shoulder_center": center, "left_wrist": wrist_l, "right_wrist": wrist_r}
        body = {
            "interval_ms": seconds * 1000 if seconds is not None else None,
            "shoulder_tilt_deg": tilt,
            "shoulder_width_px": span,
            "torso_from_vertical_deg": torso,
        }
        for key, point in points.items():
            body[key] = _motion(point, self.previous.get(key), seconds)
        for key in ("left_wrist", "right_wrist"):
            # سهم جابه جایی مرکز شانه ها از حرکت مچ کم می شود.
            wrist = body[key]
            if wrist is None:
                continue
            wrist["relative_speed_px_s"] = None
            shoulder = body["shoulder_center"]
            if seconds is not None and wrist["delta_px"] is not None and shoulder and shoulder["delta_px"] is not None:
                relative = np.subtract(wrist["delta_px"], shoulder["delta_px"])
                wrist["relative_speed_px_s"] = float(np.linalg.norm(relative)) / seconds
        if center is not None and left is not None and right is not None and span is not None:
            self.previous = points
            self.last_ms = timestamp_ms
            self.anchor = span, right - left, (width, height)
        return {"pose_status": "single_pose", "upper_body": body}


@contextmanager
def pose_estimator(model_path: Path, fps: float, *, tracker=None):
    import mediapipe as mp

    with model_path.open("rb") as model:
        if hashlib.file_digest(model, "sha256").hexdigest() != MODEL_SHA256:
            raise SamplingError("invalid_pose_model")
    vision = mp.tasks.vision
    options = vision.PoseLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path=str(model_path)),
        running_mode=vision.RunningMode.IMAGE,
        num_poses=2,
    )
    with vision.PoseLandmarker.create_from_options(options) as detector:
        tracker = tracker or UpperBodyTracker(fps)

        def estimate(frame: Sample, *, tracker=tracker):
            rgb = frame.as_rgb()
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            result = detector.detect(image)
            return tracker.measure(result.pose_landmarks, rgb.shape[1], rgb.shape[0], frame.timestamp_ms)

        yield estimate
