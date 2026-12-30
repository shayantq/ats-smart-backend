"""کنترل کیفیت تصویر و شمارش پوشش اندازه گیری در یک عبور از ویدیو."""

import logging
import math
from collections import Counter
from dataclasses import dataclass, fields

import cv2
import numpy as np


@dataclass(frozen=True)
class Thresholds:
    min_height: int = 200
    min_face: int = 48
    dark: float = 35
    bright: float = 225
    contrast: float = 30
    backlight_delta: float = 95
    blur: float = 22
    patch_std: float = 4
    flat_fraction: float = 0.18
    edge: float = 0.01
    yaw: float = 55
    pitch: float = 40
    roll: float = 40
    freeze_ms: float = 2000
    freeze_mean_delta: float = 1.0
    freeze_block_delta: float = 3.0

    def __post_init__(self):
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError("invalid_quality_threshold")
        if not self.dark < self.bright <= 255 or self.edge >= 0.5 or self.flat_fraction > 1:
            raise ValueError("invalid_quality_range")
        if max(self.pitch, self.roll, self.yaw) > 180:
            raise ValueError("invalid_quality_range")
        if not self.freeze_mean_delta <= self.freeze_block_delta <= 255:
            raise ValueError("invalid_quality_range")


def _sharpness(gray):
    return cv2.Laplacian(gray, cv2.CV_32F).var()


def _uniform_cover(face, limits):
    # ناحیه تخت بزرگ با مرز مشخص ممکن است نقاط تخمینی را جابه جا کند.
    # شدت مطلق یا رنگ پوست معیار این آزمون نیست.
    h, w = face.shape
    center = face[h // 5 : h * 9 // 10, w // 6 : w * 5 // 6]
    cells = cv2.resize(center, (60, 60), interpolation=cv2.INTER_AREA).reshape(10, 6, 10, 6)
    flat = cells.std(axis=(1, 3)) < limits.patch_std
    if flat.mean() < limits.flat_fraction:
        return False
    # حداقل یک مستطیل پیوسته با اختلاف روشنایی کم در هر دو جهت
    levels = cells.mean(axis=(1, 3))
    for level in np.unique(np.round(levels[flat] / limits.patch_std)):
        same = flat & (np.abs(levels - level * limits.patch_std) <= limits.patch_std)
        if same.mean() >= limits.flat_fraction and np.any(
            same[1:, 1:] & same[1:, :-1] & same[:-1, 1:] & same[:-1, :-1]
        ):
            return True
    return False


def _face_issues(gray, points, limits, high):
    height, width = gray.shape
    issues = set()
    if points is None or not np.isfinite(points).all():
        return {"invalid_landmarks"}
    low, upper = points.min(axis=0), points.max(axis=0)
    if np.any(low <= limits.edge) or np.any(upper >= 1 - limits.edge):
        issues.add("face_out_of_frame")
    x, y = (np.clip(low, 0, 1) * (width, height)).astype(int)
    end_x, end_y = (np.clip(upper, 0, 1) * (width, height)).astype(int)
    if min(end_x - x, end_y - y) < limits.min_face:
        return issues | {"insufficient_resolution"}
    face = gray[y:end_y, x:end_x]
    median = float(np.median(face))
    textured = cv2.meanStdDev(face)[1].item() > 2 * limits.patch_std
    covered = textured and _uniform_cover(face, limits)
    if covered:
        issues.add("possible_occlusion")
    if not covered and high - median >= limits.backlight_delta and median < 2 * limits.dark:
        issues.add("backlighting")
    p10, p90 = np.percentile(face, [10, 90])
    if p90 < limits.dark:
        issues.add("underexposure")
    if p10 > limits.bright:
        issues.add("overexposure")
    if _sharpness(face) < limits.blur:
        issues.add("blur")
    # پوشش یکنواخت روی محل چشم، بینی یا دهان حتی در صورت تخمین نقاط توسط مدل
    radius = max(3, (end_x - x) // 10)
    for i in (159, 386, 1, 13):
        cx, cy = (points[i] * (width, height)).astype(int)
        patch = gray[max(0, cy - radius) : cy + radius, max(0, cx - radius) : cx + radius]
        if textured and patch.size and patch.std() < limits.patch_std:
            issues.add("possible_occlusion")
            break
    return issues


class FrameIssues(set):
    """علت های مشترک پیش از افزودن ایرادهای موضعی صورت و بدن ثبت می شوند."""

    def __init__(self, shared):
        super().__init__(shared)
        self.shared = frozenset(shared)


class QualityMonitor:
    def __init__(self, fps, limits=Thresholds()):
        self.limits = limits
        self.period_ms = 1000 / fps
        self.anchor = self.last_ms = self.still_since = None
        self.total = self.bad = self.detected = self.intervals = 0
        self.issues = Counter()
        self.module_sums = Counter()
        self.score_sum = 0
        self.inside = False
        self.points = None
        self.at_edge = False

    def locate(self, mesh, origin, shape):
        if len(mesh) != 478:
            self.points = None
            return
        points = np.array([(p.x, p.y) for p in mesh], dtype=float)
        if origin != "full":
            x, y, side = origin
            points = (points * side + (x, y)) / (shape[1], shape[0])
        self.points = points

    def precheck(self, frame):
        limits = self.limits
        issues = set()
        height, width = frame.bgr.shape[:2]
        scale = min(1, 960 / max(width, height))
        gray = cv2.cvtColor(frame.bgr, cv2.COLOR_BGR2GRAY)
        if scale < 1:
            gray = cv2.resize(
                gray, (max(1, round(width * scale)), max(1, round(height * scale))), interpolation=cv2.INTER_AREA
            )
        thumb = cv2.resize(gray, (64, 36), interpolation=cv2.INTER_AREA)
        low, median, high = np.percentile(thumb, [5, 50, 95])
        if min(width, height) < limits.min_height:
            issues.add("insufficient_resolution")
        if median < limits.dark and high < 3 * limits.dark:
            issues.add("underexposure")
        if median > limits.bright and low > 255 - 3 * (255 - limits.bright):
            issues.add("overexposure")
        if high - low < limits.contrast:
            issues.add("poor_lighting")
        if _sharpness(gray) < limits.blur:
            issues.add("blur")
        gap = self.last_ms is not None and frame.timestamp_ms - self.last_ms > 2 * self.period_ms
        # مقایسه با آغاز بازه، تا حرکت آرام یا موضعی در میانگین کل محو نشود.
        probe = cv2.resize(gray, (160, 90), interpolation=cv2.INTER_AREA)
        changed = gap or self.anchor is None
        if not changed and self.anchor is not None:
            delta = cv2.absdiff(probe, self.anchor)
            changed = delta.mean() > limits.freeze_mean_delta or (
                delta.reshape(9, 10, 16, 10).mean(axis=(1, 3)).max() > limits.freeze_block_delta
            )
        if changed:
            self.anchor = probe
            self.still_since = frame.timestamp_ms
        if gap or frame.timestamp_ms - self.still_since >= limits.freeze_ms or cv2.meanStdDev(gray)[1].item() < 1:
            issues.add("camera_interruption")
        self.last_ms = frame.timestamp_ms
        return gray, high, FrameIssues(issues)

    def inspect(self, frame, row, prepared=None):
        limits = self.limits
        gray, high, issues = prepared if prepared is not None else self.precheck(frame)
        points, self.points = self.points, None
        if "face_status" in row:
            if row["face_status"] == "skipped_quality":
                self.at_edge = False
            elif row["face_status"] != "single_face":
                issues.add(row["face_status"])
                if self.at_edge and row["face_status"] == "no_face":
                    issues.add("face_out_of_frame")
                self.at_edge = False
            else:
                if points is not None and gray.shape != frame.bgr.shape[:2]:
                    # فقط برش هایی که در تصویر کوچک جزئیات کافی ندارند با وضوح اصلی سنجیده می شوند.
                    size = np.ptp(points, axis=0) * gray.shape[::-1]
                    if min(size) < limits.min_face + 1:
                        gray = cv2.cvtColor(frame.bgr, cv2.COLOR_BGR2GRAY)
                issues.update(_face_issues(gray, points, limits, high))
                self.at_edge = "face_out_of_frame" in issues
                angles = row["head_pose"]
                if angles and any(abs(angles[k + "_deg"]) > getattr(limits, k) for k in ("yaw", "pitch", "roll")):
                    issues.add("extreme_view_angle")
        if row.get("pose_status") == "multiple_poses":
            issues.add("multiple_poses")
        return issues

    def record(self, row, issues):
        modules = {}
        if "face_status" in row:
            self.detected += int(row["face_status"] == "single_face")
            for name in ("head_pose", "gaze_proxy"):
                modules[name] = int(row[name] is not None) * 100
            movement = row.get("facial_movement")
            ratios = movement["ratios"] if movement else {}
            modules["facial_movement"] = (
                100 * sum(v is not None for v in ratios.values()) / len(ratios) if ratios else 0
            )
        if "pose_status" in row:
            body = row["upper_body"] or {}
            keys = ("shoulder_center", "left_wrist", "right_wrist", "torso_from_vertical_deg")
            modules["upper_body"] = 25 * sum(body.get(k) is not None for k in keys)
        shared = (
            issues.shared
            if isinstance(issues, FrameIssues)
            else issues
            & {
                "blur",
                "poor_lighting",
                "underexposure",
                "overexposure",
                "camera_interruption",
                "insufficient_resolution",
                "missing_measurements",
            }
        )
        invalid = []
        for name in modules:
            local = "multiple_poses" in issues if name == "upper_body" else bool(issues - {"multiple_poses"})
            if shared or local or not modules[name]:
                row[name] = None
                modules[name] = 0
                invalid.append(name)
        if not any(modules.values()):
            issues.add("missing_measurements")
        score = sum(modules.values()) / len(modules) if modules else 0
        self.total += 1
        self.bad += bool(issues)
        self.intervals += bool(issues) and not self.inside
        self.inside = bool(issues)
        self.issues.update(issues)
        self.score_sum += score
        self.module_sums.update(modules)
        row["visual_quality"] = {
            "status": "insufficient_visual_data" if issues else "available",
            "issues": sorted(issues),
            "confidence": round(score, 2),
            "modules": {key: round(value, 2) for key, value in modules.items()},
            "unavailable_modules": invalid,
            "interval_id": self.intervals if issues else None,
        }

    def summary(self):
        if not self.total:
            return None
        ratio = self.bad / self.total
        warn = self.bad * 10 > self.total * 3
        if warn:
            logging.getLogger(__name__).warning("insufficient_visual_data frames=%d total=%d", self.bad, self.total)
        mean = self.score_sum / self.total
        return {
            "single_faces": self.detected,
            "insufficient_frames": self.bad,
            "insufficient_ratio": ratio,
            "intervals": self.intervals,
            "issues": dict(self.issues),
            "module_confidence": {k: round(v / self.total, 2) for k, v in self.module_sums.items()},
            "mean_frame_confidence": round(mean, 2),
            "confidence": round(mean * min(1, (1 - ratio) / 0.7), 2),
            "warning": warn,
        }
