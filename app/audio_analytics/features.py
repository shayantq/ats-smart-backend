"""Raw-waveform quality gating and replaceable descriptive feature extraction."""

import math
from typing import Protocol

import numpy as np

RATE = 16000
FRAME = 320


class FeatureExtractor(Protocol):
    def measure(self, samples: np.ndarray) -> dict: ...


def quality(samples: np.ndarray, speech: np.ndarray, min_snr_db: float = 10.0) -> dict:
    """Estimate SNR from ASR/VAD speech versus nonspeech frame powers.

    This is a blind estimate, not a clean-reference measurement.
    Insufficient nonspeech evidence produces an unavailable estimate.
    """
    if samples.size == 0 or not np.isfinite(samples).all():
        raise ValueError("invalid_samples")
    if not math.isfinite(min_snr_db) or not 0 <= min_snr_db <= 40:
        raise ValueError("invalid_snr_threshold")
    clipping = float(np.mean(np.abs(samples) >= 0.999))
    frames = samples[: len(samples) // FRAME * FRAME].reshape(-1, FRAME)
    if not len(frames) or len(speech) != len(frames) or speech.dtype != np.bool_:
        raise ValueError("invalid_frame_mask")
    powers = np.mean(frames.astype(np.float64) ** 2, axis=1)
    rms_dbfs = float(10 * np.log10(max(float(np.mean(samples.astype(np.float64) ** 2)), 1e-12)))
    diagnostic = None
    snr = None
    noise = total = None
    snr_method = "speech_nonspeech_power_estimate"
    speech_frames, noise_frames = int(np.count_nonzero(speech)), int(np.count_nonzero(~speech))
    noise_reference_frames = 0
    if speech_frames >= 5 and noise_frames >= 10:
        noise_powers = powers[~speech]
        noise = float(np.median(noise_powers))
        total = float(np.median(powers[speech]))
        noise_reference_frames = noise_frames
        # ضبط‌های مرورگر می‌توانند بین گفتار سکوت دیجیتال تولید کنند؛ این سکوت مرجع نویز نیست.
        # در این حالت فقط فریم‌های غیرصفرِ غیرگفتاری و همان حداقل ۱۰ فریم معتبرند.
        if noise <= 1e-12:
            measured_noise = noise_powers[noise_powers > 1e-12]
            noise_reference_frames = len(measured_noise)
            if noise_reference_frames >= 10:
                noise = float(np.median(measured_noise))
                snr_method = "nonzero_nonspeech_power_estimate"
            else:
                diagnostic = "insufficient_nonsilent_noise_reference"
        if diagnostic is None and noise > 1e-12 and total > noise:
            snr = 10 * math.log10((total - noise) / noise)
        elif diagnostic is None:
            diagnostic = "snr_unavailable"
    else:
        diagnostic = "insufficient_speech_or_noise_reference"
    reasons = []
    if rms_dbfs < -55:
        reasons.append("rms_below_floor")
    if clipping > 0.01:
        reasons.append("clipping_above_limit")
    if snr is None:
        reasons.append(diagnostic)
    elif snr < min_snr_db:
        reasons.append("snr_below_threshold")
    bad = bool(reasons)
    return {
        "quality": "low_audio_quality" if bad else "ok",
        "snr_db": snr,
        "snr_method": snr_method,
        "rms_dbfs": rms_dbfs,
        "clipped_fraction": clipping,
        "diagnostic": diagnostic,
        "quality_reasons": reasons,
        "snr_threshold_db": min_snr_db,
        "speech_frames": speech_frames,
        "noise_frames": noise_frames,
        "noise_reference_frames": noise_reference_frames,
        "noise_floor_dbfs": 10 * math.log10(max(noise, 1e-12)) if noise is not None else None,
        "speech_plus_noise_dbfs": 10 * math.log10(max(total, 1e-12)) if total is not None else None,
    }


class PraatLibrosaFeatures:
    def measure(self, samples: np.ndarray) -> dict:
        import librosa
        import parselmouth
        from parselmouth.praat import call

        sound = parselmouth.Sound(samples.astype(np.float64), sampling_frequency=RATE)
        pitch = sound.to_pitch(time_step=0.01, pitch_floor=60, pitch_ceiling=500)
        f0 = pitch.selected_array["frequency"]
        f0 = f0[f0 > 0]
        mfcc = librosa.feature.mfcc(y=samples.astype(np.float32), sr=RATE, n_mfcc=13, n_fft=512, hop_length=160)
        jitter = shimmer = None
        if f0.size >= 10:
            points = call(sound, "To PointProcess (periodic, cc)", 60, 500)
            jitter = call(points, "Get jitter (local)", 0, 0, 1 / 500, 1 / 60, 1.3)
            shimmer = call([sound, points], "Get shimmer (local)", 0, 0, 1 / 500, 1 / 60, 1.3, 1.6)
        return {
            "f0_mean_hz": float(np.mean(f0)) if f0.size else None,
            "f0_std_hz": float(np.std(f0)) if f0.size else None,
            "voiced_frame_fraction": float(len(f0) / len(pitch.selected_array["frequency"])),
            "jitter_local_ratio": float(jitter) if jitter is not None and math.isfinite(jitter) else None,
            "shimmer_local_ratio": float(shimmer) if shimmer is not None and math.isfinite(shimmer) else None,
            "mfcc_mean": np.mean(mfcc, axis=1).tolist(),
            "mfcc_variance": np.var(mfcc, axis=1).tolist(),
            "limitations": ["pitch_range_60_500_hz", "running_speech_not_sustained_vowel"],
        }
