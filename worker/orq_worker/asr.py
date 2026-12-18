"""Transcripción con Faster-Whisper (CTranslate2, CPU, INT8).

Una sola inferencia ASR: los segmentos de Faster-Whisper (el mismo motor que usa
WhisperX internamente) se pasan directamente a whisperx.align(). Así no se
ejecutan dos transcripciones ni se instala pyannote.
"""
from __future__ import annotations

import gc
import logging
import re
from typing import Callable

import numpy as np
from .msg import T

log = logging.getLogger("orq_worker.asr")


def detect_language(audio16: np.ndarray, model_name: str, compute_type: str, threads: int,
                    download_root: str) -> tuple[str, float]:
    from faster_whisper import WhisperModel
    model = WhisperModel(model_name, device="cpu", compute_type=compute_type, cpu_threads=threads,
                         download_root=download_root)
    try:
        lang, prob, _ = model.detect_language(audio16)
        return lang, float(prob)
    finally:
        del model
        gc.collect()


def transcribe(audio16: np.ndarray, model_name: str, compute_type: str, beam_size: int, threads: int,
               language: str | None, download_root: str, progress: Callable[[float, str], None],
               should_cancel: Callable[[], bool], cancelled_exc: type[Exception]) -> dict:
    from faster_whisper import WhisperModel

    model = WhisperModel(model_name, device="cpu", compute_type=compute_type, cpu_threads=threads,
                         download_root=download_root)
    try:
        segments_iter, info = model.transcribe(
            audio16,
            language=language or None,
            beam_size=beam_size,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 700, "speech_pad_ms": 300},
            condition_on_previous_text=False,   # reduce bucles/alucinaciones en música
            word_timestamps=False,              # el alineamiento lo hace WhisperX
            no_speech_threshold=0.6,
            compression_ratio_threshold=2.4,
            temperature=[0.0, 0.2, 0.4],
        )
        duration = float(info.duration or (len(audio16) / 16000))
        segments = []
        dropped = 0
        for seg in segments_iter:
            if should_cancel():
                raise cancelled_exc()
            text = seg.text.strip()
            if (not text or (seg.no_speech_prob > 0.7 and seg.avg_logprob < -0.8)
                    or seg.avg_logprob < -1.2 or seg.compression_ratio > 2.6 or _is_noise_text(text)):
                dropped += 1
            else:
                segments.append({"start": float(seg.start), "end": float(seg.end), "text": text,
                                 "avg_logprob": float(seg.avg_logprob), "no_speech_prob": float(seg.no_speech_prob)})
            p = min(1.0, float(seg.end) / duration) if duration else 0.0
            progress(p, T("progress.transcribing", pct=int(p * 100)))
        return {"language": info.language, "language_probability": float(info.language_probability or 0),
                "duration": duration, "segments": segments, "dropped": dropped}
    finally:
        del model
        gc.collect()


_NOISE = re.compile(r"^[\W_]*$|^(\[|\()?(m[uú]sica|music|instrumental|aplausos|applause|♪+)(\]|\))?$", re.I)
_SUBS = re.compile(r"(subt[ií]tulos|subtitles|amara\.org|suscr[ií]bete|thanks for watching|gracias por ver)", re.I)


def _is_noise_text(text: str) -> bool:
    return bool(_NOISE.match(text.strip()) or _SUBS.search(text))


def segment_confidence(segments: list[dict]) -> float:
    """Confianza 0..1 a partir de avg_logprob (ponderado por duración)."""
    if not segments:
        return 0.0
    total = sum(max(0.1, s["end"] - s["start"]) for s in segments)
    acc = 0.0
    for s in segments:
        w = max(0.1, s["end"] - s["start"])
        conf = float(np.exp(max(-3.0, min(0.0, s["avg_logprob"]))))  # prob. media por token
        acc += w * conf * (1 - 0.5 * s.get("no_speech_prob", 0))
    return acc / total
