"""Parseo, validación, puntuación y serialización de LRC.

Formato soportado: LRC tradicional ([mm:ss.xx] texto), varios timestamps por línea,
etiquetas de metadatos ([ar:], [ti:], [al:], [length:], [offset:]...).
Las marcas por palabra de Enhanced LRC (<mm:ss.xx>) se conservan al leer y se
pueden emitir en el futuro (ver `serialize(..., enhanced=True)`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

TS_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
META_RE = re.compile(r"^\[([a-zA-Z#]+):(.*)\]\s*$")
WORD_TS_RE = re.compile(r"<(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?>")
META_KEYS = {"ar", "ti", "al", "au", "by", "length", "offset", "re", "ve", "la", "lr", "#", "tool"}


@dataclass
class Word:
    start: float
    end: float | None
    text: str
    score: float | None = None


@dataclass
class Line:
    time: float | None
    text: str
    words: list[Word] = field(default_factory=list)  # para Enhanced LRC futuro
    score: float | None = None


@dataclass
class ParsedLyrics:
    lines: list[Line]
    meta: dict[str, str]
    synced: bool
    malformed_lines: int = 0

    @property
    def text_lines(self) -> list[Line]:
        return [ln for ln in self.lines if ln.text.strip()]

    def plain_text(self) -> str:
        return "\n".join(ln.text for ln in self.lines).strip()


def _ts_to_seconds(m: re.Match) -> float:
    minutes = int(m.group(1))
    seconds = int(m.group(2))
    frac = m.group(3) or "0"
    frac_s = int(frac) / (10 ** len(frac))
    return minutes * 60 + seconds + frac_s


def format_ts(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    cs = int(round(seconds * 100))
    m, rem = divmod(cs, 6000)
    s, c = divmod(rem, 100)
    return f"{m:02d}:{s:02d}.{c:02d}"


def parse(text: str) -> ParsedLyrics:
    """Interpreta texto LRC o texto plano. No lanza excepciones."""
    text = (text or "").replace("﻿", "").replace("\r\n", "\n").replace("\r", "\n")
    lines: list[Line] = []
    meta: dict[str, str] = {}
    malformed = 0
    synced_count = 0
    offset_ms = 0
    for raw in text.split("\n"):
        stripped = raw.strip()
        if not stripped:
            continue
        mm = META_RE.match(stripped)
        if mm and not TS_RE.match(stripped) and mm.group(1).lower() in META_KEYS:
            key = mm.group(1).lower()
            meta[key] = mm.group(2).strip()
            if key == "offset":
                try:
                    offset_ms = int(mm.group(2).strip())
                except ValueError:
                    pass
            continue
        times: list[float] = []
        pos = 0
        while True:
            m = TS_RE.match(stripped, pos)
            if not m:
                break
            times.append(_ts_to_seconds(m))
            pos = m.end()
        body = stripped[pos:].strip()
        if times:
            words = []
            wmatches = list(WORD_TS_RE.finditer(body))
            if wmatches:
                for i, wm in enumerate(wmatches):
                    seg_end = wmatches[i + 1].start() if i + 1 < len(wmatches) else len(body)
                    wtext = body[wm.end():seg_end].strip()
                    if wtext:
                        words.append(Word(_ts_to_seconds(wm), None, wtext))
                body = WORD_TS_RE.sub("", body).strip()
                body = re.sub(r"\s+", " ", body)
            for t in times:
                synced_count += 1
                lines.append(Line(t, body, list(words)))
        else:
            if stripped.startswith("[") and "]" in stripped and TS_RE.search(stripped) is None and META_RE.match(stripped):
                malformed += 1
                continue
            lines.append(Line(None, stripped))
    if offset_ms:
        # En LRC, offset positivo adelanta la letra (se resta del tiempo).
        for ln in lines:
            if ln.time is not None:
                ln.time = max(0.0, ln.time - offset_ms / 1000.0)
    synced = synced_count > 0 and synced_count >= len(lines) * 0.5
    if synced:
        # Varias marcas por línea -> ordenar cronológicamente es parte del formato.
        timed = [ln for ln in lines if ln.time is not None]
        malformed += len(lines) - len(timed)
        lines = timed
    return ParsedLyrics(lines=lines, meta=meta, synced=synced, malformed_lines=malformed)


@dataclass
class Validation:
    valid: bool
    score: float
    errors: list[str]
    warnings: list[str]
    stats: dict


def validate(parsed: ParsedLyrics, duration: float | None, *, source_confidence: float | None = None,
             require_synced: bool = True) -> Validation:
    """Valida un LRC y calcula una puntuación heurística de calidad 0..1."""
    errors: list[str] = []
    warnings: list[str] = []
    text_lines = parsed.text_lines
    stats: dict = {"lines": len(parsed.lines), "text_lines": len(text_lines)}
    score = 1.0

    if not text_lines:
        errors.append("no contiene texto")
        return Validation(False, 0.0, errors, warnings, stats)

    if require_synced and not parsed.synced:
        errors.append("no contiene timestamps")
        return Validation(False, 0.0, errors, warnings, stats)

    if parsed.synced:
        times = [ln.time for ln in parsed.lines if ln.time is not None]
        if any(t < 0 for t in times):
            errors.append("timestamps negativos")
        # Se permiten timestamps iguales (líneas repetidas simultáneas) pero no retrocesos
        # en el orden del archivo, salvo que el archivo use varias marcas por línea.
        backwards = sum(1 for a, b in zip(times, times[1:]) if b < a)
        stats["backwards"] = backwards
        if backwards:
            ordered = sorted(times)
            if backwards > max(1, len(times) * 0.05):
                errors.append(f"timestamps no crecientes ({backwards} retrocesos)")
            else:
                warnings.append(f"{backwards} timestamp(s) fuera de orden")
                score -= 0.1
            times = ordered
        first, last = (times[0], times[-1]) if times else (0.0, 0.0)
        stats.update(first_ts=first, last_ts=last)
        if duration and duration > 0:
            if last > duration + 30:
                errors.append(f"último timestamp ({format_ts(last)}) excede la duración ({format_ts(duration)})")
            elif last > duration + 2:
                warnings.append("último timestamp supera ligeramente la duración")
                score -= 0.15
            coverage = (last - first) / duration if duration else 0
            stats["coverage"] = round(coverage, 3)
            if len(text_lines) >= 4 and coverage < 0.15:
                warnings.append("las líneas cubren una porción muy pequeña de la canción")
                score -= 0.25
        if len(times) >= 2:
            same = sum(1 for a, b in zip(times, times[1:]) if b - a < 0.05)
            stats["simultaneous"] = same
            if same > len(times) * 0.3:
                warnings.append("muchas líneas con el mismo timestamp")
                score -= 0.3
        if len(set(times)) == 1 and len(times) > 1:
            errors.append("todas las líneas tienen el mismo timestamp")

    empty = len(parsed.lines) - len(text_lines)
    stats["empty_lines"] = empty
    if parsed.lines and empty / len(parsed.lines) > 0.5:
        warnings.append("más de la mitad de las líneas están vacías")
        score -= 0.15

    norm = [re.sub(r"\W+", "", ln.text.lower()) for ln in text_lines]
    consecutive_dupes = sum(1 for a, b in zip(norm, norm[1:]) if a and a == b)
    stats["consecutive_duplicates"] = consecutive_dupes
    if len(norm) >= 4 and consecutive_dupes / len(norm) > 0.4:
        warnings.append("muchas líneas duplicadas consecutivas (posible alucinación)")
        score -= 0.3
    unique_ratio = len(set(norm)) / len(norm) if norm else 0
    stats["unique_ratio"] = round(unique_ratio, 3)
    if len(norm) >= 6 and unique_ratio < 0.2:
        warnings.append("muy pocas líneas distintas")
        score -= 0.2

    if parsed.malformed_lines:
        warnings.append(f"{parsed.malformed_lines} línea(s) mal formadas ignoradas")
        score -= min(0.2, 0.02 * parsed.malformed_lines)

    if len(text_lines) < 3 and (duration or 0) > 90:
        warnings.append("muy pocas líneas para la duración de la canción")
        score -= 0.2

    if source_confidence is not None:
        score = min(score, 1.0) * (0.4 + 0.6 * max(0.0, min(1.0, source_confidence)))

    score = max(0.0, min(1.0, score))
    return Validation(not errors, round(score, 3) if not errors else 0.0, errors, warnings, stats)


def serialize(lines: Iterable[Line], meta: dict[str, str] | None = None, *, enhanced: bool = False) -> str:
    out: list[str] = []
    for key in ("ar", "ti", "al", "length", "by", "tool"):
        if meta and meta.get(key):
            value = str(meta[key]).replace("\n", " ").replace("]", ")").strip()
            out.append(f"[{key}:{value}]")
    for ln in lines:
        if ln.time is None:
            continue
        text = ln.text.replace("\n", " ").strip()
        if enhanced and ln.words:
            text = " ".join(f"<{format_ts(w.start)}>{w.text}" for w in ln.words)
        out.append(f"[{format_ts(ln.time)}]{text}")
    return "\n".join(out) + "\n"


def normalize_lines(lines: list[Line]) -> list[Line]:
    """Ordena por tiempo, elimina líneas sin tiempo y las repetidas exactas (mismo tiempo y texto)."""
    timed = sorted((ln for ln in lines if ln.time is not None), key=lambda x: x.time)
    out: list[Line] = []
    seen: set[tuple[int, str]] = set()
    for ln in timed:
        key = (round(ln.time * 100), ln.text.strip())
        if key in seen:
            continue
        seen.add(key)
        out.append(ln)
    return out


def plain_to_lines(text: str) -> list[str]:
    """Líneas de una letra sin timestamps, limpiando marcas de sección habituales."""
    out = []
    for raw in (text or "").replace("\r", "\n").split("\n"):
        s = raw.strip()
        if not s:
            continue
        if TS_RE.match(s):
            s = TS_RE.sub("", s).strip()
            if not s:
                continue
        if re.fullmatch(r"[\[(](?:verse|verso|chorus|coro|estribillo|bridge|puente|intro|outro|pre-?chorus|pre-?coro|hook|refr[aá]n)[^\])]*[\])]", s, re.I):
            continue
        out.append(s)
    return out
