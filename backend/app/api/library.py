"""Biblioteca, detalle de canción, audio y acciones masivas."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import embed, estimates, queue
from ..db import history, loads, now_iso, transaction
from ..paths import UnsafePathError, resolve_in_music
from .deps import current_user, get_db
from ..i18n import T

router = APIRouter(prefix="/api", tags=["library"])

# Cada orden es una lista de expresiones; el sentido descendente invierte todas.
SORTS = {
    "artist": ["t.artist COLLATE TEXTO", "t.album COLLATE TEXTO", "t.title COLLATE TEXTO"],
    "title": ["t.title COLLATE TEXTO"],
    "album": ["t.album COLLATE TEXTO", "t.path"],
    "path": ["t.path"],
    "duration": ["t.duration"],
    "updated": ["t.updated_at"],
    "state": ["t.lyrics_state", "t.artist COLLATE TEXTO"],
}
DEFAULT_DESC = {"updated"}
STATES = ("unchecked", "synced", "plain", "none", "instrumental", "review", "conflict", "error", "processing")
ALBUM_ARTIST = "COALESCE(NULLIF(t.album_artist, ''), t.artist, '')"


def _order(sort: str, direction: str) -> str:
    cols = SORTS.get(sort, SORTS["artist"])
    desc = direction == "desc" if direction in ("asc", "desc") else sort in DEFAULT_DESC
    return ", ".join(f"{c} {'DESC' if desc else 'ASC'}" for c in cols) + ", t.id"


BROWSER_PLAYABLE = {"mp3", "flac", "m4a", "aac", "ogg", "opus", "wav"}
MIME = {"mp3": "audio/mpeg", "flac": "audio/flac", "m4a": "audio/mp4", "aac": "audio/aac", "ogg": "audio/ogg",
        "opus": "audio/ogg", "wav": "audio/wav", "wma": "audio/x-ms-wma"}


def _track_row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d.pop("content_hash", None)
    return d


def _like(value: str) -> str:
    return f"%{value.replace('%', '').replace('_', '')}%"


class Group(BaseModel):
    """Artista (by=artist) o álbum + artista del álbum (by=album), con coincidencia exacta."""
    by: Literal["artist", "album"]
    artist: str = Field(default="", max_length=300)
    album: str = Field(default="", max_length=300)


class TrackFilter(BaseModel):
    """Criterios de filtrado de la biblioteca (los mismos de GET /api/tracks)."""
    q: str = Field(default="", max_length=200)
    title: str = Field(default="", max_length=200)
    artist: str = Field(default="", max_length=200)
    album: str = Field(default="", max_length=200)
    state: str = Field(default="", max_length=200)  # uno o varios estados separados por comas
    source: str = Field(default="", max_length=30)
    format: str = Field(default="", max_length=10)
    missing: bool = False
    groups: list[Group] = Field(default_factory=list, max_length=2000)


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
    wanted = [x for x in (s.strip() for s in f.state.split(",")) if x]
    states = [x for x in wanted if x in STATES]
    conds = []
    if states:
        conds.append(f"t.lyrics_state IN ({','.join('?' * len(states))})")
        params += states
    if "skipped" in wanted:
        conds.append("t.skipped=1")
    if wanted and not conds:
        where.append("0")  # estado desconocido: ningún resultado
    elif conds:
        where.append("(" + " OR ".join(conds) + ")")
    if f.source:
        where.append("t.lyrics_source=?")
        params.append(f.source)
    if f.format:
        where.append("t.format=?")
        params.append(f.format.lower())
    if f.groups:
        ors = []
        for g in f.groups:
            if g.by == "artist":
                ors.append("IFNULL(t.artist, '')=?")
                params.append(g.artist)
            else:
                ors.append(f"(IFNULL(t.album, '')=? AND {ALBUM_ARTIST}=?)")
                params += [g.album, g.artist]
        where.append("(" + " OR ".join(ors) + ")")
    return " AND ".join(where), params


def _groups_param(raw: str) -> list[Group]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if not isinstance(data, list) or len(data) > 2000:
            raise ValueError
        return [Group(**g) for g in data]
    except (ValueError, TypeError):
        raise HTTPException(422, T("library.bad_groups"))


@router.get("/tracks")
def list_tracks(q: str = Query("", max_length=200), title: str = Query("", max_length=200),
                artist: str = Query("", max_length=200), album: str = Query("", max_length=200),
                state: str = Query("", max_length=200), source: str = Query("", max_length=30),
                fmt: str = Query("", alias="format", max_length=10), groups: str = Query("", max_length=200000),
                missing: bool = False, sort: str = "artist", dir: str = Query("", max_length=4),
                page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=500), user: dict = Depends(current_user),
                conn: sqlite3.Connection = Depends(get_db)):
    w, params = _filter_where(TrackFilter(q=q, title=title, artist=artist, album=album, state=state,
                                          source=source, format=fmt, missing=missing, groups=_groups_param(groups)))
    total = conn.execute(f"SELECT COUNT(*) FROM tracks t WHERE {w}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT t.*, (SELECT j.status FROM jobs j WHERE j.track_id=t.id ORDER BY j.id DESC LIMIT 1) AS job_status,"
        f" (SELECT j.type FROM jobs j WHERE j.track_id=t.id ORDER BY j.id DESC LIMIT 1) AS job_type"
        f" FROM tracks t WHERE {w} ORDER BY {_order(sort, dir)} LIMIT ? OFFSET ?",
        params + [size, (page - 1) * size]).fetchall()
    return {"total": total, "page": page, "size": size, "items": [_track_row(r) for r in rows]}


GROUP_SORTS = {"name": "name COLLATE TEXTO", "tracks": "tracks", "pending": "pending", "duration": "duration"}


@router.get("/tracks/groups")
def track_groups(by: Literal["artist", "album"] = "artist", q: str = Query("", max_length=200),
                 title: str = Query("", max_length=200), artist: str = Query("", max_length=200),
                 album: str = Query("", max_length=200), state: str = Query("", max_length=200),
                 source: str = Query("", max_length=30), fmt: str = Query("", alias="format", max_length=10),
                 sort: str = "name", dir: str = Query("", max_length=4), page: int = Query(1, ge=1),
                 size: int = Query(50, ge=1, le=500), user: dict = Depends(current_user),
                 conn: sqlite3.Connection = Depends(get_db)):
    """Artistas o álbumes de las canciones que cumplen el filtro, con su cobertura de letras."""
    w, params = _filter_where(TrackFilter(q=q, title=title, artist=artist, album=album, state=state,
                                          source=source, format=fmt))
    if by == "artist":
        cols, key = "IFNULL(t.artist, '') AS name, '' AS album", "IFNULL(t.artist, '')"
    else:
        cols = f"IFNULL(t.album, '') AS album, {ALBUM_ARTIST} AS name"
        key = f"IFNULL(t.album, ''), {ALBUM_ARTIST}"
    base = (f"SELECT {cols}, COUNT(*) AS tracks, COALESCE(SUM(t.duration), 0) AS duration,"
            f" SUM(t.lyrics_state IN ('synced','instrumental')) AS done,"
            f" SUM(t.lyrics_state NOT IN ('synced','instrumental')) AS pending"
            f" FROM tracks t WHERE {w} GROUP BY {key}")
    total = conn.execute(f"SELECT COUNT(*) FROM ({base})", params).fetchone()[0]
    order_col = GROUP_SORTS.get(sort, GROUP_SORTS["name"])
    if by == "album" and sort == "name":
        order_col = "album COLLATE TEXTO"
    desc = dir == "desc" if dir in ("asc", "desc") else sort in ("tracks", "pending", "duration")
    rows = conn.execute(f"{base} ORDER BY {order_col} {'DESC' if desc else 'ASC'}, name COLLATE TEXTO"
                        f" LIMIT ? OFFSET ?", params + [size, (page - 1) * size]).fetchall()
    items = [{"by": by, "artist": r["name"], "album": r["album"], "tracks": r["tracks"], "duration": r["duration"],
              "done": r["done"], "pending": r["pending"]} for r in rows]
    return {"total": total, "page": page, "size": size, "items": items}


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
        raise HTTPException(404, T("track.not_found"))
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
        raise HTTPException(404, T("track.not_found"))
    try:
        path = resolve_in_music(t["path"], must_exist=True)
    except (UnsafePathError, FileNotFoundError):
        raise HTTPException(404, T("track.file_unavailable"))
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
    action: Literal["lookup", "align", "transcribe", "cancel", "skip", "unskip", "embed"]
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
    omitted = conn.execute("SELECT COUNT(*) FROM tracks t WHERE t.missing=0 AND t.skipped=1"
                           " AND t.id IN (SELECT value FROM json_each(?))", (ids_json,)).fetchone()[0]
    if body.action in ("skip", "unskip"):
        return {"count": count, "active": active, "duration": duration, "omitted": omitted}
    if body.action == "embed":
        return {"count": count, "active": 0, "duration": duration, "omitted": omitted,
                "eligible": len(_embed_targets(conn, ids))}
    if body.action == "lookup":
        # Las transcripciones pendientes (sin empezar) se cancelan para buscar antes la letra.
        replaced = conn.execute(
            "SELECT COUNT(DISTINCT j.track_id) FROM jobs j WHERE j.type='transcribe' AND j.status='pending'"
            " AND j.track_id IN (SELECT value FROM json_each(?))", (ids_json,)).fetchone()[0]
        return {"count": count, "active": active - replaced, "duration": duration, "replaces": replaced,
                "omitted": omitted}
    out = {"count": count, "active": active, "duration": duration, "omitted": omitted}
    if body.action in queue.AI_TYPES:
        new_audio = conn.execute(
            f"SELECT COALESCE(SUM(t.duration), 0) FROM tracks t WHERE t.missing=0 AND t.skipped=0"
            f" AND t.id IN (SELECT value FROM json_each(?)) AND NOT EXISTS (SELECT 1 FROM jobs j"
            f" WHERE j.track_id=t.id AND j.status IN {queue._in(queue.ACTIVE)})", (ids_json,)).fetchone()[0]
        out["estimate"] = estimates.for_audio(conn, body.action, new_audio)
    return out


@router.post("/tracks/actions")
def bulk_action(body: BulkAction, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    ids = _target_ids(conn, body)
    if not ids:
        raise HTTPException(422, T("library.no_tracks"))
    created = skipped = 0
    if body.action == "cancel":
        for tid in ids:
            for j in conn.execute(f"SELECT id FROM jobs WHERE track_id=? AND status IN {queue._in(queue.ACTIVE)}",
                                  (tid,)).fetchall():
                queue.cancel(conn, j["id"], user["username"])
                created += 1
        return {"ok": True, "affected": created}
    if body.action == "embed":
        if not embed.enabled(conn):
            raise HTTPException(409, T("embed.disabled"))
        targets = _embed_targets(conn, ids)
        with transaction(conn):
            for tid in targets:
                embed.enqueue(conn, tid, trigger="bulk", username=user["username"])
            history(conn, "manual", "bulk_action", T("hist.bulk_jobs", action=T("action.embed"), n=len(ids),
                                                     created=len(targets), skipped=len(ids) - len(targets)),
                    username=user["username"])
        return {"ok": True, "created": len(targets), "skipped": len(ids) - len(targets), "replaced": 0}
    if body.action in ("skip", "unskip"):
        for tid in ids:
            if body.action == "skip":
                skip_track(conn, tid, user["username"])
                created += 1
            elif conn.execute("SELECT skipped FROM tracks WHERE id=?", (tid,)).fetchone()[0]:
                unskip_track(conn, tid, user["username"])
                created += 1
            else:
                skipped += 1
        with transaction(conn):
            history(conn, "manual", "bulk_action", T("hist.bulk_changed", action=T("action." + body.action), n=len(ids), changed=created, unchanged=skipped), username=user["username"])
        return {"ok": True, "created": created, "skipped": skipped, "replaced": 0}
    batch = None
    if body.action == "lookup":
        batch = {"id": int(time.time() * 1000), "started_at": now_iso(), "count": len(ids),
                 "username": user["username"]}
        with transaction(conn):
            conn.execute("INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET"
                         " value=excluded.value, updated_at=excluded.updated_at",
                         ("_last_lookup_batch", json.dumps(batch), now_iso()))
    replaced = 0
    for tid in ids:
        if body.action == "lookup":
            for j in conn.execute("SELECT id FROM jobs WHERE track_id=? AND type='transcribe' AND status='pending'",
                                  (tid,)).fetchall():
                if queue.cancel(conn, j["id"], user["username"]) == "cancelled":
                    replaced += 1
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
                payload = {"force_voice": True}  # pedido a mano: sin la comprobación de instrumental
            elif batch is not None:
                payload = {"batch": batch["id"]}
            jid = queue.enqueue(conn, tid, body.action, payload=payload, priority=1, reason=T("reason.manual"),
                                username=user["username"])
            if jid:
                created += 1
            else:
                skipped += 1
    with transaction(conn):
        history(conn, "manual", "bulk_action", (T("hist.bulk_jobs_replaced", action=T("action." + body.action), n=len(ids), created=created, skipped=skipped, replaced=replaced)
                 if replaced else T("hist.bulk_jobs", action=T("action." + body.action), n=len(ids), created=created, skipped=skipped)),
                username=user["username"])
    return {"ok": True, "created": created, "skipped": skipped, "replaced": replaced}


def _embed_targets(conn: sqlite3.Connection, ids: list[int]) -> list[int]:
    """Canciones de la lista con .lrc y en un formato que admite letra incrustada."""
    rows = conn.execute("SELECT id, path FROM tracks WHERE missing=0 AND has_external_lrc=1"
                        " AND id IN (SELECT value FROM json_each(?))", (json.dumps(ids),)).fetchall()
    return [r["id"] for r in rows if embed.kind_for(r["path"])]


def skip_track(conn: sqlite3.Connection, track_id: int, username: str) -> None:
    """Omite la canción (p. ej. instrumental): no se vuelve a buscar ni transcribir, aunque cambie el archivo.

    Cancela sus trabajos activos y rechaza las letras pendientes. No toca archivos en disco.
    """
    if conn.execute("SELECT 1 FROM tracks WHERE id=?", (track_id,)).fetchone() is None:
        raise HTTPException(404, T("track.not_found"))
    for j in conn.execute(f"SELECT id FROM jobs WHERE track_id=? AND status IN {queue._in(queue.ACTIVE)}",
                          (track_id,)).fetchall():
        queue.cancel(conn, j["id"], username)
    with transaction(conn):
        ts = now_iso()
        conn.execute("UPDATE tracks SET skipped=1, lyrics_state='instrumental', lyrics_source='manual', updated_at=?"
                     " WHERE id=?", (ts, track_id))
        conn.execute("UPDATE lyrics SET status='rejected', updated_at=? WHERE track_id=? AND status IN"
                     " ('review','conflict','candidate')", (ts, track_id))
        conn.execute("UPDATE jobs SET status='completed', updated_at=? WHERE track_id=? AND status='review'",
                     (ts, track_id))
        history(conn, "manual", "track_skipped", T("hist.track_skipped"),
                track_id=track_id, username=username)


def unskip_track(conn: sqlite3.Connection, track_id: int, username: str) -> int | None:
    """Quita la omisión y encola una búsqueda de letra."""
    with transaction(conn):
        t = conn.execute("SELECT skipped, missing FROM tracks WHERE id=?", (track_id,)).fetchone()
        if t is None:
            raise HTTPException(404, T("track.not_found"))
        if not t["skipped"]:
            return None
        conn.execute("UPDATE tracks SET skipped=0, lyrics_state='unchecked', lyrics_source=NULL, updated_at=?"
                     " WHERE id=?", (now_iso(), track_id))
        history(conn, "manual", "track_unskipped", T("hist.track_unskipped"),
                track_id=track_id, username=username)
        if t["missing"]:
            return None
        return queue.enqueue(conn, track_id, "lookup", priority=1, reason=T("reason.unskipped"), username=username)


@router.post("/tracks/{track_id}/skip")
@router.post("/tracks/{track_id}/instrumental")  # compatibilidad con 0.4
def mark_skipped(track_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    skip_track(conn, track_id, user["username"])
    return {"ok": True}


@router.post("/tracks/{track_id}/unskip")
def unmark_skipped(track_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    jid = unskip_track(conn, track_id, user["username"])
    return {"ok": True, "job_id": jid}
