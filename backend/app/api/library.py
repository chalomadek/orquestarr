"""Biblioteca, detalle de canción, audio y acciones masivas."""
from __future__ import annotations

import json
import sqlite3
import subprocess
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import queue
from ..db import history, loads, now_iso, transaction
from ..paths import UnsafePathError, resolve_in_music
from .deps import current_user, get_db

router = APIRouter(prefix="/api", tags=["library"])

SORTS = {
    "artist": "t.artist COLLATE NOCASE, t.album COLLATE NOCASE, t.title COLLATE NOCASE",
    "title": "t.title COLLATE NOCASE",
    "album": "t.album COLLATE NOCASE, t.path",
    "path": "t.path",
    "duration": "t.duration",
    "updated": "t.updated_at DESC",
    "state": "t.lyrics_state, t.artist COLLATE NOCASE",
}
BROWSER_PLAYABLE = {"mp3", "flac", "m4a", "aac", "ogg", "opus", "wav"}
MIME = {"mp3": "audio/mpeg", "flac": "audio/flac", "m4a": "audio/mp4", "aac": "audio/aac", "ogg": "audio/ogg",
        "opus": "audio/ogg", "wav": "audio/wav", "wma": "audio/x-ms-wma"}


def _track_row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d.pop("content_hash", None)
    return d


def _like(value: str) -> str:
    return f"%{value.replace('%', '').replace('_', '')}%"


class TrackFilter(BaseModel):
    """Criterios de filtrado de la biblioteca (los mismos de GET /api/tracks)."""
    q: str = Field(default="", max_length=200)
    title: str = Field(default="", max_length=200)
    artist: str = Field(default="", max_length=200)
    album: str = Field(default="", max_length=200)
    state: str = Field(default="", max_length=30)
    source: str = Field(default="", max_length=30)
    format: str = Field(default="", max_length=10)
    missing: bool = False


def _filter_where(f: TrackFilter) -> tuple[str, list]:
    where = ["t.missing=?"]
    params: list = [1 if f.missing else 0]
    if f.q.strip():
        where.append("(t.artist LIKE ? OR t.title LIKE ? OR t.album LIKE ? OR t.path LIKE ?)")
        params += [_like(f.q.strip())] * 4
    for col in ("title", "artist", "album"):
        value = getattr(f, col).strip()
        if value:
            where.append(f"t.{col} LIKE ?")
            params.append(_like(value))
    if f.state:
        where.append("t.lyrics_state=?")
        params.append(f.state)
    if f.source:
        where.append("t.lyrics_source=?")
        params.append(f.source)
    if f.format:
        where.append("t.format=?")
        params.append(f.format.lower())
    return " AND ".join(where), params


@router.get("/tracks")
def list_tracks(q: str = Query("", max_length=200), title: str = Query("", max_length=200),
                artist: str = Query("", max_length=200), album: str = Query("", max_length=200),
                state: str = Query("", max_length=30),
                source: str = Query("", max_length=30), fmt: str = Query("", alias="format", max_length=10),
                missing: bool = False, sort: str = "artist", page: int = Query(1, ge=1),
                size: int = Query(50, ge=1, le=500), user: dict = Depends(current_user),
                conn: sqlite3.Connection = Depends(get_db)):
    w, params = _filter_where(TrackFilter(q=q, title=title, artist=artist, album=album, state=state,
                                          source=source, format=fmt, missing=missing))
    total = conn.execute(f"SELECT COUNT(*) FROM tracks t WHERE {w}", params).fetchone()[0]
    order = SORTS.get(sort, SORTS["artist"])
    rows = conn.execute(
        f"SELECT t.*, (SELECT j.status FROM jobs j WHERE j.track_id=t.id ORDER BY j.id DESC LIMIT 1) AS job_status,"
        f" (SELECT j.type FROM jobs j WHERE j.track_id=t.id ORDER BY j.id DESC LIMIT 1) AS job_type"
        f" FROM tracks t WHERE {w} ORDER BY {order} LIMIT ? OFFSET ?",
        params + [size, (page - 1) * size]).fetchall()
    return {"total": total, "page": page, "size": size, "items": [_track_row(r) for r in rows]}


@router.get("/tracks/facets")
def facets(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    return {
        "states": {r[0]: r[1] for r in conn.execute(
            "SELECT lyrics_state, COUNT(*) FROM tracks WHERE missing=0 GROUP BY lyrics_state")},
        "sources": {r[0]: r[1] for r in conn.execute(
            "SELECT lyrics_source, COUNT(*) FROM tracks WHERE missing=0 AND lyrics_source IS NOT NULL"
            " GROUP BY lyrics_source")},
        "formats": {r[0]: r[1] for r in conn.execute(
            "SELECT format, COUNT(*) FROM tracks WHERE missing=0 GROUP BY format")},
        "missing": conn.execute("SELECT COUNT(*) FROM tracks WHERE missing=1").fetchone()[0],
    }


@router.get("/tracks/{track_id}")
def track_detail(track_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    t = conn.execute("SELECT * FROM tracks WHERE id=?", (track_id,)).fetchone()
    if t is None:
        raise HTTPException(404, "canción no encontrada")
    lyrics = [dict(r) | {"details": loads(r["details"])} for r in conn.execute(
        "SELECT * FROM lyrics WHERE track_id=? ORDER BY id DESC LIMIT 20", (track_id,))]
    jobs = [dict(r) | {"result": loads(r["result"]), "metrics": loads(r["metrics"]), "payload": loads(r["payload"])}
            for r in conn.execute("SELECT * FROM jobs WHERE track_id=? ORDER BY id DESC LIMIT 20", (track_id,))]
    hist = [dict(r) for r in conn.execute(
        "SELECT * FROM processing_history WHERE track_id=? ORDER BY id DESC LIMIT 50", (track_id,))]
    return {"track": _track_row(t), "lyrics": lyrics, "jobs": jobs, "history": hist}


@router.get("/tracks/{track_id}/audio")
def track_audio(track_id: int, transcode: bool = False, user: dict = Depends(current_user),
                conn: sqlite3.Connection = Depends(get_db)):
    t = conn.execute("SELECT path, format FROM tracks WHERE id=? AND missing=0", (track_id,)).fetchone()
    if t is None:
        raise HTTPException(404, "canción no encontrada")
    try:
        path = resolve_in_music(t["path"], must_exist=True)
    except (UnsafePathError, FileNotFoundError):
        raise HTTPException(404, "archivo no disponible")
    if not transcode and t["format"] in BROWSER_PLAYABLE:
        # FileResponse admite peticiones Range (necesario para buscar en el reproductor).
        return FileResponse(path, media_type=MIME.get(t["format"], "application/octet-stream"),
                            headers={"Cache-Control": "private, max-age=300"})
    # Transcodificación al vuelo a MP3 (p. ej. WMA). Solo lectura del original.
    proc = subprocess.Popen(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-map", "0:a:0", "-ac", "2",
         "-b:a", "192k", "-f", "mp3", "pipe:1"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def gen():
        try:
            while True:
                chunk = proc.stdout.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            proc.kill()
            proc.wait()
    return StreamingResponse(gen(), media_type="audio/mpeg")


class BulkAction(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=10000)
    action: Literal["lookup", "align", "transcribe", "cancel"]
    # Si se indica, la acción se aplica a TODAS las canciones que cumplen el filtro (las eliminadas
    # nunca se incluyen), salvo las de exclude_ids. Un filtro vacío equivale a toda la biblioteca.
    filter: TrackFilter | None = None
    exclude_ids: list[int] = Field(default_factory=list, max_length=10000)
    all_matching_state: str | None = Field(default=None, max_length=30)  # compatibilidad con 0.1


def _target_ids(conn: sqlite3.Connection, body: BulkAction) -> list[int]:
    f = body.filter
    if f is None and body.all_matching_state:
        f = TrackFilter(state=body.all_matching_state)
    if f is None:
        return list(dict.fromkeys(body.ids))
    w, params = _filter_where(f.model_copy(update={"missing": False}))
    excluded = set(body.exclude_ids)
    return [r[0] for r in conn.execute(f"SELECT t.id FROM tracks t WHERE {w} ORDER BY t.id", params)
            if r[0] not in excluded]


@router.post("/tracks/actions/preview")
def bulk_preview(body: BulkAction, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    """Cuenta cuántas canciones afectaría una acción masiva, sin encolar nada."""
    ids = _target_ids(conn, body)
    if not ids:
        return {"count": 0, "active": 0, "duration": 0}
    ids_json = json.dumps(ids)
    count, duration = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(t.duration), 0) FROM tracks t"
        " WHERE t.missing=0 AND t.id IN (SELECT value FROM json_each(?))", (ids_json,)).fetchone()
    active = conn.execute(
        f"SELECT COUNT(DISTINCT j.track_id) FROM jobs j WHERE j.status IN {queue._in(queue.ACTIVE)}"
        f" AND j.track_id IN (SELECT value FROM json_each(?))", (ids_json,)).fetchone()[0]
    return {"count": count, "active": active, "duration": duration}


@router.post("/tracks/actions")
def bulk_action(body: BulkAction, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    ids = _target_ids(conn, body)
    if not ids:
        raise HTTPException(422, "no se indicaron canciones")
    created = skipped = 0
    if body.action == "cancel":
        for tid in ids:
            for j in conn.execute(f"SELECT id FROM jobs WHERE track_id=? AND status IN {queue._in(queue.ACTIVE)}",
                                  (tid,)).fetchall():
                queue.cancel(conn, j["id"], user["username"])
                created += 1
        return {"ok": True, "affected": created}
    for tid in ids:
        with transaction(conn):
            t = conn.execute("SELECT id, missing FROM tracks WHERE id=?", (tid,)).fetchone()
            if t is None or t["missing"]:
                skipped += 1
                continue
            payload = None
            if body.action == "align":
                lyr = conn.execute("SELECT id FROM lyrics WHERE track_id=? AND kind='plain' AND status NOT IN"
                                   " ('rejected') ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
                if lyr is None:
                    skipped += 1
                    continue
                payload = {"lyrics_id": lyr["id"]}
            elif body.action == "transcribe":
                payload = {}
            jid = queue.enqueue(conn, tid, body.action, payload=payload, priority=1, reason="manual",
                                username=user["username"])
            if jid:
                created += 1
            else:
                skipped += 1
    with transaction(conn):
        history(conn, "manual", "bulk_action", f"Acción '{body.action}' sobre {len(ids)} canciones "
                f"({created} trabajos creados, {skipped} omitidos)", username=user["username"])
    return {"ok": True, "created": created, "skipped": skipped}


@router.post("/tracks/{track_id}/instrumental")
def mark_instrumental(track_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    with transaction(conn):
        if conn.execute("SELECT 1 FROM tracks WHERE id=?", (track_id,)).fetchone() is None:
            raise HTTPException(404, "canción no encontrada")
        conn.execute("UPDATE tracks SET lyrics_state='instrumental', lyrics_source='manual', updated_at=? WHERE id=?",
                     (now_iso(), track_id))
        conn.execute("UPDATE lyrics SET status='rejected', updated_at=? WHERE track_id=? AND status IN"
                     " ('review','conflict','candidate')", (now_iso(), track_id))
        history(conn, "manual", "marked_instrumental", "Marcada como instrumental", track_id=track_id,
                username=user["username"])
    return {"ok": True}
