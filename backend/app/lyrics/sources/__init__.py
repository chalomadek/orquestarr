"""Fuentes de letras adicionales a LRCLIB (Megalobiz, NetEase, Musixmatch).

Cada fuente está desactivada por defecto y se activa en Configuración → Fuentes de letras.
Todas comparten:
- un límite de consultas por minuto propio;
- validación de tamaño y tipo de cada respuesta;
- pausa automática: si la fuente responde 429, rechaza la clave o falla varias veces
  seguidas, se deja de consultar durante un tiempo y el motivo se muestra en la web.
  Nunca se reintenta en bucle ni se intenta eludir un bloqueo.

El emparejamiento usa la misma puntuación que LRCLIB (título, artista, duración, álbum)
contra las etiquetas originales de la canción.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import timedelta
from typing import Any

from ...db import dumps, loads, now_iso, parse_iso, transaction, utcnow
from ..lrclib import Candidate, MatchResult, choose, query_variants, score_candidate
from .base import Source, SourceBlocked, SourceError
from .megalobiz import Megalobiz
from .musixmatch import Musixmatch
from .netease import NetEase
from ...i18n import T, clip

log = logging.getLogger("orquestarr.sources")

SOURCES: dict[str, type[Source]] = {s.id: s for s in (Megalobiz, NetEase, Musixmatch)}
EXTRA_IDS = tuple(SOURCES)
STATE_KEY = "_lyrics_sources_state"
FAILURES_BEFORE_PAUSE = 5
FAILURE_PAUSE_SECONDS = 30 * 60
_state_lock = threading.Lock()

__all__ = ["Megalobiz", "NetEase", "Musixmatch", "SOURCES", "EXTRA_IDS", "Source", "SourceBlocked", "SourceError", "build", "find_in", "load_state",
           "is_paused", "active_flags", "record_ok", "record_failure", "record_blocked", "resume", "set_flag"]


def build(source_id: str, cfg: dict, transport: Any = None) -> Source:
    cls = SOURCES[source_id]
    key = cfg.get(cls.key_setting) if cls.key_setting else ""
    return cls(api_key=key or "", transport=transport)


# --- Emparejamiento ---------------------------------------------------------------

def find_in(source: Source, artist: str | None, title: str | None, album: str | None, duration: float | None,
            min_score: float, flags: dict | None = None) -> MatchResult:
    """Busca con variantes de artista/título y pide la letra solo de los mejores candidatos."""
    if not title:
        return MatchResult(None, False, [], T("match.no_title"))
    found: list[Candidate] = []
    seen: set = set()
    for va, vt in query_variants(artist, title, limit=source.max_variants):
        new = []
        for c in source.search(va, vt, album, duration):
            key = c.ref if c.ref is not None else (c.artist, c.title, c.duration)
            if key not in seen:
                seen.add(key)
                new.append(score_candidate(c, artist, title, album, duration))
        new.sort(key=lambda c: c.score, reverse=True)
        for c in new[: source.fetch_top]:
            if c.score >= min_score - 0.15 and not c.fetched:
                source.fetch(c, flags or {})
                c.fetched = True
        found.extend(c for c in new if c.fetched)
        res = choose(list(found), artist, title, album, duration, min_score)
        best = res.best
        if best is not None and not res.ambiguous and best.score >= min_score and (best.synced or not source.synced):
            return res
    return choose(found, artist, title, album, duration, min_score)


# --- Estado (pausas automáticas) --------------------------------------------------

def load_state(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (STATE_KEY,)).fetchone()
    data = loads(row["value"], {}) if row else {}
    return data if isinstance(data, dict) else {}


def _save_state(conn: sqlite3.Connection, state: dict) -> None:
    conn.execute("INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET"
                 " value=excluded.value, updated_at=excluded.updated_at", (STATE_KEY, dumps(state), now_iso()))


def _update(conn: sqlite3.Connection, source_id: str, fn) -> dict:
    """Lee, modifica y guarda el estado en una transacción (no llamar dentro de otra)."""
    with _state_lock, transaction(conn):
        state = load_state(conn)
        entry = state.get(source_id) if isinstance(state.get(source_id), dict) else {}
        fn(entry)
        state[source_id] = entry
        _save_state(conn, state)
        return entry


def is_paused(state: dict, source_id: str) -> str | None:
    """Motivo de la pausa si la fuente sigue en pausa; None si se puede consultar."""
    entry = state.get(source_id) or {}
    until = parse_iso(entry.get("paused_until")) if entry.get("paused_until") else None
    if until is not None and until > utcnow():
        return entry.get("reason") or T("source.paused_bare")
    return None


def record_ok(conn: sqlite3.Connection, source_id: str) -> None:
    entry = load_state(conn).get(source_id) or {}
    last = parse_iso(entry.get("last_ok")) if entry.get("last_ok") else None
    if not entry.get("failures") and not entry.get("paused_until") and last is not None \
            and (utcnow() - last).total_seconds() < 600:
        return  # nada que cambiar: evita escribir en cada búsqueda

    def fn(e: dict) -> None:
        if e.get("failures") or e.get("paused_until"):
            e.update(failures=0, paused_until=None, reason=None)
        e["last_ok"] = now_iso()
    _update(conn, source_id, fn)


def record_failure(conn: sqlite3.Connection, source_id: str, error: str) -> None:
    def fn(e: dict) -> None:
        e["failures"] = int(e.get("failures") or 0) + 1
        e["last_error"] = clip(error, 300)
        e["last_error_at"] = now_iso()
        if e["failures"] >= FAILURES_BEFORE_PAUSE:
            e["paused_until"] = (utcnow() + timedelta(seconds=FAILURE_PAUSE_SECONDS)).isoformat()
            e["reason"] = T("source.failures", n=e["failures"], error=clip(error, 120))
            e["failures"] = 0
    _update(conn, source_id, fn)
    log.info("Fuente %s: error %s", source_id, error)


def record_blocked(conn: sqlite3.Connection, source_id: str, exc: SourceBlocked) -> None:
    def fn(e: dict) -> None:
        e["paused_until"] = (utcnow() + timedelta(seconds=exc.pause_seconds)).isoformat()
        e["reason"] = clip(str(exc), 300)
        e["failures"] = 0
        e["last_error"] = clip(str(exc), 300)
        e["last_error_at"] = now_iso()
    _update(conn, source_id, fn)
    log.warning("Fuente %s en pausa %s s: %s", source_id, exc.pause_seconds, exc)


def set_flag(conn: sqlite3.Connection, source_id: str, flag: str, seconds: int, reason: str) -> None:
    """Marca temporal propia de una fuente (p. ej. «el plan no incluye sincronizadas»)."""
    def fn(e: dict) -> None:
        flags = e.get("flags") if isinstance(e.get("flags"), dict) else {}
        flags[flag] = {"until": (utcnow() + timedelta(seconds=seconds)).isoformat(), "reason": clip(reason, 200)}
        e["flags"] = flags
    _update(conn, source_id, fn)


def active_flags(state: dict, source_id: str) -> dict:
    flags = (state.get(source_id) or {}).get("flags") or {}
    now = utcnow()
    out = {}
    for k, v in flags.items():
        until = parse_iso(v.get("until")) if isinstance(v, dict) and v.get("until") else None
        if until is not None and until > now:
            out[k] = v
    return out


def resume(conn: sqlite3.Connection, source_id: str) -> None:
    def fn(e: dict) -> None:
        e.update(failures=0, paused_until=None, reason=None, flags={})
    _update(conn, source_id, fn)
