"""Dashboard, configuración, historial, escaneos y respaldos."""
from __future__ import annotations

import sqlite3
import threading

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from .. import queue, resources, scanner, settings_store, state
from ..config import APP_VERSION, get_config
from ..db import backup_database, history, loads, transaction
from .deps import current_user, get_db

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/dashboard")
def dashboard(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    st = {r[0]: r[1] for r in conn.execute(
        "SELECT lyrics_state, COUNT(*) FROM tracks WHERE missing=0 GROUP BY lyrics_state")}
    total = sum(st.values())
    with_lyrics = st.get("synced", 0)
    processed = conn.execute(
        "SELECT COUNT(DISTINCT track_id) FROM lyrics WHERE status='written' AND source IN"
        " ('lrclib_synced','aligned','transcribed','manual','embedded_synced')").fetchone()[0]
    pending = conn.execute(f"SELECT COUNT(DISTINCT track_id) FROM jobs WHERE status IN {queue._in(queue.ACTIVE)}"
                           ).fetchone()[0]
    last_scan = conn.execute("SELECT * FROM scan_history ORDER BY id DESC LIMIT 1").fetchone()
    by_source = {r[0]: r[1] for r in conn.execute(
        "SELECT lyrics_source, COUNT(*) FROM tracks WHERE missing=0 AND lyrics_state='synced' GROUP BY lyrics_source")}
    cfg = get_config()
    return {
        "version": APP_VERSION,
        "tracks_total": total,
        "with_synced_lyrics": with_lyrics,
        "plain_only": st.get("plain", 0),
        "without_lyrics": st.get("none", 0),
        "instrumental": st.get("instrumental", 0),
        "review": st.get("review", 0) + st.get("conflict", 0),
        "conflicts": st.get("conflict", 0),
        "errors": st.get("error", 0),
        "unchecked": st.get("unchecked", 0),
        "processing": st.get("processing", 0),
        "pending_tracks": pending,
        "processed_by_orquestarr": processed,
        "missing": conn.execute("SELECT COUNT(*) FROM tracks WHERE missing=1").fetchone()[0],
        "states": st,
        "synced_by_source": by_source,
        "queue": {"paused": settings_store.get(conn, "queue_paused"), "counts": queue.counts(conn)},
        "last_scan": dict(last_scan) if last_scan else None,
        "scan_running": scanner.is_scanning(),
        "scan_progress": scanner.scan_progress(),
        "worker": state.worker_status(),
        "resources": resources.snapshot({"data": cfg.data_root, "music": cfg.music_root}),
    }


@router.get("/settings")
def get_settings(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    values = settings_store.get_all(conn)
    specs = {k: {"default": s.default, "description": s.description} for k, s in settings_store.SPECS.items()}
    return {"values": values, "specs": specs}


class SettingsIn(BaseModel):
    values: dict


@router.put("/settings")
def put_settings(body: SettingsIn, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    updates = {k: v for k, v in body.values.items() if k not in settings_store.READ_ONLY_IN_FORM}
    try:
        with transaction(conn):
            clean = settings_store.set_many(conn, updates)
            history(conn, "manual", "settings_changed", "Configuración modificada: " + ", ".join(sorted(clean)),
                    username=user["username"], details=clean)
    except settings_store.SettingsError as exc:
        raise HTTPException(422, {"message": "valores inválidos", "errors": exc.errors})
    return {"ok": True, "values": settings_store.get_all(conn)}


@router.get("/system")
def system_info(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    cfg = get_config()
    models = []
    if cfg.models_dir.is_dir():
        for d in sorted(cfg.models_dir.iterdir()):
            if d.is_dir():
                models.append({"name": d.name, "size": resources.dir_size(d)})
    return {
        "version": APP_VERSION,
        "paths": {"music": str(cfg.music_root), "data": str(cfg.data_root), "database": str(cfg.database_path),
                  "models": str(cfg.models_dir), "temp": str(cfg.temp_dir), "logs": str(cfg.logs_dir),
                  "backups": str(cfg.backups_dir)},
        "models": models,
        "worker": state.worker_status(),
        "resources": resources.snapshot({"data": cfg.data_root, "music": cfg.music_root}),
        "backups": sorted((p.name for p in cfg.backups_dir.glob("orquestarr-*.db")), reverse=True)[:30],
        "cookie_secure_mode": cfg.cookie_secure,
    }


@router.get("/history")
def get_history(category: str = Query("", max_length=20), track_id: int | None = None,
                page: int = Query(1, ge=1), size: int = Query(100, ge=1, le=500),
                user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    where, params = [], []
    if category:
        cats = category.split(",")
        where.append(f"h.category IN ({','.join('?' * len(cats))})")
        params += cats
    if track_id:
        where.append("h.track_id=?")
        params.append(track_id)
    w = ("WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(*) FROM processing_history h {w}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT h.*, t.artist, t.title, t.path FROM processing_history h LEFT JOIN tracks t ON t.id=h.track_id {w}"
        " ORDER BY h.id DESC LIMIT ? OFFSET ?", params + [size, (page - 1) * size]).fetchall()
    return {"total": total, "items": [dict(r) | {"details": loads(r["details"])} for r in rows]}


@router.get("/scans")
def list_scans(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    return {"items": [dict(r) for r in conn.execute("SELECT * FROM scan_history ORDER BY id DESC LIMIT 100")],
            "running": scanner.is_scanning(), "progress": scanner.scan_progress()}


@router.post("/scans")
def start_scan(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    if scanner.is_scanning():
        raise HTTPException(409, "ya hay un escaneo en curso")
    with transaction(conn):
        history(conn, "manual", "scan_requested", "Escaneo manual solicitado", username=user["username"])
    threading.Thread(target=_scan_safe, args=("manual",), daemon=True, name="scan-manual").start()
    return {"started": True}


def _scan_safe(trigger: str) -> None:
    try:
        scanner.run_scan(trigger)
    except RuntimeError:
        pass


@router.post("/backup")
def make_backup(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    keep = settings_store.get(conn, "backup_keep")
    path = backup_database(keep)
    with transaction(conn):
        history(conn, "manual", "backup_created", f"Respaldo creado: {path.name}", username=user["username"])
    return {"ok": True, "file": path.name}
