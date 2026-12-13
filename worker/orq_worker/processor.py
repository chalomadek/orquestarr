"""Ejecución de un trabajo de IA dentro de un proceso hijo.

El proceso hijo se crea con 'spawn' para cada trabajo: al terminar, el sistema
operativo libera toda la memoria (modelos, tensores) y el padre puede matarlo
si se solicita la cancelación o si hay presión de memoria.
"""
from __future__ import annotations

import gc
import os
import time
import traceback
from pathlib import Path
from typing import Any

PROGRESS_PLAN = {
    # tipo: [(estado, inicio, fin), ...]
    "transcribe": {"decode": (0.0, 0.03), "separating": (0.03, 0.55), "transcribing": (0.55, 0.9),
                   "aligning": (0.9, 1.0)},
    "align": {"decode": (0.0, 0.04), "separating": (0.04, 0.7), "transcribing": (0.7, 0.72),
              "aligning": (0.72, 1.0)},
    "align_nodemucs": {"decode": (0.0, 0.1), "separating": (0.1, 0.1), "transcribing": (0.1, 0.15),
                       "aligning": (0.15, 1.0)},
}


class Cancelled(Exception):
    pass


class JobFailure(Exception):
    def __init__(self, message: str, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


def child_main(job: dict, env: dict, msg_queue, cancel_event) -> None:
    """Punto de entrada del proceso hijo."""
    threads = str(max(1, int(job["settings"].get("cpu_threads", 3))))
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[var] = threads
    os.environ.update(env)
    # Los directorios de caché deben existir antes de importar las librerías: si no,
    # HF/torch recurren a $HOME (/tmp), que no es persistente. NLTK_DATA viene en la imagen.
    for var in ("HF_HOME", "TORCH_HOME", "XDG_CACHE_HOME"):
        if os.environ.get(var):
            os.makedirs(os.environ[var], exist_ok=True)
    try:
        os.nice(10)  # menor prioridad que los demás servicios del NAS
    except OSError:
        pass
    started = time.monotonic()
    try:
        result = run_job(job, Reporter(msg_queue, job["type"], cancel_event))
        result.setdefault("metrics", {})["seconds"] = round(time.monotonic() - started, 1)
        msg_queue.put(("result", result))
    except Cancelled:
        msg_queue.put(("cancelled", None))
    except JobFailure as exc:
        msg_queue.put(("error", {"message": str(exc), "retryable": exc.retryable}))
    except MemoryError as exc:
        msg_queue.put(("error", {"message": f"memoria insuficiente: {exc}", "retryable": True}))
    except Exception as exc:  # noqa: BLE001
        tb = traceback.format_exc(limit=6)
        msg_queue.put(("error", {"message": f"{type(exc).__name__}: {exc}"[:800], "retryable": True,
                                 "traceback": tb[-3000:]}))


class Reporter:
    def __init__(self, q, job_type: str, cancel_event):
        self.q = q
        self.plan = PROGRESS_PLAN[job_type]
        self.cancel_event = cancel_event
        self.stage_times: dict[str, float] = {}
        self._stage = None
        self._t0 = time.monotonic()

    def use_plan(self, name: str) -> None:
        self.plan = PROGRESS_PLAN[name]

    def should_cancel(self) -> bool:
        return self.cancel_event.is_set()

    def check(self) -> None:
        if self.should_cancel():
            raise Cancelled()

    def stage(self, name: str) -> None:
        now = time.monotonic()
        if self._stage:
            self.stage_times[self._stage] = round(now - self._t0, 1)
        self._stage, self._t0 = name, now
        self.check()

    def progress(self, stage: str, frac: float, detail: str) -> None:
        a, b = self.plan[stage]
        status = stage if stage in ("separating", "transcribing", "aligning") else "separating"
        overall = a + (b - a) * max(0.0, min(1.0, frac))
        self.q.put(("progress", {"status": status, "stage": stage, "progress": round(overall, 4),
                                 "detail": detail}))

    def finish_times(self) -> dict:
        if self._stage:
            self.stage_times[self._stage] = round(time.monotonic() - self._t0, 1)
        return dict(self.stage_times)


def run_job(job: dict, rep: Reporter) -> dict[str, Any]:
    import numpy as np

    from . import align, asr, audio
    from .separation import Cancelled as SepCancelled
    from .separation import separate_vocals

    s = job["settings"]
    music_root = Path(os.environ.get("ORQ_MUSIC_ROOT", "/music"))
    models_dir = Path(os.environ.get("ORQ_DATA_ROOT", "/data")) / "models"
    whisper_dir = str(models_dir / "whisper")
    align_dir = str(models_dir / "align")
    threads = int(s.get("cpu_threads", 3))
    rel = job["track"]["path"]
    path = (music_root / rel).resolve()
    if music_root.resolve() not in path.parents or not path.is_file():
        raise JobFailure("archivo de audio no accesible", retryable=False)
    max_s = int(s.get("max_track_minutes", 15)) * 60
    dur = job["track"].get("duration") or 0
    if dur and dur > max_s:
        raise JobFailure(f"canción de {dur / 60:.1f} min supera el máximo configurado ({max_s // 60} min)",
                         retryable=False)

    use_demucs = job["type"] == "transcribe" or bool(s.get("demucs_for_align", True))
    if job["type"] == "align" and not use_demucs:
        rep.use_plan("align_nodemucs")
    warnings: list[str] = []

    rep.stage("decode")
    rep.progress("decode", 0.0, "decodificando audio")
    try:
        if use_demucs:
            mix = audio.decode(path, 44100, 2, max_seconds=max_s + 1)
        else:
            mix = audio.decode(path, 16000, 1, max_seconds=max_s + 1)
    except audio.AudioError as exc:
        raise JobFailure(str(exc), retryable=False)
    rep.progress("decode", 1.0, "audio decodificado")

    if use_demucs:
        rep.stage("separating")
        try:
            vocals = separate_vocals(mix, 44100, s.get("demucs_model", "htdemucs"), threads,
                                     lambda p, d: rep.progress("separating", p, d), rep.should_cancel)
        except SepCancelled:
            raise Cancelled()
        del mix
        gc.collect()
        audio16 = audio.to_mono_16k(vocals, 44100)
        del vocals
        gc.collect()
    else:
        audio16 = mix[0]
        del mix
    rep.check()
    level = audio.rms_db(audio16)
    if level < -50:
        return {"ok": False, "retryable": False, "reason": f"no se detectó voz (nivel vocal {level:.0f} dBFS; "
                "¿instrumental?)", "metrics": {"stages": rep.finish_times()}}

    lang = (job.get("language") or s.get("preferred_language") or "").strip() or None
    lang_prob = None

    if job["type"] == "transcribe":
        rep.stage("transcribing")
        try:
            tr = asr.transcribe(audio16, s.get("whisper_model", "small"), s.get("whisper_compute_type", "int8"),
                                int(s.get("whisper_beam_size", 3)), threads, lang, whisper_dir,
                                lambda p, d: rep.progress("transcribing", p, d), rep.should_cancel, Cancelled)
        except Cancelled:
            raise
        lang, lang_prob = tr["language"], tr["language_probability"]
        segments = tr["segments"]
        transcript = "\n".join(seg["text"] for seg in segments)
        if not segments:
            return {"ok": False, "retryable": False, "reason": "no se detectó voz cantada (¿instrumental?)",
                    "language": lang, "metrics": {"stages": rep.finish_times()}}
        asr_conf = asr.segment_confidence(segments)
        rep.stage("aligning")
        rep.progress("aligning", 0.0, f"cargando modelo de alineamiento ({lang})")
        review_reason = None
        try:
            model, meta = align.load_align_model(lang, align_dir)
            rep.progress("aligning", 0.3, "alineando palabras")
            aligned = align.align_transcript(segments, model, meta, audio16)
            del model
            gc.collect()
            lines = align.words_to_lines(aligned)
            word_scores = [w["score"] for ln in lines for w in ln.get("words", [])
                           if isinstance(w.get("score"), (int, float))]
            align_conf = float(np.mean(word_scores)) if word_scores else 0.0
            confidence = 0.6 * asr_conf + 0.4 * min(1.0, align_conf / 0.6)
            align_model = align.align_model_name(lang)
        except align.NoAlignModel:
            warnings.append(f"sin modelo de alineamiento para '{lang}': se usan tiempos de Whisper")
            review_reason = f"no hay modelo de alineamiento para el idioma '{lang}'"
            lines = [{"time": round(seg["start"], 2), "end": round(seg["end"], 2), "text": seg["text"],
                      "score": None, "words": []} for seg in segments]
            confidence = 0.6 * asr_conf
            align_model = None
        if lang_prob is not None and lang_prob < 0.5 and not s.get("preferred_language"):
            warnings.append(f"idioma detectado con baja probabilidad ({lang_prob:.2f})")
            confidence *= 0.8
        rep.progress("aligning", 1.0, "listo")
        return {"ok": True, "lines": lines, "language": lang, "language_probability": lang_prob,
                "confidence": round(confidence, 3), "asr_model": s.get("whisper_model"), "align_model": align_model,
                "warnings": warnings + ([f"{tr['dropped']} segmento(s) descartados por baja confianza"]
                                        if tr["dropped"] else []),
                "review_reason": review_reason, "transcript": transcript,
                "metrics": {"stages": rep.finish_times(), "segments": len(segments)}}

    # ---- align: letra conocida
    lines_text = align.lyric_lines(job.get("lyrics") or "")
    if not lines_text:
        raise JobFailure("la letra a alinear está vacía", retryable=False)
    if not lang:
        lang, margin = align.detect_language_text("\n".join(lines_text))
        if lang is None:
            rep.stage("transcribing")
            rep.progress("transcribing", 0.0, "detectando idioma del audio")
            lang, lang_prob = asr.detect_language(audio16, s.get("whisper_model", "small"),
                                                  s.get("whisper_compute_type", "int8"), threads, whisper_dir)
            warnings.append(f"idioma detectado por audio: {lang} ({lang_prob:.2f})")
    rep.stage("aligning")
    rep.progress("aligning", 0.0, f"cargando modelo de alineamiento ({lang})")
    try:
        model, meta = align.load_align_model(lang, align_dir)
    except align.NoAlignModel:
        return {"ok": False, "retryable": False, "reason": f"no hay modelo de alineamiento para el idioma '{lang}'",
                "language": lang, "metrics": {"stages": rep.finish_times()}}
    try:
        res = align.align_known_lyrics(lines_text, model, meta, audio16,
                                       lambda p, d: rep.progress("aligning", p, d), rep.should_cancel, Cancelled)
    except ValueError as exc:
        return {"ok": False, "retryable": False, "reason": f"alineamiento fallido: {exc}", "language": lang,
                "metrics": {"stages": rep.finish_times()}}
    finally:
        del model
        gc.collect()
    if not res["lines"]:
        return {"ok": False, "retryable": False, "reason": "alineamiento sin resultado", "language": lang,
                "metrics": {"stages": rep.finish_times()}}
    return {"ok": True, "lines": res["lines"], "language": lang, "language_probability": lang_prob,
            "confidence": res["confidence"], "align_model": align.align_model_name(lang),
            "warnings": warnings + res["warnings"], "review_reason": res.get("review_reason"),
            "metrics": {"stages": rep.finish_times(), **res.get("stats", {})}}
