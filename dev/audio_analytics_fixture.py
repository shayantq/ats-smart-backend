"""Reproducible Windows offline TTS fixture; contains no real interview audio."""

import argparse
import os
from pathlib import Path
import subprocess
import wave

import numpy as np


def synthesize(seconds: int) -> Path:
    if os.name != "nt":
        raise ValueError("windows_offline_tts_required")
    root = Path(__file__).resolve().parents[1]
    directory = root / "audio-analytics" / "scratch"
    target = directory / f"synthetic-{seconds}.wav"
    if subprocess.run(["git", "check-ignore", "--quiet", str(target)], cwd=root, capture_output=True).returncode:
        raise ValueError("scratch_directory_not_ignored")
    directory.mkdir(parents=True, exist_ok=True)
    original, converted = directory / "tts.wav", directory / "tts16.wav"
    script = """
Add-Type -AssemblyName System.Speech
$audioSynth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
 $audioSynth.SetOutputToWaveFile($env:AUDIO_SYNTH_OUTPUT)
 $audioSynth.Speak('The software measures audio timing and signal quality.')
} finally { $audioSynth.Dispose() }
"""
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env=dict(os.environ, AUDIO_SYNTH_OUTPUT=str(original)),
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(original),
            "-ar",
            "16000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(converted),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
    )
    with wave.open(str(converted)) as source:
        speech = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float32) / 32768
    if len(speech) > 4 * 16000:
        raise ValueError("synthetic_phrase_exceeds_four_seconds")
    block = np.random.default_rng(42).normal(0, 0.001, 5 * 16000).astype(np.float32)
    block[4000 : 4000 + len(speech)] += speech
    with wave.open(str(target), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        encoded = (np.clip(block, -1, 1) * 32767).astype("<i2").tobytes()
        for _ in range(seconds // 5):
            output.writeframes(encoded)
    return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", choices=[30, 1800], type=int, default=30)
    args = parser.parse_args()
    try:
        synthesize(args.seconds)
        print(f"synthetic_duration_sec={args.seconds}")
    except Exception as error:
        print(type(error).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
