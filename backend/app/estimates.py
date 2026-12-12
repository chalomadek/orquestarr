"""Estimaciones de tiempo de la IA a partir de los trabajos ya medidos en este NAS.

Se usa la razón (segundos de procesamiento / segundos de audio) de los últimos
trabajos terminados de cada tipo. Mientras no haya suficientes mediciones se usa un
rango inicial orientativo, y la respuesta lo indica con measured=False.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

from . import queue, schedule, settings_store
from .db import loads, parse_iso

SAMPLE_LIMIT = 30
MIN_SAMPLES = 3
# Rango inicial (no medido en el N100): 10-15 min por canción de 4 min.
FALLBACK = (2.5, 3.75)


def _quantile(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    pos = (len(xs) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def ratios(conn: sqlite3.Connection) -> dict:
    out = {}
    for jtype in queue.AI_TYPES:
        rows = conn.execute(
            "SELECT j.metrics, j.started_at, j.finished_at, t.duration FROM jobs j JOIN tracks t ON t.id=j.track_id"
            " WHERE j.type=? AND j.status IN ('completed','review') AND t.duration>0 AND j.finished_at IS NOT NULL"
            " ORDER BY j.id DESC LIMIT ?", (jtype, SAMPLE_LIMIT)).fetchall()
        values = []
        for r in rows:
            m = loads(r["metrics"], {}) or {}
            secs = m.get("seconds") if isinstance(m, dict) else None
            if not isinstance(secs, (int, float)):
                start, end = parse_iso(r["started_at"]), parse_iso(r["finished_at"])
                secs = (end - start).total_seconds() if start and end else None
            if secs and secs > 0:
                values.append(secs / r["duration"])
        if len(values) >= MIN_SAMPLES:
            out[jtype] = {"measured": True, "samples": len(values), "median": round(_quantile(values, 0.5), 3),
                          "low": round(_quantile(values, 0.25), 3), "high": round(_quantile(values, 0.75), 3)}
        else:
            out[jtype] = {"measured": False, "samples": len(values), "median": round(sum(FALLBACK) / 2, 3),
                          "low": FALLBACK[0], "high": FALLBACK[1]}
    return out


def for_audio(conn: sqlite3.Connection, jtype: str, audio_seconds: float, r: dict | None = None) -> dict:
    r = (r or ratios(conn))[jtype]
    return {"low": round(audio_seconds * r["low"]), "high": round(audio_seconds * r["high"]),
            "measured": r["measured"], "samples": r["samples"]}


def queue_estimate(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    """Trabajo de IA restante (pendiente + resto del que está en curso) y hora estimada de fin."""
    r = ratios(conn)
    low = high = 0.0
    pending = 0
    for row in conn.execute(
            f"SELECT j.type, j.status, j.progress, COALESCE(t.duration, 0) AS duration FROM jobs j"
            f" JOIN tracks t ON t.id=j.track_id WHERE j.type IN {queue._in(queue.AI_TYPES)}"
            f" AND j.status IN {queue._in(queue.ACTIVE)}"):
        left = 1.0 - (row["progress"] or 0.0) if row["status"] != "pending" else 1.0
        low += row["duration"] * r[row["type"]]["low"] * left
        high += row["duration"] * r[row["type"]]["high"] * left
        pending += 1
    sched = settings_store.get(conn, "ai_schedule")
    end_low = schedule.finish_time(sched, low, now) if pending else None
    end_high = schedule.finish_time(sched, high, now) if pending else None
    return {
        "jobs": pending,
        "low": round(low), "high": round(high),
        "finish_low": end_low.astimezone().isoformat(timespec="minutes") if end_low else None,
        "finish_high": end_high.astimezone().isoformat(timespec="minutes") if end_high else None,
        "measured": all(v["measured"] for v in r.values()),
        "ratios": r,
    }
