"""API interna backend<->worker.

Se sirve en un puerto distinto (ORQ_INTERNAL_PORT, 8090) que NO se publica en el
host: solo es alcanzable dentro de la red Docker interna. Además exige un token
Bearer compartido almacenado en /data/config/internal.token.
"""
from __future__ import annotations

import hmac
import sqlite3
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from . import language_rules, pipeline, queue, settings_store, state
from .config import get_config
from .db import history, loads, transaction
from .api.deps import get_db
from .security import ensure_internal_token
from .i18n import T

_token: str | None = None


def _expected_token() -> str:
    global _token
    if _token is None:
        _token = ensure_internal_token()
    return _token


def require_worker(authorization: str = Header(default="")) -> None:
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value or not hmac.compare_digest(value, _expected_token()):
        raise HTTPException(401, T("auth.bad_internal_token"))


class Hello(BaseModel):
    worker_id: str = Field(min_length=1, max_length=64)
    version: str = Field(default="", max_length=40)
    info: dict = Field(default_factory=dict)


class Beat(BaseModel):
    worker_id: str = Field(min_length=1, max_length=64)
    status: str = Field(default="idle", max_length=40)
    info: dict = Field(default_factory=dict)


class Claim(BaseModel):
    worker_id: str = Field(min_length=1, max_length=64)


class Progress(BaseModel):
    worker_id: str = Field(min_length=1, max_length=64)
    status: str | None = None
    stage: str | None = Field(default=None, max_length=40)
    progress: float | None = None
    detail: str | None = Field(default=None, max_length=300)


class Result(BaseModel):
    worker_id: str = Field(min_length=1, max_length=64)
    result: dict


class Fail(BaseModel):
    worker_id: str = Field(min_length=1, max_length=64)
    error: str = Field(max_length=2000)
    retryable: bool = True
    metrics: dict | None = None


class Postpone(BaseModel):
    worker_id: str = Field(min_length=1, max_length=64)
    seconds: int = Field(ge=10, le=86400)
    reason: str = Field(max_length=300)


def create_internal_app() -> FastAPI:
    app = FastAPI(title="Orquestarr internal", docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(require_worker)])

    @app.get("/internal/health")
    def health():
        return {"ok": True}

    @app.post("/internal/worker/hello")
    def hello(body: Hello, conn: sqlite3.Connection = Depends(get_db)):
        recovered = queue.worker_restarted(conn, body.worker_id)
        state.update_worker({"worker_id": body.worker_id, "version": body.version, "status": "starting",
                             **_safe_info(body.info)})
        with transaction(conn):
            history(conn, "system", "worker_started",
                    T("hist.worker_started", worker=body.worker_id, n=recovered))
        return {"recovered": recovered, "settings": _worker_settings(conn)}

    @app.post("/internal/worker/heartbeat")
    def beat(body: Beat, conn: sqlite3.Connection = Depends(get_db)):
        state.update_worker({"worker_id": body.worker_id, "status": body.status, **_safe_info(body.info)})
        return {"settings": _worker_settings(conn), "paused": settings_store.get(conn, "queue_paused")}

    @app.post("/internal/jobs/claim")
    def claim(body: Claim, conn: sqlite3.Connection = Depends(get_db)):
        job = queue.claim_ai(conn, body.worker_id)
        if job is None:
            return {"job": None}
        track = conn.execute("SELECT id, path, artist, album_artist, title, album, duration FROM tracks WHERE id=?",
                             (job["track_id"],)).fetchone()
        payload = loads(job["payload"], {}) or {}
        track_d = dict(track)
        forced = language_rules.language_for(settings_store.get(conn, "language_rules"), track_d)
        track_d.pop("album_artist", None)
        out: dict[str, Any] = {"id": job["id"], "type": job["type"], "attempt": job["attempts"],
                               "track": track_d, "settings": _worker_settings(conn)}
        if forced:
            out["language"] = forced
        if payload.get("force_voice"):
            out["force_voice"] = True
        if job["type"] == "align":
            lyr = conn.execute("SELECT content, language FROM lyrics WHERE id=? AND track_id=?",
                               (payload.get("lyrics_id"), job["track_id"])).fetchone()
            if lyr is None:
                with transaction(conn):
                    queue.finish(conn, job["id"], "error", error=T("ai.lyrics_gone"))
                return {"job": None}
            out["lyrics"] = lyr["content"]
            out["language"] = forced or lyr["language"]
        return {"job": out}

    @app.post("/internal/jobs/{job_id}/progress")
    def progress(job_id: int, body: Progress, conn: sqlite3.Connection = Depends(get_db)):
        try:
            return queue.heartbeat(conn, job_id, body.worker_id, body.status, body.progress, body.detail, body.stage)
        except ValueError as exc:
            raise HTTPException(422, str(exc))

    @app.post("/internal/jobs/{job_id}/result")
    def result(job_id: int, body: Result):
        try:
            status = pipeline.handle_ai_result(job_id, body.worker_id, body.result)
        except PermissionError as exc:
            raise HTTPException(409, str(exc))
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        return {"status": status}

    @app.post("/internal/jobs/{job_id}/fail")
    def fail(job_id: int, body: Fail, conn: sqlite3.Connection = Depends(get_db)):
        with transaction(conn):
            job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None or job["worker_id"] != body.worker_id or job["status"] not in queue.RUNNING:
                raise HTTPException(409, T("ai.not_owner"))
            st = queue.fail_or_retry(conn, dict(job), body.error, retryable=body.retryable, metrics=body.metrics)
        return {"status": st}

    @app.post("/internal/jobs/{job_id}/cancelled")
    def cancelled(job_id: int, body: Claim, conn: sqlite3.Connection = Depends(get_db)):
        queue.confirm_cancelled(conn, job_id, body.worker_id)
        return {"ok": True}

    @app.post("/internal/jobs/{job_id}/postpone")
    def postpone(job_id: int, body: Postpone, conn: sqlite3.Connection = Depends(get_db)):
        with transaction(conn):
            job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None or job["worker_id"] != body.worker_id:
                raise HTTPException(409, T("ai.not_owner"))
            queue.postpone(conn, job_id, body.seconds, body.reason)
            history(conn, "system", "job_postponed", T("hist.job_postponed", reason=body.reason), track_id=job["track_id"],
                    job_id=job_id)
        return {"ok": True}

    return app


def _safe_info(info: dict) -> dict:
    allowed = {"memory_available", "memory_limit", "memory_used", "cpu_limit", "cpu_threads", "rss",
               "current_job", "last_error", "models", "torch", "faster_whisper", "demucs", "whisperx",
               "ctranslate2", "postponed_reason", "uptime"}
    return {k: v for k, v in info.items() if k in allowed and isinstance(v, (str, int, float, bool, dict, list, type(None)))}


def _worker_settings(conn: sqlite3.Connection) -> dict:
    s = settings_store.get_all(conn)
    keys = ("preferred_language", "whisper_model", "whisper_compute_type", "whisper_beam_size", "demucs_model",
            "demucs_for_align", "cpu_threads", "min_free_memory_mb", "max_track_minutes", "queue_paused",
            "instrumental_detection")
    return {k: s[k] for k in keys}


__all__ = ["create_internal_app", "get_config"]
