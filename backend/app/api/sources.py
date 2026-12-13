"""Estado de las fuentes de letras y resumen de la última búsqueda masiva."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import queue, settings_store
from ..db import history, loads, transaction
from ..lyrics import sources
from ..lyrics.lrclib import MatchResult
from .deps import current_user, get_db

router = APIRouter(prefix="/api", tags=["sources"])

BATCH_KEY = "_last_lookup_batch"
TEST_TRACK = {"artist": "Coldplay", "title": "Yellow", "album": "Parachutes", "duration": 267.0}


@router.get("/lyrics-sources")
def list_sources(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    cfg = settings_store.get_all(conn)
    state = sources.load_state(conn)
    out = []
    for i, entry in enumerate(cfg["lyrics_sources"]):
        cls = sources.SOURCES[entry["id"]]
        st = state.get(entry["id"]) or {}
        out.append({
            "id": cls.id, "label": cls.label, "order": i, "enabled": entry["enabled"],
            "official": cls.official, "synced": cls.synced, "key_setting": cls.key_setting or None,
            "key_required": cls.key_required, "has_key": bool(cfg.get(cls.key_setting)) if cls.key_setting else False,
            "paused": sources.is_paused(state, cls.id), "paused_until": st.get("paused_until"),
            "last_ok": st.get("last_ok"), "last_error": st.get("last_error"), "last_error_at": st.get("last_error_at"),
            "notes": {k: v.get("reason") for k, v in sources.active_flags(state, cls.id).items()},
        })
    return {"lrclib_enabled": cfg["lrclib_enabled"], "sources": out}


@router.post("/lyrics-sources/{source_id}/resume")
def resume_source(source_id: str, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    if source_id not in sources.SOURCES:
        raise HTTPException(404, "fuente desconocida")
    sources.resume(conn, source_id)
    with transaction(conn):
        history(conn, "manual", "source_resumed", f"Fuente {sources.SOURCES[source_id].label} reanudada",
                username=user["username"])
    return {"ok": True}


class SourceTest(BaseModel):
    key: str = Field(default="", max_length=300)


@router.post("/lyrics-sources/{source_id}/test")
def test_source(source_id: str, body: SourceTest, user: dict = Depends(current_user),
                conn: sqlite3.Connection = Depends(get_db)):
    """Busca una canción conocida con los datos del formulario (la clave aún sin guardar).

    No pausa la fuente ni cuenta como fallo: solo informa.
    """
    cls = sources.SOURCES.get(source_id)
    if cls is None:
        raise HTTPException(404, "fuente desconocida")
    cfg = settings_store.get_all(conn)
    if cls.key_setting and body.key and body.key != settings_store.SECRET_MASK:
        cfg = {**cfg, cls.key_setting: body.key.strip()}
    src = sources.build(source_id, cfg)
    try:
        if not src.usable:
            raise HTTPException(422, f"{cls.label} necesita una clave de API")
        t = TEST_TRACK
        res: MatchResult = sources.find_in(src, t["artist"], t["title"], t["album"], t["duration"],
                                           cfg["lrclib_min_score"])
    except (sources.SourceBlocked, sources.SourceError) as exc:
        raise HTTPException(502, str(exc))
    finally:
        src.close()
    notes = getattr(src, "flags_to_set", {})
    best = res.best
    if best is None:
        msg = f"{cls.label} respondió, pero no encontró la canción de prueba (Coldplay – Yellow)"
    elif best.synced:
        msg = f"{cls.label} funciona: encontró la letra sincronizada de la canción de prueba"
    elif best.plain:
        msg = f"{cls.label} funciona, pero solo entregó letra sin sincronizar"
    else:
        msg = f"{cls.label} respondió, sin letra para la canción de prueba"
    if notes:
        msg += " (" + "; ".join(notes.values()) + ")"
    return {"ok": True, "message": msg}


def _base(source: str | None) -> str | None:
    if not source:
        return None
    for suffix in ("_synced", "_plain"):
        if source.endswith(suffix):
            return source[: -len(suffix)]
    return source


@router.get("/lookup-batch")
def lookup_batch(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    """Resumen de la última búsqueda masiva: qué se encontró y en qué fuente."""
    row = conn.execute("SELECT value FROM settings WHERE key=?", (BATCH_KEY,)).fetchone()
    batch = loads(row["value"], None) if row else None
    if not isinstance(batch, dict):
        return {"batch": None}
    out = {"batch": batch, "total": 0, "in_progress": 0, "synced": {}, "plain": {}, "not_found": 0, "review": 0,
           "instrumental": 0, "error": 0, "cancelled": 0}
    for j in conn.execute("SELECT status, result FROM jobs WHERE type='lookup' AND json_extract(payload, '$.batch')=?",
                          (batch["id"],)):
        out["total"] += 1
        status = j["status"]
        if status in queue.ACTIVE:
            out["in_progress"] += 1
            continue
        if status in ("error", "cancelled"):
            out[status] += 1
            continue
        res = loads(j["result"], {}) or {}
        outcome = str(res.get("outcome") or "")
        src = _base(res.get("source"))
        if status == "review":
            out["review"] += 1
        elif outcome == "instrumental":
            out["instrumental"] += 1
        elif outcome == "plain_found":
            out["plain"][src or "?"] = out["plain"].get(src or "?", 0) + 1
        elif outcome == "not_found":
            out["not_found"] += 1
        else:
            out["synced"][src or "?"] = out["synced"].get(src or "?", 0) + 1
    return out
