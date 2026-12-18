"""Separación vocal con Demucs (htdemucs por defecto), en CPU, con progreso real.

Demucs 4.1 descarga los pesos desde Hugging Face (HF_HOME=/data/models/hf) y,
como respaldo, desde el repositorio clásico (TORCH_HOME=/data/models/torch).
"""
from __future__ import annotations

import gc
import logging
from typing import Callable

import numpy as np
from .msg import T

log = logging.getLogger("orq_worker.separation")


class Cancelled(Exception):
    pass


def separate_vocals(audio: np.ndarray, sample_rate: int, model_name: str, threads: int,
                    progress: Callable[[float, str], None], should_cancel: Callable[[], bool]) -> np.ndarray:
    """Recibe (C, N) a la frecuencia del modelo y devuelve la pista vocal (2, N)."""
    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    torch.set_num_threads(max(1, threads))
    model = get_model(model_name)
    model.eval()
    if model.samplerate != sample_rate:
        raise ValueError(f"frecuencia {sample_rate} != {model.samplerate} del modelo")
    if "vocals" not in model.sources:
        raise ValueError("el modelo no tiene fuente 'vocals'")
    if audio.shape[0] == 1:
        audio = np.repeat(audio, 2, axis=0)
    wav = torch.from_numpy(audio[:2])
    ref = wav.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    wav = (wav - mean) / std
    length = wav.shape[-1]
    n_models = len(getattr(model, "models", [model]))
    segment = float(getattr(model, "max_allowed_segment", None) or getattr(model, "segment", 7.8))
    seg_len = int(segment * sample_rate)
    last = {"p": -1.0}

    def cb(d: dict) -> None:
        if should_cancel():
            raise Cancelled()
        if d.get("state") != "end":
            return
        frac = min(1.0, (d.get("segment_offset", 0) + seg_len) / max(1, length))
        p = (d.get("model_idx_in_bag", 0) + frac) / max(1, d.get("models", n_models))
        if p - last["p"] >= 0.01:
            last["p"] = p
            progress(p, T("progress.separating", pct=int(p * 100)))

    with torch.inference_mode():
        sources = apply_model(model, wav[None], device="cpu", shifts=1, split=True, overlap=0.25,
                              progress=False, num_workers=0, callback=cb)[0]
    vocals = sources[model.sources.index("vocals")] * std + mean
    out = vocals.numpy().astype(np.float32)
    del sources, vocals, wav, model
    gc.collect()
    return out
