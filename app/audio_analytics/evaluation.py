"""Offline ASR evaluation. Reference text stays in memory; reports contain numbers only."""

import hashlib
import hmac
import math
import re
import unicodedata
from typing import Literal

from pydantic import Field, model_validator

from .contracts import Contract

NORMALIZATION = "nfkc_casefold_fa_letters_digits_zwnj_v1"


def tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.translate(str.maketrans("يك۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "یک01234567890123456789"))
    text = text.replace("\u200c", "")
    text = "".join(
        c
        for c in text
        if not ("\u0610" <= c <= "\u061a" or "\u064b" <= c <= "\u065f" or c == "\u0670" or "\u06d6" <= c <= "\u06ed")
    )
    return re.findall(r"[^\W_]+", text, flags=re.UNICODE)


def token_hash(token: str, secret: bytes) -> str:
    return hmac.new(secret, token.encode(), hashlib.sha256).hexdigest()


def character_distance(a: list[str], b: list[str]) -> int:
    """Exact Myers bit-vector Levenshtein distance over character identifiers."""
    if len(a) > len(b):
        a, b = b, a
    if not a:
        return len(b)
    if a == b:
        return 0
    masks = {}
    for i, character in enumerate(a):
        masks[character] = masks.get(character, 0) | (1 << i)
    limit, high = (1 << len(a)) - 1, 1 << (len(a) - 1)
    positive, negative, score = limit, 0, len(a)
    for character in b:
        equal = masks.get(character, 0)
        horizontal = (((equal & positive) + positive) ^ positive) | equal
        vertical = horizontal | negative
        plus = negative | ~(vertical | positive)
        minus = positive & vertical
        score += bool(plus & high) - bool(minus & high)
        plus, minus = (plus << 1) | 1, minus << 1
        positive = (minus | ~(vertical | plus)) & limit
        negative = (plus & vertical) & limit
    return score


class ReferenceWord(Contract):
    text: str = Field(min_length=1, max_length=200)
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    language: Literal["fa", "en"]

    @model_validator(mode="after")
    def valid(self):
        if self.end_sec <= self.start_sec or len(tokens(self.text)) != 1:
            raise ValueError("reference_requires_one_normalized_word")
        return self


class QualityInterval(Contract):
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    quality: Literal["ok", "low_audio_quality"]

    @model_validator(mode="after")
    def valid(self):
        if self.end_sec <= self.start_sec:
            raise ValueError("invalid_quality_interval")
        return self


class Reference(Contract):
    version: Literal[1] = 1
    reviewed: bool
    kind: Literal["consented_human", "synthetic_tts"]
    duration_sec: float = Field(gt=0, le=1800)
    words: list[ReferenceWord] = Field(min_length=1, max_length=12000)
    quality_intervals: list[QualityInterval] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def ordered(self):
        if any(w.end_sec > self.duration_sec for w in self.words):
            raise ValueError("reference_outside_recording")
        if any(b.start_sec < a.start_sec for a, b in zip(self.words, self.words[1:])):
            raise ValueError("reference_not_ordered")
        if any(q.end_sec > self.duration_sec for q in self.quality_intervals):
            raise ValueError("reference_outside_recording")
        if any(b.start_sec < a.end_sec for a, b in zip(self.quality_intervals, self.quality_intervals[1:])):
            raise ValueError("quality_intervals_overlap_or_unordered")
        return self


def drift_metrics(reference: Reference, matched: dict[int, tuple[float, float]]) -> dict:
    points = [
        (reference.words[i].start_sec, (value[0] - reference.words[i].start_sec) * 1000) for i, value in matched.items()
    ]
    if len(points) < 2:
        return {
            "status": "UNVERIFIED_insufficient_timestamp_matches",
            "ms_per_min": None,
            "offset_ms": None,
            "n": len(points),
            "span_sec": None,
        }
    x_mean = sum(x for x, _ in points) / len(points)
    y_mean = sum(y for _, y in points) / len(points)
    denominator = sum((x - x_mean) ** 2 for x, _ in points)
    if denominator <= 0:
        return {
            "status": "UNVERIFIED_no_time_span",
            "ms_per_min": None,
            "offset_ms": None,
            "n": len(points),
            "span_sec": 0,
        }
    slope = sum((x - x_mean) * (y - y_mean) for x, y in points) / denominator
    offset = y_mean - slope * x_mean
    residual = math.sqrt(sum((y - offset - slope * x) ** 2 for x, y in points) / len(points))
    return {
        "status": "measured_on_matched_words",
        "ms_per_min": slope * 60,
        "offset_ms": offset,
        "n": len(points),
        "span_sec": max(x for x, _ in points) - min(x for x, _ in points),
        "residual_rms_ms": residual,
        "method": "ols_signed_start_error_vs_reference_time",
    }


def cost_row(a: list[str], b: list[str]) -> list[int]:
    row = list(range(len(b) + 1))
    for i, word in enumerate(a, 1):
        previous, row = row, [i]
        for j, other in enumerate(b, 1):
            row.append(min(previous[j] + 1, row[-1] + 1, previous[j - 1] + (word != other)))
    return row


def best_split(left: list[int], right: list[int]) -> int:
    return min(range(len(left)), key=lambda j: left[j] + right[len(left) - 1 - j])


def align(a: list[str], b: list[str], ai: int = 0, bi: int = 0) -> list[tuple[int | None, int | None]]:
    """Exact Levenshtein alignment using Hirschberg linear-space recursion."""
    if a == b:
        return [(ai + i, bi + i) for i in range(len(a))]
    if not a:
        return [(None, bi + j) for j in range(len(b))]
    if not b:
        return [(ai + i, None) for i in range(len(a))]
    if len(a) == 1 or len(b) == 1:
        table = [list(range(len(b) + 1))]
        for i, word in enumerate(a, 1):
            row = [i]
            for j, other in enumerate(b, 1):
                row.append(min(table[-1][j] + 1, row[-1] + 1, table[-1][j - 1] + (word != other)))
            table.append(row)
        i, j, pairs = len(a), len(b), []
        while i or j:
            if i and j and table[i][j] == table[i - 1][j - 1] + (a[i - 1] != b[j - 1]):
                pairs.append((ai + i - 1, bi + j - 1))
                i, j = i - 1, j - 1
            elif i and table[i][j] == table[i - 1][j] + 1:
                pairs.append((ai + i - 1, None))
                i -= 1
            else:
                pairs.append((None, bi + j - 1))
                j -= 1
        return list(reversed(pairs))
    middle = len(a) // 2
    cut = best_split(cost_row(a[:middle], b), cost_row(a[middle:][::-1], b[::-1]))
    return align(a[:middle], b[:cut], ai, bi) + align(a[middle:], b[cut:], ai + middle, bi + cut)


def numeric_summary(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "mean": None, "p95": None, "max": None}
    ordered = sorted(values)
    return {
        "n": len(values),
        "mean": sum(values) / len(values),
        "p95": ordered[math.ceil(0.95 * len(values)) - 1],
        "max": ordered[-1],
    }


def assess(reference: Reference, hypothesis: list[dict], secret: bytes, windows: list[dict]) -> tuple[dict, dict]:
    hashes = [token_hash(tokens(w.text)[0], secret) for w in reference.words]
    predicted = [w["token"] for w in hypothesis]
    if len(predicted) > 20000:
        raise ValueError("hypothesis_too_large")
    pairs = align(hashes, predicted)
    errors = {"substitutions": 0, "deletions": 0, "insertions": 0}
    start_errors, end_errors, matched_times = [], [], {}
    for a, b in pairs:
        if a is None:
            errors["insertions"] += 1
        elif b is None:
            errors["deletions"] += 1
        elif hashes[a] != predicted[b]:
            errors["substitutions"] += 1
        else:
            observed = hypothesis[b]
            start, end = observed.get("start_sec"), observed.get("end_sec")
            if (
                not observed.get("shared_interval", False)
                and isinstance(start, (int, float))
                and isinstance(end, (int, float))
                and math.isfinite(start)
                and math.isfinite(end)
                and 0 <= start < end <= reference.duration_sec
            ):
                matched_times[a] = (start, end)
                start_errors.append(abs(start - reference.words[a].start_sec) * 1000)
                end_errors.append(abs(end - reference.words[a].end_sec) * 1000)
    confusion = {
        "true_low_quality": 0,
        "missed_low_quality": 0,
        "false_low_quality": 0,
        "true_ok": 0,
        "unlabeled_windows": 0,
        "gating_violations": 0,
    }
    for window in windows:
        expected = next(
            (
                q.quality
                for q in reference.quality_intervals
                if q.start_sec <= window["start_sec"] and window["end_sec"] <= q.end_sec
            ),
            None,
        )
        low = window["quality"] == "low_audio_quality"
        if low and window.get("acoustics") is not None:
            confusion["gating_violations"] += 1
        if expected is None:
            confusion["unlabeled_windows"] += 1
        else:
            key = (
                ("true_low_quality" if low else "missed_low_quality")
                if expected == "low_audio_quality"
                else ("false_low_quality" if low else "true_ok")
            )
            confusion[key] += 1
    report = {
        "status": "measured_reviewed_reference" if reference.reviewed else "UNVERIFIED_unreviewed_reference",
        "kind": reference.kind,
        "mixed_fa_en": {w.language for w in reference.words} == {"fa", "en"},
        "normalization": NORMALIZATION,
        "wer_scope": "all_raw_hypotheses_before_quality_gate",
        "reference_words": len(hashes),
        "hypothesis_words": len(predicted),
        "shared_interval_tokens": sum(bool(w.get("shared_interval", False)) for w in hypothesis),
        **errors,
        "wer": sum(errors.values()) / len(hashes),
        "timestamp_start_error_ms": numeric_summary(start_errors),
        "timestamp_end_error_ms": numeric_summary(end_errors),
        "timestamp_match_coverage": len(matched_times) / len(hashes),
        "timestamp_drift": drift_metrics(reference, matched_times),
        "quality": confusion,
        "quality_label_status": "reviewed" if reference.reviewed and reference.quality_intervals else "UNVERIFIED",
    }
    if all(isinstance(w.get("characters"), list) for w in hypothesis):
        reference_chars = [token_hash("char:" + c, secret) for w in reference.words for c in tokens(w.text)[0]]
        predicted_chars = [c for w in hypothesis for c in w["characters"]]
        if len(predicted_chars) > 150000:
            raise ValueError("character_audit_too_large")
        errors = character_distance(reference_chars, predicted_chars)
        report.update(
            cer=errors / len(reference_chars),
            character_errors=errors,
            reference_characters=len(reference_chars),
            cer_normalization="wer_normalization_unicode_codepoints_without_spaces",
            cer_status=report["status"],
        )
    else:
        report.update(
            cer=None, character_errors=None, reference_characters=None, cer_status="UNVERIFIED_missing_character_audit"
        )
    return report, matched_times


def repeat_stability(observations: list[dict[int, tuple[float, float]]], reference_count: int) -> dict:
    if len(observations) < 2:
        return {
            "status": "UNVERIFIED_requires_repeats",
            "matched_words": 0,
            "start_delta_ms": None,
            "end_delta_ms": None,
        }
    shared = set.intersection(*(set(o) for o in observations))
    starts = [abs(o[i][0] - observations[0][i][0]) * 1000 for o in observations[1:] for i in shared]
    ends = [abs(o[i][1] - observations[0][i][1]) * 1000 for o in observations[1:] for i in shared]
    return {
        "status": "measured",
        "matched_words": len(shared),
        "coverage": len(shared) / reference_count,
        "start_delta_ms": numeric_summary(starts),
        "end_delta_ms": numeric_summary(ends),
        "alignment_ambiguity": "repeated_words_use_deterministic_minimum_edit_alignment",
    }
