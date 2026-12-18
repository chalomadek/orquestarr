"""Cola persistente en SQLite.

- Un único trabajo activo por canción (índice único parcial ux_jobs_active_track).
- Un único trabajo de IA en ejecución a la vez (comprobado al reclamar dentro de
  una transacción IMMEDIATE).
- Recuperación: trabajos en ejecución sin latido reciente vuelven a 'pending'.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Iterable

from . import schedule, settings_store
from .db import dumps, get_conn, history, iso_in, loads, now_iso, parse_iso, transaction, utcnow
from .i18n import T, clip

log = logging.getLogger("orquestarr.queue")

ACTIVE = ("pending", "searching", "separating", "transcribing", "aligning")
RUNNING = ("searching", "separating", "transcribing", "aligning")
AI_RUNNING = ("separating", "transcribing", "aligning")
FINAL = ("completed", "review", "error", "cancelled")
AI_TYPES = ("align", "transcribe")
MANUAL_SINGLE_PRIORITY = 2  # reproceso manual de una canción (detalle o Revisión)
_in = lambda xs: "(" + ",".join(f"'{x}'" for x in xs) + ")"  # noqa: E731 (constantes internas)


def is_skipped(conn: sqlite3.Connection, track_id: int) -> bool:
    row = conn.execute("SELECT skipped FROM tracks WHERE id=?", (track_id,)).fetchone()
    return bool(row and row[0])


def enqueue(conn: sqlite3.Connection, track_id: int, job_type: str, *, payload: Any = None,
            priority: int = 0, reason: str = "", username: str | None = None) -> int | None:
    """Inserta un trabajo; devuelve None si ya existe uno activo para la canción o si está omitida."""
    if is_skipped(conn, track_id):
        return None
    max_attempts = settings_store.get(conn, "job_max_attempts")
    ts = now_iso()
    try:
        cur = conn.execute(
            "INSERT INTO jobs(track_id, type, status, priority, max_attempts, payload, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (track_id, job_type, "pending", priority, max_attempts, dumps(payload) if payload is not None else None,
             ts, ts))
    except sqlite3.IntegrityError:
        return None
    history(conn, "lookup" if job_type == "lookup" else "ai", "job_enqueued",
            T("hist.job_enqueued_reason", type=T("jobtype." + job_type), reason=reason) if reason else T("hist.job_enqueued", type=T("jobtype." + job_type)),
            track_id=track_id, job_id=cur.lastrowid, username=username)
    if job_type in AI_TYPES:
        conn.execute("UPDATE tracks SET lyrics_state='processing', updated_at=? WHERE id=?", (ts, track_id))
    return cur.lastrowid


def enqueue_lookups(track_ids: Iterable[int], reason: str = "", username: str | None = None,
                    priority: int = 0) -> dict:
    created, skipped = 0, 0
    with get_conn() as conn:
        for tid in track_ids:
            with transaction(conn):
                row = conn.execute("SELECT missing FROM tracks WHERE id=?", (tid,)).fetchone()
                if row is None or row["missing"]:
                    skipped += 1
                    continue
                if enqueue(conn, tid, "lookup", reason=reason, username=username, priority=priority):
                    created += 1
                else:
                    skipped += 1
    return {"created": created, "skipped": skipped}


def claim_lookup(conn: sqlite3.Connection) -> dict | None:
    with transaction(conn):
        row = conn.execute(
            "SELECT j.id FROM jobs j JOIN tracks t ON t.id=j.track_id WHERE j.type='lookup' AND j.status='pending'"
            " AND t.missing=0 AND (j.not_before IS NULL OR j.not_before<=?) ORDER BY j.priority DESC, j.id LIMIT 1",
            (now_iso(),)).fetchone()
        if row is None:
            return None
        ts = now_iso()
        conn.execute(
            "UPDATE jobs SET status='searching', stage='lookup', attempts=attempts+1, started_at=?, heartbeat_at=?,"
            " updated_at=?, worker_id='backend', progress=NULL, progress_detail=NULL WHERE id=?",
            (ts, ts, ts, row["id"]))
        return dict(conn.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())


def claim_ai(conn: sqlite3.Connection, worker_id: str) -> dict | None:
    with transaction(conn):
        if settings_store.get(conn, "queue_paused"):
            return None
        busy = conn.execute(f"SELECT 1 FROM jobs WHERE type IN {_in(AI_TYPES)} AND status IN {_in(RUNNING)} LIMIT 1").fetchone()
        if busy:
            return None
        # Fuera del horario de IA solo se admiten reprocesos manuales de una canción (prioridad >= 2).
        min_priority = None
        if not schedule.is_open(settings_store.get(conn, "ai_schedule")):
            if not settings_store.get(conn, "ai_schedule_manual_bypass"):
                return None
            min_priority = MANUAL_SINGLE_PRIORITY
        row = conn.execute(
            f"SELECT j.id FROM jobs j JOIN tracks t ON t.id=j.track_id WHERE j.type IN {_in(AI_TYPES)}"
            " AND j.status='pending' AND t.missing=0 AND (j.not_before IS NULL OR j.not_before<=?)"
            " AND (? IS NULL OR j.priority>=?)"
            " ORDER BY j.priority DESC, j.id LIMIT 1", (now_iso(), min_priority, min_priority)).fetchone()
        if row is None:
            return None
        ts = now_iso()
        conn.execute(
            "UPDATE jobs SET status='separating', stage='starting', attempts=attempts+1, started_at=?, heartbeat_at=?,"
            " updated_at=?, worker_id=?, progress=NULL, progress_detail=?, cancel_requested=0, error=NULL"
            " WHERE id=?", (ts, ts, ts, worker_id, T("progress.starting"), row["id"]))
        job = dict(conn.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())
        history(conn, "ai", "job_started", T("hist.job_started", worker=worker_id, type=T("jobtype." + job["type"])), track_id=job["track_id"],
                job_id=job["id"])
        return job


def heartbeat(conn: sqlite3.Connection, job_id: int, worker_id: str, status: str | None,
              progress: float | None, detail: str | None, stage: str | None = None) -> dict:
    """Actualiza progreso real. Devuelve {'cancel': bool, 'active': bool}."""
    if status is not None and status not in AI_RUNNING:
        raise ValueError(T("job.bad_status"))
    if progress is not None:
        progress = max(0.0, min(1.0, float(progress)))
    with transaction(conn):
        row = conn.execute("SELECT status, cancel_requested, worker_id FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None or row["status"] not in AI_RUNNING or row["worker_id"] != worker_id:
            return {"cancel": True, "active": False}
        conn.execute(
            "UPDATE jobs SET status=COALESCE(?, status), stage=COALESCE(?, stage), progress=?, progress_detail=?,"
            " heartbeat_at=?, updated_at=? WHERE id=?",
            (status, stage, progress, (detail or "")[:300] or None, now_iso(), now_iso(), job_id))
        return {"cancel": bool(row["cancel_requested"]), "active": True}


def finish(conn: sqlite3.Connection, job_id: int, status: str, *, error: str | None = None,
           result: Any = None, metrics: Any = None) -> None:
    assert status in FINAL
    ts = now_iso()
    conn.execute(
        "UPDATE jobs SET status=?, error=?, result=COALESCE(?, result), metrics=COALESCE(?, metrics), finished_at=?,"
        " updated_at=?, heartbeat_at=NULL, progress=CASE WHEN ?='completed' THEN 1.0 ELSE progress END WHERE id=?",
        (status, (error or None) and error[:1000], dumps(result) if result is not None else None,
         dumps(metrics) if metrics is not None else None, ts, ts, status, job_id))


def fail_or_retry(conn: sqlite3.Connection, job: dict, error: str, *, retryable: bool = True,
                  metrics: Any = None, backoff_base: int = 120) -> str:
    """Reintenta con espera exponencial o marca error definitivo."""
    current = conn.execute("SELECT attempts, max_attempts, track_id, type FROM jobs WHERE id=?", (job["id"],)).fetchone()
    if current is None:
        return "error"
    if retryable and current["attempts"] < current["max_attempts"]:
        delay = backoff_base * (2 ** max(0, current["attempts"] - 1))
        conn.execute(
            "UPDATE jobs SET status='pending', error=?, not_before=?, worker_id=NULL, heartbeat_at=NULL, stage=NULL,"
            " progress=NULL, progress_detail=?, metrics=COALESCE(?, metrics), updated_at=? WHERE id=?",
            (clip(error, 1000), iso_in(delay), T("progress.retry_in", minutes=delay // 60), dumps(metrics) if metrics else None,
             now_iso(), job["id"]))
        history(conn, "error", "job_retry", T("hist.job_retry", error=error), track_id=current["track_id"],
                job_id=job["id"])
        return "pending"
    finish(conn, job["id"], "error", error=error, metrics=metrics)
    conn.execute("UPDATE tracks SET lyrics_state='error', updated_at=? WHERE id=? AND skipped=0", (now_iso(), current["track_id"]))
    history(conn, "error", "job_error", T("hist.job_error", type=T("jobtype." + current["type"]), error=error),
            track_id=current["track_id"], job_id=job["id"])
    return "error"


def postpone(conn: sqlite3.Connection, job_id: int, seconds: int, reason: str) -> None:
    conn.execute(
        "UPDATE jobs SET status='pending', not_before=?, worker_id=NULL, heartbeat_at=NULL, stage=NULL,"
        " attempts=MAX(0, attempts-1), progress=NULL, progress_detail=?, updated_at=? WHERE id=?",
        (iso_in(seconds), clip(reason, 300), now_iso(), job_id))


def cancel(conn: sqlite3.Connection, job_id: int, username: str | None = None) -> str:
    with transaction(conn):
        row = conn.execute("SELECT status, track_id, type FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        if row["status"] == "pending":
            finish(conn, job_id, "cancelled", error=T("job.cancelled_by_user"))
            _reset_track_state_after_cancel(conn, row["track_id"])
            history(conn, "manual", "job_cancelled", T("hist.job_cancelled_pending"), track_id=row["track_id"],
                    job_id=job_id, username=username)
            return "cancelled"
        if row["status"] in RUNNING:
            conn.execute("UPDATE jobs SET cancel_requested=1, updated_at=? WHERE id=?", (now_iso(), job_id))
            history(conn, "manual", "job_cancel_requested", T("hist.job_cancel_requested"),
                    track_id=row["track_id"], job_id=job_id, username=username)
            return "cancel_requested"
        return row["status"]


def _reset_track_state_after_cancel(conn: sqlite3.Connection, track_id: int) -> None:
    conn.execute("UPDATE tracks SET lyrics_state=CASE WHEN lyrics_state='processing' THEN 'unchecked'"
                 " ELSE lyrics_state END, updated_at=? WHERE id=?", (now_iso(), track_id))


def confirm_cancelled(conn: sqlite3.Connection, job_id: int, worker_id: str) -> None:
    with transaction(conn):
        row = conn.execute("SELECT track_id, worker_id, status FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None or row["status"] not in RUNNING:
            return
        finish(conn, job_id, "cancelled", error=T("job.cancelled_running"))
        _reset_track_state_after_cancel(conn, row["track_id"])
        history(conn, "ai", "job_cancelled", T("hist.job_stopped"), track_id=row["track_id"],
                job_id=job_id)


def retry(conn: sqlite3.Connection, job_id: int, username: str | None = None) -> int | None:
    with transaction(conn):
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        if row["status"] not in ("error", "cancelled", "review"):
            raise ValueError(T("job.retry_not_allowed"))
        return enqueue(conn, row["track_id"], row["type"], payload=loads(row["payload"]), priority=1,
                       reason=T("reason.manual_retry"), username=username)


def worker_restarted(conn: sqlite3.Connection, worker_id: str) -> int:
    """El worker arrancó: cualquier trabajo de IA en ejecución quedó interrumpido."""
    with transaction(conn):
        rows = conn.execute(f"SELECT * FROM jobs WHERE type IN {_in(AI_TYPES)} AND status IN {_in(RUNNING)}").fetchall()
        for r in rows:
            _requeue_interrupted(conn, dict(r), T("reason.worker_restarted"))
        return len(rows)


def _requeue_interrupted(conn: sqlite3.Connection, job: dict, reason: str) -> None:
    if job["cancel_requested"]:
        finish(conn, job["id"], "cancelled", error=T("job.cancelled_reason", reason=reason))
        _reset_track_state_after_cancel(conn, job["track_id"])
        return
    if job["attempts"] >= job["max_attempts"]:
        finish(conn, job["id"], "error", error=T("job.interrupted_too_often", reason=reason))
        conn.execute("UPDATE tracks SET lyrics_state='error', updated_at=? WHERE id=? AND skipped=0", (now_iso(), job["track_id"]))
        history(conn, "error", "job_error", T("hist.job_interrupted_too_often", reason=reason),
                track_id=job["track_id"], job_id=job["id"])
        return
    conn.execute(
        "UPDATE jobs SET status='pending', worker_id=NULL, heartbeat_at=NULL, stage=NULL, progress=NULL,"
        " progress_detail=?, updated_at=? WHERE id=?", (T("progress.recovered", reason=reason), now_iso(), job["id"]))
    history(conn, "system", "job_recovered", T("hist.job_recovered", reason=reason), track_id=job["track_id"],
            job_id=job["id"])


def recover_on_startup(conn: sqlite3.Connection) -> int:
    """El backend arrancó: los lookups en curso pertenecían a este proceso."""
    with transaction(conn):
        rows = conn.execute("SELECT * FROM jobs WHERE type='lookup' AND status IN ('searching')").fetchall()
        for r in rows:
            _requeue_interrupted(conn, dict(r), T("reason.backend_restarted"))
        conn.execute("UPDATE scan_history SET status='interrupted', finished_at=? WHERE status='running'",
                     (now_iso(),))
        return len(rows)


def recover_stale(conn: sqlite3.Connection) -> int:
    minutes = settings_store.get(conn, "worker_stale_minutes")
    cutoff = utcnow().timestamp() - minutes * 60
    count = 0
    with transaction(conn):
        for r in conn.execute(f"SELECT * FROM jobs WHERE status IN {_in(RUNNING)}").fetchall():
            hb = parse_iso(r["heartbeat_at"])
            if hb is None or hb.timestamp() < cutoff:
                _requeue_interrupted(conn, dict(r), T("reason.no_heartbeat", minutes=minutes))
                count += 1
    return count


def counts(conn: sqlite3.Connection) -> dict:
    out = {s: 0 for s in ACTIVE + FINAL}
    for r in conn.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status"):
        out[r["status"]] = r["c"]
    return out
