"""Decodificación con FFmpeg a arrays numpy (solo lectura del original)."""
from __future__ import annotations

import subprocess
import wave
from pathlib import Path

import numpy as np


class AudioError(RuntimeError):
    pass


def decode(path: Path, sample_rate: int, channels: int, max_seconds: float | None = None) -> np.ndarray:
    """Devuelve float32 con forma (channels, samples)."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-i", str(path), "-vn", "-map", "0:a:0"]
    if max_seconds:
        cmd += ["-t", str(max_seconds)]
    cmd += ["-f", "f32le", "-acodec", "pcm_f32le", "-ac", str(channels), "-ar", str(sample_rate), "pipe:1"]
    try:
        proc = subprocess.run(cmd, capture_output=True, check=False, timeout=900)
    except subprocess.TimeoutExpired as exc:
        raise AudioError("FFmpeg tardó demasiado en decodificar") from exc
    if proc.returncode != 0 or not proc.stdout:
        err = proc.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["sin salida"]
        raise AudioError(f"FFmpeg no pudo decodificar: {err[0][:200]}")
    audio = np.frombuffer(proc.stdout, dtype=np.float32)
    usable = len(audio) - len(audio) % channels
    return audio[:usable].reshape(-1, channels).T.copy()


def to_mono_16k(audio: np.ndarray, sample_rate: int) -> np.ndarray:
    """Convierte (C, N) a mono 16 kHz usando resample de alta calidad (julius si está, si no lineal)."""
    mono = audio.mean(axis=0).astype(np.float32)
    if sample_rate == 16000:
        return mono
    try:
        import julius
        import torch
        t = torch.from_numpy(mono)
        return julius.resample_frac(t, sample_rate, 16000).numpy().astype(np.float32)
    except ImportError:
        n = int(len(mono) * 16000 / sample_rate)
        return np.interp(np.linspace(0, len(mono) - 1, n), np.arange(len(mono)), mono).astype(np.float32)


def write_wav_mono16(path: Path, audio: np.ndarray, sample_rate: int = 16000) -> None:
    clipped = np.clip(audio, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())


def rms_db(audio: np.ndarray) -> float:
    if audio.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))
    return 20 * np.log10(max(rms, 1e-6))
