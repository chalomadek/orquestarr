"""API de la publicación opcional en LRCLIB (ver app/lrclib_publish.py)."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException

from .. import lrclib_publish
from ..db import transaction
from .deps import current_user, get_db

router = APIRouter(prefix="/api", tags=["lrclib-publish"])


@router.get("/lrclib-publish")
def overview(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    return lrclib_publish.overview(conn)


@router.post("/lrclib-publish/queue-existing")
def queue_existing(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    try:
        with transaction(conn):
            return lrclib_publish.enqueue_existing(conn, user["username"])
    except lrclib_publish.NotEligible as exc:
        raise HTTPException(409, str(exc))


@router.delete("/lrclib-publish/{pub_id}")
def cancel(pub_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    with transaction(conn):
        if not lrclib_publish.cancel(conn, pub_id):
            raise HTTPException(409, "solo se pueden quitar las publicaciones en cola")
    return {"ok": True}


@router.get("/tracks/{track_id}/lrclib-publish")
def track_status(track_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    if conn.execute("SELECT 1 FROM tracks WHERE id=?", (track_id,)).fetchone() is None:
        raise HTTPException(404, "canción no encontrada")
    return lrclib_publish.for_track(conn, track_id)


@router.post("/tracks/{track_id}/lrclib-publish")
def publish_track(track_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    lid = lrclib_publish.current_lyrics_id(conn, track_id)
    if lid is None:
        raise HTTPException(409, "la canción no tiene una letra sincronizada guardada")
    try:
        with transaction(conn):
            pub = lrclib_publish.enqueue(conn, lid, trigger="manual", username=user["username"])
    except lrclib_publish.NotEligible as exc:
        raise HTTPException(409, str(exc))
    return {"ok": True, "publication": pub}
