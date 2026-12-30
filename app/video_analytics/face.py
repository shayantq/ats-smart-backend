"""اندازه گیری تک فریم در دستگاه مختصات دوربین، بدون نگهداری تصویر یا مش صورت."""

import hashlib
import math
from contextlib import contextmanager
from pathlib import Path

import cv2
import numpy as np

from .sampling import Sample, SamplingError

# https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task
MODEL_SHA256 = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"


def head_angles(matrix):
    """چرخش فعال Rz @ Ry @ Rx با محورهای راست، بالا و سمت دوربین در MediaPipe."""
    transform = np.asarray(matrix, dtype=float)
    if transform.shape != (4, 4) or not np.isfinite(transform).all():
        return None
    linear = transform[:3, :3]
    if np.linalg.det(linear) <= 0:
        return None
    # حذف مقیاس از تبدیل مش مرجع به چهره مشاهده شده
    u, scales, vt = np.linalg.svd(linear)
    if scales[-1] < 1e-6 * scales[0]:
        return None
    rotation = u @ vt
    horizontal = math.hypot(rotation[0, 0], rotation[1, 0])
    if horizontal < 1e-6:
        return None
    return {
        "pitch_deg": math.degrees(math.atan2(rotation[2, 1], rotation[2, 2])),
        "yaw_deg": math.degrees(math.atan2(-rotation[2, 0], horizontal)),
        "roll_deg": math.degrees(math.atan2(rotation[1, 0], rotation[0, 0])),
    }


def gaze_proxy(landmarks, width, height):
    """جابه جایی نسبی عنبیه در قاب هر چشم، مثبت به راست و پایین تصویر قبل از چرخش سر."""
    if len(landmarks) < 478:
        return None
    offsets = []
    for indices in ((33, 133, 159, 145, 468), (362, 263, 386, 374, 473)):
        points = np.array([(landmarks[i].x, landmarks[i].y) for i in indices], dtype=float)
        if not np.isfinite(points).all() or np.any((points < 0) | (points > 1)):
            return None
        left, right, top, bottom, iris = points * (width, height)
        axis = right - left
        span = np.linalg.norm(axis)
        if span < 2:
            return None
        axis /= span
        down = np.array([-axis[1], axis[0]])
        opening = (bottom - top) @ down
        if opening < max(1.0, 0.1 * span):
            return None
        x = (iris - left) @ axis / span - 0.5
        y = (iris - top) @ down / opening - 0.5
        if abs(x) > 0.5 or abs(y) > 0.5:
            return None
        offsets.append((x, y))
    dx, dy = np.mean(offsets, axis=0)
    return {"horizontal_ratio": float(dx), "vertical_ratio": float(dy)}


def measure_face(result, width, height):
    faces = result.face_landmarks
    if len(faces) != 1:
        return {"face_status": "multiple_faces" if faces else "no_face", "head_pose": None, "gaze_proxy": None}
    matrices = result.facial_transformation_matrixes
    return {
        "face_status": "single_face",
        "head_pose": head_angles(matrices[0]) if len(matrices) == 1 else None,
        "gaze_proxy": gaze_proxy(faces[0], width, height),
    }


def _tiles(width, height):
    """پوشش کل تصویر با مربع های همپوشان و تعداد محدود برای قاب های بسیار عریض."""
    side = min(width, height) * 2 // 3
    if side < 160:
        return
    cols = min(6, math.ceil((width - side) / (0.6 * side)) + 1)
    rows = min(6, math.ceil((height - side) / (0.6 * side)) + 1)
    for y in np.linspace(0, height - side, rows, dtype=int):
        for x in np.linspace(0, width - side, cols, dtype=int):
            yield int(x), int(y), side


def _tile_measurement(rgb, detect, *, on_mesh=None):
    # مختصات قاب اصلی فقط برای تطبیق تشخیص های تکراری در نواحی همپوشان است.
    height, width = rgb.shape[:2]
    best = None
    best_origin = None
    best_margin = 0
    first_box = None
    ambiguous = False
    for x, y, side in _tiles(width, height):
        tile = rgb[y : y + side, x : x + side]
        if side > 512:
            tile = cv2.resize(tile, (512, 512), interpolation=cv2.INTER_AREA)
        result = detect(np.ascontiguousarray(tile))
        if not result.face_landmarks:
            continue
        if len(result.face_landmarks) > 1:
            return measure_face(result, side, side)
        points = np.array([(p.x, p.y) for p in result.face_landmarks[0]])
        if not points.size or not np.isfinite(points).all():
            continue
        lo, hi = points.min(axis=0), points.max(axis=0)
        margin = min(lo.min(), 1 - hi.max())
        if margin <= 0 or np.min(hi - lo) * side < 32:
            continue
        box = (lo * side + (x, y), hi * side + (x, y))
        if first_box is not None:
            a, b = first_box
            c, d = box
            overlap = np.maximum(0, np.minimum(b, d) - np.maximum(a, c))
            union = np.prod(b - a) + np.prod(d - c) - np.prod(overlap)
            if not np.all(overlap):
                return {
                    "face_status": "multiple_faces",
                    "face_reason": "conflicting_tiles",
                    "head_pose": None,
                    "gaze_proxy": None,
                }
            if np.prod(overlap) / union < 0.5:
                ambiguous = True
        else:
            first_box = box
        if margin > best_margin:
            best_margin = margin
            best = result
            best_origin = (x, y, side)
    if ambiguous:
        return {
            "face_status": "ambiguous_face",
            "face_reason": "conflicting_tiles",
            "head_pose": None,
            "gaze_proxy": None,
        }
    if best is None or best_origin is None:
        return {"face_status": "no_face", "head_pose": None, "gaze_proxy": None}
    side = best_origin[2]
    if on_mesh is not None:
        on_mesh(best.face_landmarks[0], side, side, best_origin)
    # زاویه ها بر مبنای دوربین مجازی همین قاب محاسبه می شوند.
    return {**measure_face(best, side, side), "face_source": "tile"}


@contextmanager
def face_estimator(model_path: Path, *, movement=None, quality=None):
    import mediapipe as mp

    with model_path.open("rb") as model:
        if hashlib.file_digest(model, "sha256").hexdigest() != MODEL_SHA256:
            raise SamplingError("invalid_face_model")
    vision = mp.tasks.vision
    # پردازش مستقل هر تصویر، بدون انتقال موقعیت قبلی به فریم بعد از قطع تصویر
    options = vision.FaceLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path=str(model_path)),
        running_mode=vision.RunningMode.IMAGE,
        num_faces=2,
        output_facial_transformation_matrixes=True,
    )
    with vision.FaceLandmarker.create_from_options(options) as detector:

        def detect(rgb):
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            return detector.detect(image)

        def estimate(frame: Sample, *, movement=movement, quality=quality):
            rgb = frame.as_rgb()
            result = detect(rgb)
            metrics = None

            def observe(mesh, width, height, origin):
                nonlocal metrics
                if quality is not None:
                    quality.locate(mesh, origin, frame.bgr.shape[:2])
                if movement is not None:
                    metrics = movement.update(mesh, width, height, frame.timestamp_ms, origin)

            if not result.face_landmarks:
                row = _tile_measurement(rgb, detect, on_mesh=observe)
            else:
                row = measure_face(result, rgb.shape[1], rgb.shape[0])
                if len(result.face_landmarks) == 1:
                    observe(result.face_landmarks[0], rgb.shape[1], rgb.shape[0], "full")
            if movement is not None:
                if row["face_status"] != "single_face":
                    movement.update(None, 0, 0, frame.timestamp_ms, None)
                row["facial_movement"] = metrics
            return row

        yield estimate
