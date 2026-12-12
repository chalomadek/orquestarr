"""Cola de procesamiento."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query

from .. import estimates, queue, schedule, settings_store, state
from ..db import history, loads, transaction
from .deps import current_user, get_db

router = APIRouter(prefix="/api", tags=["jobs"])

JOB_SELECT = ("SELECT j.*, t.artist, t.title, t.album, t.path, t.duration FROM jobs j"
              " JOIN tracks t ON t.id=j.track_id")


def _job(r: sqlite3.Row) -> dict:
    d = dict(r)
    for k in ("payload", "result", "metrics"):
        d[k] = loads(d.get(k))
    return d


@router.get("/jobs")
def list_jobs(status: str = Query("", max_length=60), type: str = Query("", max_length=20),
              page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=200),
              user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    where, params = [], []
    if status:
        sts = [s for s in status.split(",") if s in queue.ACTIVE + queue.FINAL]
        if sts:
            where.append(f"j.status IN ({','.join('?' * len(sts))})")
            params += sts
    if type in ("lookup", "align", "transcribe"):
        where.append("j.type=?")
        params.append(type)
    w = ("WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(*) FROM jobs j {w}", params).fetchone()[0]
    rows = conn.execute(
        f"{JOB_SELECT} {w} ORDER BY CASE WHEN j.status IN {queue._in(queue.RUNNING)} THEN 0"
        f" WHEN j.status='pending' THEN 1 ELSE 2 END, CASE WHEN j.status='pending' THEN -j.priority ELSE 0 END,"
        f" CASE WHEN j.status='pending' THEN j.id ELSE -j.id END LIMIT ? OFFSET ?",
        params + [size, (page - 1) * size]).fetchall()
    return {"total": total, "items": [_job(r) for r in rows]}


@router.get("/queue")
def queue_status(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    running = [_job(r) for r in conn.execute(
        f"{JOB_SELECT} WHERE j.status IN {queue._in(queue.RUNNING)} ORDER BY j.id")]
    return {"paused": settings_store.get(conn, "queue_paused"), "counts": queue.counts(conn),
            "running": running, "worker": state.worker_status(),
            "schedule": schedule.status(settings_store.get(conn, "ai_schedule")),
            "manual_bypass": settings_store.get(conn, "ai_schedule_manual_bypass"),
            "estimate": estimates.queue_estimate(conn)}


@router.post("/queue/pause")
def pause(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    with transaction(conn):
        settings_store.set_many(conn, {"queue_paused": True})
        history(conn, "manual", "queue_paused", "Cola de IA en pausa (el trabajo en curso termina)",
                username=user["username"])
    return {"paused": True}


@router.post("/queue/resume")
def resume(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    with transaction(conn):
        settings_store.set_many(conn, {"queue_paused": False})
        history(conn, "manual", "queue_resumed", "Cola de IA reanudada", username=user["username"])
    return {"paused": False}


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    try:
        return {"result": queue.cancel(conn, job_id, user["username"])}
    except KeyError:
        raise HTTPException(404, "trabajo no encontrado")


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: int, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    try:
        new_id = queue.retry(conn, job_id, user["username"])
    except KeyError:
        raise HTTPException(404, "trabajo no encontrado")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    if new_id is None:
        raise HTTPException(409, "la canción ya tiene un trabajo activo")
    return {"job_id": new_id}


@router.post("/jobs/retry-failed")
def retry_failed(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    ids = [r[0] for r in conn.execute(
        "SELECT MAX(id) FROM jobs WHERE status='error' GROUP BY track_id")]
    created = 0
    for jid in ids:
        try:
            if queue.retry(conn, jid, user["username"]):
                created += 1
        except (KeyError, ValueError):
            pass
    return {"created": created}


@router.post("/jobs/cancel-pending")
def cancel_pending(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    ids = [r[0] for r in conn.execute("SELECT id FROM jobs WHERE status='pending'")]
    for jid in ids:
        queue.cancel(conn, jid, user["username"])
    return {"cancelled": len(ids)}
