"""API de las letras escritas dentro de los archivos de audio (ver app/embed.py)."""
from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import embed
from ..db import history, transaction
from ..i18n import T
from .deps import current_user, get_db

router = APIRouter(prefix="/api", tags=["embedded-lyrics"])


def _require_enabled(conn: sqlite3.Connection) -> None:
    if not embed.enabled(conn):
        raise HTTPException(409, T("embed.disabled"))


@router.get("/embedded-lyrics")
def overview(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    return embed.overview(conn)


@router.post("/embedded-lyrics/queue-existing")
def queue_existing(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    _require_enabled(conn)
    with transaction(conn):
        res = embed.enqueue_existing(conn, user["username"])
        history(conn, "manual", "embed_bulk", T("hist.embed_bulk", n=res["queued"]), username=user["username"])
    return res


@router.post("/embedded-lyrics/confirm-all")
def confirm_all(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    _require_enabled(conn)
    with transaction(conn):
        res = embed.confirm_all(conn, user["username"])
        history(conn, "manual", "embed_confirm_all", T("hist.embed_confirm_all", n=res["queued"]),
                username=user["username"])
    return res


@router.get("/tracks/{track_id}/embedded-lyrics")
def track_status(track_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    if conn.execute("SELECT 1 FROM tracks WHERE id=?", (track_id,)).fetchone() is None:
        raise HTTPException(404, T("track.not_found"))
    return embed.for_track(conn, track_id)


class TrackAction(BaseModel):
    action: Literal["write", "replace", "restore"]


@router.post("/tracks/{track_id}/embedded-lyrics")
def track_action(track_id: int, body: TrackAction, user: dict = Depends(current_user),
                 conn: sqlite3.Connection = Depends(get_db)):
    t = conn.execute("SELECT id, path, missing FROM tracks WHERE id=?", (track_id,)).fetchone()
    if t is None or t["missing"]:
        raise HTTPException(404, T("track.not_found"))
    if embed.kind_for(t["path"]) is None:
        raise HTTPException(409, T("embed.unsupported", ext=t["path"].rsplit(".", 1)[-1].lower()))
    with transaction(conn):
        if body.action == "restore":
            row = conn.execute("SELECT * FROM embedded_lyrics WHERE track_id=?", (track_id,)).fetchone()
            if row is None or row["status"] != "written":
                raise HTTPException(409, T("embed.nothing_to_restore"))
            item = embed.enqueue(conn, track_id, trigger="restore", username=user["username"], restore=True)
        else:
            _require_enabled(conn)
            item = embed.enqueue(conn, track_id, trigger="manual", username=user["username"],
                                 confirm=body.action == "replace")
    return {"ok": True, "item": item}
