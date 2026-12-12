"""Revisión manual: edición de letra/timestamps, aprobación, descarte, reproceso."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import queue
from ..db import dumps, history, loads, now_iso, transaction
from ..lyrics import lrc
from ..lyrics.writer import LrcConflict, write_lrc
from ..paths import UnsafePathError
from .deps import current_user, get_db

router = APIRouter(prefix="/api", tags=["review"])


@router.get("/review")
def review_list(page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=200),
                user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    total = conn.execute("SELECT COUNT(*) FROM tracks WHERE missing=0 AND lyrics_state IN ('review','conflict')"
                         ).fetchone()[0]
    rows = conn.execute(
        "SELECT t.*, (SELECT l.id FROM lyrics l WHERE l.track_id=t.id AND l.status IN ('review','conflict')"
        " ORDER BY l.id DESC LIMIT 1) AS lyrics_id,"
        " (SELECT l.quality_score FROM lyrics l WHERE l.track_id=t.id AND l.status IN ('review','conflict')"
        " ORDER BY l.id DESC LIMIT 1) AS quality_score,"
        " COALESCE((SELECT json_extract(l.details,'$.review_reason') FROM lyrics l WHERE l.track_id=t.id AND"
        " l.status IN ('review','conflict') ORDER BY l.id DESC LIMIT 1),"
        " (SELECT j.error FROM jobs j WHERE j.track_id=t.id AND j.status='review' ORDER BY j.id DESC LIMIT 1))"
        " AS review_reason"
        " FROM tracks t WHERE t.missing=0 AND t.lyrics_state IN ('review','conflict')"
        " ORDER BY t.updated_at DESC LIMIT ? OFFSET ?", (size, (page - 1) * size)).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d.pop("content_hash", None)
        items.append(d)
    return {"total": total, "items": items}


@router.get("/lyrics/{lyrics_id}")
def get_lyrics(lyrics_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    r = conn.execute("SELECT * FROM lyrics WHERE id=?", (lyrics_id,)).fetchone()
    if r is None:
        raise HTTPException(404, "letra no encontrada")
    d = dict(r)
    d["details"] = loads(d["details"])
    return d


class SaveIn(BaseModel):
    track_id: int
    content: str = Field(min_length=1, max_length=200_000)
    lyrics_id: int | None = None
    overwrite: bool = False   # autorización explícita para reemplazar un .lrc existente


@router.post("/review/save")
def save_lyrics(body: SaveIn, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    track = conn.execute("SELECT * FROM tracks WHERE id=? AND missing=0", (body.track_id,)).fetchone()
    if track is None:
        raise HTTPException(404, "canción no encontrada")
    track = dict(track)
    parsed = lrc.parse(body.content)
    v = lrc.validate(parsed, track["duration"])
    if not v.valid:
        raise HTTPException(422, "LRC no válido: " + "; ".join(v.errors))
    original = None
    if body.lyrics_id:
        original = conn.execute("SELECT * FROM lyrics WHERE id=? AND track_id=?",
                                (body.lyrics_id, body.track_id)).fetchone()
    edited = original is None or original["content"].strip() != body.content.strip()
    source = "manual" if edited else original["source"]
    meta = {"ar": track["artist"] or "", "ti": track["title"] or "", "al": track["album"] or ""}
    content = lrc.serialize(lrc.normalize_lines(parsed.lines), meta)
    try:
        res = write_lrc(track["path"], content, overwrite=body.overwrite)
    except LrcConflict as exc:
        raise HTTPException(409, f"Ya existe {exc.path.name}. Confirme explícitamente para reemplazarlo "
                                 "(se guardará una copia del original).")
    except (UnsafePathError, FileNotFoundError, PermissionError) as exc:
        raise HTTPException(500, f"no se pudo escribir el archivo: {type(exc).__name__}")
    with transaction(conn):
        ts = now_iso()
        times = [ln.time for ln in parsed.lines if ln.time is not None]
        cur = conn.execute(
            "INSERT INTO lyrics(track_id, source, kind, content, language, quality_score, status, file_path,"
            " line_count, first_ts, last_ts, details, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (track["id"], source, "synced", content, original["language"] if original else None, v.score, "written",
             res.rel_path, len(parsed.text_lines), min(times), max(times),
             dumps({"approved_by": user["username"], "edited": edited, "from_lyrics_id": body.lyrics_id,
                    "overwritten": res.overwritten,
                    "backup": str(res.backup_path) if res.backup_path else None}), ts, ts))
        conn.execute("UPDATE lyrics SET status='superseded', updated_at=? WHERE track_id=? AND id<>? AND status IN"
                     " ('review','conflict','candidate','written','found')", (ts, track["id"], cur.lastrowid))
        conn.execute("UPDATE tracks SET lyrics_state='synced', lyrics_source=?, has_external_lrc=1, updated_at=?"
                     " WHERE id=?", (source, ts, track["id"]))
        conn.execute("UPDATE jobs SET status='completed', updated_at=? WHERE track_id=? AND status='review'",
                     (ts, track["id"]))
        history(conn, "manual", "lyrics_saved" if edited else "lyrics_approved",
                ("Letra editada y guardada" if edited else "Letra aprobada") +
                (" (reemplazó un .lrc existente; copia en respaldos)" if res.overwritten else ""),
                track_id=track["id"], username=user["username"], details={"lyrics_id": cur.lastrowid})
    return {"ok": True, "lyrics_id": cur.lastrowid, "path": res.rel_path, "overwritten": res.overwritten,
            "score": v.score, "warnings": v.warnings}


class ValidateIn(BaseModel):
    content: str = Field(max_length=200_000)
    duration: float | None = None


@router.post("/review/validate")
def validate_lyrics(body: ValidateIn, user: dict = Depends(current_user)):
    parsed = lrc.parse(body.content)
    v = lrc.validate(parsed, body.duration)
    return {"valid": v.valid, "score": v.score, "errors": v.errors, "warnings": v.warnings, "stats": v.stats}


@router.post("/lyrics/{lyrics_id}/discard")
def discard(lyrics_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    with transaction(conn):
        r = conn.execute("SELECT * FROM lyrics WHERE id=?", (lyrics_id,)).fetchone()
        if r is None:
            raise HTTPException(404, "letra no encontrada")
        conn.execute("UPDATE lyrics SET status='rejected', updated_at=? WHERE id=?", (now_iso(), lyrics_id))
        remaining = conn.execute("SELECT 1 FROM lyrics WHERE track_id=? AND status IN ('review','conflict')",
                                 (r["track_id"],)).fetchone()
        if not remaining:
            # El .lrc existente (si lo hay) sigue en disco sin cambios. No se reprocesa
            # automáticamente para evitar bucles; el usuario puede reprocesar a mano.
            valid_found = conn.execute("SELECT 1 FROM lyrics WHERE track_id=? AND kind='synced' AND status IN"
                                       " ('found','written')", (r["track_id"],)).fetchone()
            conn.execute("UPDATE tracks SET lyrics_state=?, updated_at=? WHERE id=?",
                         ("synced" if valid_found else "none", now_iso(), r["track_id"]))
        conn.execute("UPDATE jobs SET status='completed', updated_at=? WHERE track_id=? AND status='review'",
                     (now_iso(), r["track_id"]))
        history(conn, "manual", "lyrics_discarded", f"Resultado descartado ({r['source']})", track_id=r["track_id"],
                username=user["username"], details={"lyrics_id": lyrics_id})
    return {"ok": True}


class ReprocessIn(BaseModel):
    mode: str = Field(pattern="^(lookup|align|transcribe)$")


@router.post("/tracks/{track_id}/reprocess")
def reprocess(track_id: int, body: ReprocessIn, user: dict = Depends(current_user),
              conn: sqlite3.Connection = Depends(get_db)):
    with transaction(conn):
        t = conn.execute("SELECT * FROM tracks WHERE id=? AND missing=0", (track_id,)).fetchone()
        if t is None:
            raise HTTPException(404, "canción no encontrada")
        payload = None
        if body.mode == "align":
            lyr = conn.execute("SELECT id FROM lyrics WHERE track_id=? AND kind='plain' AND status<>'rejected'"
                               " ORDER BY id DESC LIMIT 1", (track_id,)).fetchone()
            if lyr is None:
                raise HTTPException(409, "no hay letra sin sincronizar para alinear")
            payload = {"lyrics_id": lyr["id"]}
        elif body.mode == "transcribe":
            payload = {}
        jid = queue.enqueue(conn, track_id, body.mode, payload=payload, priority=2, reason="reproceso manual",
                            username=user["username"])
    if jid is None:
        raise HTTPException(409, "la canción ya tiene un trabajo activo")
    return {"job_id": jid}
