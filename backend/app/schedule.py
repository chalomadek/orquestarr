"""Franjas horarias para las tareas que consumen más recursos (IA y escaneos automáticos).

Formato de un horario (se guarda como ajuste JSON):
    {"enabled": true, "windows": [{"days": [0,1,2,3,4,5,6], "start": "01:00", "end": "08:00"}]}

- days: 0 = lunes … 6 = domingo (día en que EMPIEZA la franja).
- Una franja con end <= start cruza la medianoche (p. ej. 22:00-06:00 termina al día siguiente).
- start == end significa el día completo.
- Se usa la hora local del contenedor (variable TZ del .env).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DAY_NAMES = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]


def validate(x: Any) -> dict:
    if not isinstance(x, dict):
        raise ValueError("horario inválido")
    enabled = x.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("enabled debe ser verdadero o falso")
    windows = x.get("windows", [])
    if not isinstance(windows, list) or len(windows) > 14:
        raise ValueError("máximo 14 franjas")
    clean = []
    for i, w in enumerate(windows, 1):
        if not isinstance(w, dict):
            raise ValueError(f"franja {i} inválida")
        start, end = w.get("start"), w.get("end")
        if not (isinstance(start, str) and _HHMM.match(start) and isinstance(end, str) and _HHMM.match(end)):
            raise ValueError(f"franja {i}: use horas HH:MM")
        days = w.get("days", list(range(7)))
        if (not isinstance(days, list) or not days
                or not all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6 for d in days)):
            raise ValueError(f"franja {i}: indique al menos un día")
        clean.append({"days": sorted(set(days)), "start": start, "end": end})
    if enabled and not clean:
        raise ValueError("defina al menos una franja o desactive el horario")
    return {"enabled": enabled, "windows": clean}


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _intervals(sched: dict, around: datetime) -> list[tuple[datetime, datetime]]:
    """Intervalos concretos [inicio, fin) que tocan los días alrededor de `around` (de -1 a +8 días)."""
    base = around.replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for offset in range(-1, 9):
        day = base + timedelta(days=offset)
        for w in sched["windows"]:
            if day.weekday() not in w["days"]:
                continue
            s, e = _minutes(w["start"]), _minutes(w["end"])
            start = day + timedelta(minutes=s)
            end = day + timedelta(minutes=e if e > s else e + 24 * 60)
            out.append((start, end))
    out.sort()
    # Fusionar intervalos solapados o contiguos.
    merged: list[tuple[datetime, datetime]] = []
    for s, e in out:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def is_open(sched: dict, now: datetime | None = None) -> bool:
    if not sched.get("enabled"):
        return True
    now = now or datetime.now()
    return any(s <= now < e for s, e in _intervals(sched, now))


def next_change(sched: dict, now: datetime | None = None) -> datetime | None:
    """Próximo cierre (si está abierto) o próxima apertura (si está cerrado)."""
    if not sched.get("enabled"):
        return None
    now = now or datetime.now()
    for s, e in _intervals(sched, now):
        if s <= now < e:
            return e
        if s > now:
            return s
    return None


def status(sched: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now()
    nxt = next_change(sched, now)
    return {"enabled": bool(sched.get("enabled")), "open": is_open(sched, now),
            "next_change": nxt.astimezone().isoformat(timespec="minutes") if nxt else None}


def finish_time(sched: dict, work_seconds: float, now: datetime | None = None) -> datetime | None:
    """Hora local a la que terminaría `work_seconds` de trabajo respetando las franjas."""
    now = now or datetime.now()
    if work_seconds <= 0:
        return now
    if not sched.get("enabled"):
        return now + timedelta(seconds=work_seconds)
    remaining = work_seconds
    cursor = now
    for _ in range(400):  # hasta ~400 franjas (más de un año con una franja diaria)
        intervals = [(max(s, cursor), e) for s, e in _intervals(sched, cursor) if e > cursor]
        if not intervals:
            return None
        for s, e in intervals:
            span = (e - s).total_seconds()
            if span >= remaining:
                return s + timedelta(seconds=remaining)
            remaining -= span
            cursor = e
    return None
