"""Revisión manual: edición de letra/timestamps, aprobación, descarte, reproceso."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import lrclib_publish, queue
from ..db import dumps, history, loads, now_iso, transaction
from ..lyrics import lrc
from ..lyrics.writer import LrcConflict, read_text_file, write_lrc
from ..paths import UnsafePathError, lrc_path_for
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
    publish: bool | None = None  # publicar en LRCLIB (None = según la opción automática)


@router.post("/review/save")
def save_lyrics(body: SaveIn, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    track = conn.execute("SELECT * FROM tracks WHERE id=? AND missing=0", (body.track_id,)).fetchone()
    if track is None:
        raise HTTPException(404, "canción no encontrada")
    return _save(conn, dict(track), body.content, body.lyrics_id, body.overwrite, user["username"],
                 publish=body.publish)


def _save(conn: sqlite3.Connection, track: dict, body_content: str, lyrics_id: int | None, overwrite: bool,
          username: str, publish: bool | None = None) -> dict:
    parsed = lrc.parse(body_content)
    v = lrc.validate(parsed, track["duration"])
    if not v.valid:
        raise HTTPException(422, "LRC no válido: " + "; ".join(v.errors))
    original = None
    if lyrics_id:
        original = conn.execute("SELECT * FROM lyrics WHERE id=? AND track_id=?",
                                (lyrics_id, track["id"])).fetchone()
    edited = original is None or original["content"].strip() != body_content.strip()
    source = "manual" if edited else original["source"]
    meta = {"ar": track["artist"] or "", "ti": track["title"] or "", "al": track["album"] or ""}
    content = lrc.serialize(lrc.normalize_lines(parsed.lines), meta)
    try:
        res = write_lrc(track["path"], content, overwrite=overwrite)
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
             dumps({"approved_by": username, "edited": edited, "from_lyrics_id": lyrics_id,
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
                track_id=track["id"], username=username, details={"lyrics_id": cur.lastrowid})
        queued = lrclib_publish.auto_enqueue(conn, cur.lastrowid, force=publish, username=username)
    return {"ok": True, "lyrics_id": cur.lastrowid, "lrclib_queued": queued, "path": res.rel_path, "overwritten": res.overwritten,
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
    r = conn.execute("SELECT * FROM lyrics WHERE id=?", (lyrics_id,)).fetchone()
    if r is None:
        raise HTTPException(404, "letra no encontrada")
    _discard_track(conn, r["track_id"], user["username"], only_lyrics_id=lyrics_id)
    return {"ok": True}


def _external_lrc_exists(track: sqlite3.Row | dict) -> bool:
    try:
        return lrc_path_for(track["path"]).is_file()
    except (UnsafePathError, OSError):
        return False


def _discard_track(conn: sqlite3.Connection, track_id: int, username: str, *, only_lyrics_id: int | None = None,
                   keep_existing: bool = False) -> int:
    """Rechaza el resultado en revisión (uno o todos). Nunca toca archivos en disco."""
    t = conn.execute("SELECT * FROM tracks WHERE id=?", (track_id,)).fetchone()
    if t is None:
        raise HTTPException(404, "canción no encontrada")
    has_file = _external_lrc_exists(t)
    with transaction(conn):
        ts = now_iso()
        if only_lyrics_id is not None:
            rows = conn.execute("SELECT id, source FROM lyrics WHERE id=?", (only_lyrics_id,)).fetchall()
        else:
            rows = conn.execute("SELECT id, source FROM lyrics WHERE track_id=? AND status IN ('review','conflict')",
                                (track_id,)).fetchall()
        for r in rows:
            conn.execute("UPDATE lyrics SET status='rejected', updated_at=? WHERE id=?", (ts, r["id"]))
        remaining = conn.execute("SELECT 1 FROM lyrics WHERE track_id=? AND status IN ('review','conflict')",
                                 (track_id,)).fetchone()
        if not remaining:
            # No se reprocesa automáticamente para evitar bucles; el usuario puede reprocesar a mano.
            valid_found = conn.execute("SELECT 1 FROM lyrics WHERE track_id=? AND kind='synced' AND status IN"
                                       " ('found','written')", (track_id,)).fetchone()
            if has_file:
                conn.execute("UPDATE tracks SET lyrics_state='synced', has_external_lrc=1, lyrics_source=CASE WHEN"
                             " lyrics_source IS NULL OR lyrics_state IN ('conflict','review') THEN 'external_lrc'"
                             " ELSE lyrics_source END, updated_at=? WHERE id=?", (ts, track_id))
            else:
                conn.execute("UPDATE tracks SET lyrics_state=?, updated_at=? WHERE id=?",
                             ("synced" if valid_found else "none", ts, track_id))
        conn.execute("UPDATE jobs SET status='completed', updated_at=? WHERE track_id=? AND status='review'",
                     (ts, track_id))
        sources = ", ".join(sorted({r["source"] for r in rows})) or "sin resultado"
        history(conn, "manual", "lyrics_discarded",
                ("Se conservó el .lrc existente; se descartó la letra nueva" if keep_existing
                 else "Resultado descartado") + f" ({sources})",
                track_id=track_id, username=username, details={"lyrics_ids": [r["id"] for r in rows]})
    return len(rows)


@router.get("/tracks/{track_id}/lrc-file")
def existing_lrc(track_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    """Contenido del .lrc que ya está junto al audio, para compararlo con la letra nueva."""
    t = conn.execute("SELECT * FROM tracks WHERE id=? AND missing=0", (track_id,)).fetchone()
    if t is None:
        raise HTTPException(404, "canción no encontrada")
    try:
        path = lrc_path_for(t["path"])
        if not path.is_file():
            return {"exists": False}
        st = path.stat()
        text = read_text_file(path, limit=512_000)
    except UnsafePathError:
        raise HTTPException(400, "ruta no válida")
    except OSError as exc:
        raise HTTPException(500, f"no se pudo leer el .lrc: {type(exc).__name__}")
    parsed = lrc.parse(text)
    v = lrc.validate(parsed, t["duration"])
    return {"exists": True, "name": path.name, "content": text, "size": st.st_size,
            "modified_at": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(timespec="seconds"),
            "synced": parsed.synced, "valid": v.valid, "score": v.score, "line_count": len(parsed.text_lines)}


@router.post("/tracks/{track_id}/keep-existing")
def keep_existing(track_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    """Conserva el .lrc que ya existe y descarta la letra nueva en revisión."""
    t = conn.execute("SELECT * FROM tracks WHERE id=? AND missing=0", (track_id,)).fetchone()
    if t is None:
        raise HTTPException(404, "canción no encontrada")
    if not _external_lrc_exists(t):
        raise HTTPException(409, "ya no hay un .lrc junto a la canción")
    _discard_track(conn, track_id, user["username"], keep_existing=True)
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
        if t["skipped"]:
            raise HTTPException(409, "la canción está omitida; quite la omisión desde Biblioteca")
        payload = _reprocess_payload(conn, track_id, body.mode)
        if payload is False:
            raise HTTPException(409, "no hay letra sin sincronizar para alinear")
        jid = queue.enqueue(conn, track_id, body.mode, payload=payload, priority=2, reason="reproceso manual",
                            username=user["username"])
    if jid is None:
        raise HTTPException(409, "la canción ya tiene un trabajo activo")
    return {"job_id": jid}


def _reprocess_payload(conn: sqlite3.Connection, track_id: int, mode: str):
    """Payload del trabajo; False si no se puede (alinear sin letra plana)."""
    if mode == "align":
        lyr = conn.execute("SELECT id FROM lyrics WHERE track_id=? AND kind='plain' AND status<>'rejected'"
                           " ORDER BY id DESC LIMIT 1", (track_id,)).fetchone()
        return {"lyrics_id": lyr["id"]} if lyr else False
    if mode == "transcribe":
        return {}
    return None


class ReviewBulkIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=1000)
    action: Literal["approve", "discard", "lookup", "align", "transcribe", "skip"]


@router.post("/review/actions")
def review_bulk(body: ReviewBulkIn, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    """Aplica una acción a varias canciones de Revisión.

    «approve» nunca reemplaza un .lrc existente: esas canciones se saltan y quedan en
    Revisión para compararlas una por una.
    """
    from .library import skip_track
    done = 0
    skipped: dict[str, int] = {}

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    for tid in dict.fromkeys(body.ids):
        t = conn.execute("SELECT * FROM tracks WHERE id=? AND missing=0", (tid,)).fetchone()
        if t is None:
            skip("no encontrada")
            continue
        t = dict(t)
        if body.action == "approve":
            lyr = conn.execute("SELECT * FROM lyrics WHERE track_id=? AND status IN ('review','conflict')"
                               " ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
            if lyr is None:
                skip("sin letra en revisión")
                continue
            if lyr["status"] == "conflict" or t["lyrics_state"] == "conflict" or _external_lrc_exists(t):
                skip("ya tiene .lrc (compárelas una por una)")
                continue
            try:
                _save(conn, t, lyr["content"], lyr["id"], False, user["username"])
            except HTTPException as exc:
                skip("no válida" if exc.status_code == 422 else
                     "ya tiene .lrc (compárelas una por una)" if exc.status_code == 409 else "error al escribir")
                continue
        elif body.action == "discard":
            if not _discard_track(conn, tid, user["username"]):
                skip("sin letra en revisión")
                continue
        elif body.action == "skip":
            skip_track(conn, tid, user["username"])
        else:
            with transaction(conn):
                if t["skipped"]:
                    skip("omitida")
                    continue
                payload = _reprocess_payload(conn, tid, body.action)
                if payload is False:
                    skip("sin letra para sincronizar")
                    continue
                if queue.enqueue(conn, tid, body.action, payload=payload, priority=queue.MANUAL_SINGLE_PRIORITY,
                                 reason="reproceso desde Revisión", username=user["username"]) is None:
                    skip("ya tiene un trabajo activo")
                    continue
        done += 1
    with transaction(conn):
        history(conn, "manual", "review_bulk", f"Revisión: '{body.action}' sobre {len(body.ids)} canciones "
                f"({done} hechas, {sum(skipped.values())} saltadas)", username=user["username"],
                details={"skipped": skipped})
    return {"ok": True, "done": done, "skipped": skipped}
