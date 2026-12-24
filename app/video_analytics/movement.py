"""جابجایی های دوبعدی نسبت به محور چشم ها. فقط نمونه های متوالی معتبر مقایسه می شوند."""

import math

import numpy as np


def geometry(mesh, width, height):
    """فاصله ها بر حسب فاصله دو گوشه بیرونی چشم، بازشدگی چشم بر حسب عرض خودش."""
    if len(mesh) != 478:
        return None
    try:
        xy = np.array([(p.x, p.y) for p in mesh], dtype=float)
    except (AttributeError, TypeError, ValueError):
        return None
    if xy.shape != (478, 2):
        return None
    xy *= (width, height)

    def usable(*indices):
        points = xy[list(indices)]
        return bool(np.all((points >= 0) & (points <= (width, height))))

    if not usable(33, 263, 133, 362, 1):
        return None
    baseline = xy[263] - xy[33]
    span = float(np.linalg.norm(baseline))
    if span < 20:
        return None
    ex = baseline / span
    ey = np.array([-ex[1], ex[0]])
    center = (xy[33] + xy[263]) / 2
    local = (xy - center) @ np.column_stack((ex, ey)) / span
    if not -0.5 < local[133, 0] < local[362, 0] < 0.5 or not 0 < local[1, 1] < 1:
        return None
    values = {}
    for side, a, b, top, bottom, brow in (
        ("right", 33, 133, 159, 145, (70, 105, 107)),
        ("left", 362, 263, 386, 374, (336, 334, 300)),
    ):
        eye_width = local[b, 0] - local[a, 0]
        if eye_width < 0.12:
            return None
        opening = (local[bottom, 1] - local[top, 1]) / eye_width
        eye_y = (local[a, 1] + local[b, 1]) / 2
        rise = eye_y - local[list(brow), 1].mean()
        values[side + "_eye_opening"] = float(opening) if usable(top, bottom) and 0 <= opening <= 0.8 else None
        values[side + "_brow_height"] = float(rise) if usable(*brow) and 0 < rise < 0.6 else None

    gap = local[14, 1] - local[13, 1]
    mouth_width = local[291, 0] - local[61, 0]
    jaw = local[152, 1] - local[1, 1]
    values["lip_gap"] = float(gap) if usable(13, 14) and 0 <= gap < 0.8 else None
    values["lip_width"] = float(mouth_width) if usable(61, 291) and 0 < mouth_width < 1.2 else None
    values["chin_to_nose_vertical"] = float(jaw) if usable(152) and 0 < jaw < 1.8 else None
    return values, center, span, ex


class MovementTracker:
    """شمارش چرخه های مشاهده شده باز، بسته، باز در بخش پیوسته، بدون پر کردن فاصله ها."""

    def __init__(self, fps):
        self.fps = fps
        self.max_gap_ms = 1500 / fps
        self.reset()

    def reset(self):
        self.previous = None
        self._reset_eyes()

    def _reset_eyes(self):
        self.last_open = None
        self.closed = False
        self.events = 0
        self.observed_ms = 0

    def _blink(self, values, now, dt):
        eyes = values["left_eye_opening"], values["right_eye_opening"]
        if None in eyes or self.fps < 3:
            self._reset_eyes()
            return None
        if dt is None:
            self._reset_eyes()
        if self.last_open is not None:
            self.observed_ms += dt
        event = False
        if min(eyes) >= 0.2:
            event = self.closed and self.last_open is not None and now - self.last_open <= 800
            self.events += int(event)
            self.closed = False
            self.last_open = now
        elif max(eyes) <= 0.12 and self.last_open is not None:
            self.closed = True
        else:
            self.closed = False
        return {
            "coverage": "sampled_cycles_only",
            "observed_cycle": event if dt is not None else None,
            "segment_cycles": self.events,
            "observed_ms": self.observed_ms,
            "sampled_cycles_per_min": 60000 * self.events / self.observed_ms if self.observed_ms >= 30000 else None,
        }

    def update(self, mesh, width, height, timestamp_ms, source):
        current = geometry(mesh, width, height) if mesh is not None else None
        if current is None or not math.isfinite(timestamp_ms):
            self.reset()
            return None
        values, center, span, axis = current
        frame_space = (source, width, height)
        dt = None
        changes = {}
        if self.previous is not None:
            last, origin, old_span, old_center, old_axis, old = self.previous
            elapsed = timestamp_ms - last
            if (
                frame_space == origin
                and axis @ old_axis >= 0.7
                and 0 < elapsed <= self.max_gap_ms
                and 0.7 <= span / old_span <= 1.4
                and np.linalg.norm(center - old_center) <= old_span * 0.6
            ):
                dt = elapsed
                changes = {
                    key: (value - old[key]) * 1000 / dt
                    for key, value in values.items()
                    if value is not None and old[key] is not None
                }
        self.previous = timestamp_ms, frame_space, span, center, axis, values
        return {
            "ratios": values,
            "interval_ms": dt,
            "change_per_sec": changes or None,
            "sampled_blinks": self._blink(values, timestamp_ms, dt),
        }
