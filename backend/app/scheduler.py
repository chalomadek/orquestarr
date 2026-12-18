"""Tareas en segundo plano del backend: búsquedas, escaneo periódico, vigilancia y respaldos."""
from __future__ import annotations

import asyncio
import logging
import time

from . import embed, lrclib_publish, media_server, pipeline, queue, scanner, schedule, settings_store
from .db import backup_database, get_conn, parse_iso, transaction, utcnow
from .lyrics.lrclib import LrclibClient
from .security import cleanup_sessions
from .i18n import T

log = logging.getLogger("orquestarr.scheduler")


class Scheduler:
    def __init__(self) -> None:
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()

    async def start(self, scan_on_start: bool | None = None) -> None:
        with get_conn() as conn:
            n = queue.recover_on_startup(conn)
            lrclib_publish.recover(conn)
            if n:
                log.info("Recuperados %d trabajos de búsqueda interrumpidos", n)
            startup_scan = settings_store.get(conn, "scan_on_startup") if scan_on_start is None else scan_on_start
            never_scanned = conn.execute("SELECT 1 FROM scan_history LIMIT 1").fetchone() is None
        self._tasks = [
            asyncio.create_task(self._lookup_loop(), name="lookup-loop"),
            asyncio.create_task(self._periodic(60, self._maintenance), name="maintenance"),
            asyncio.create_task(self._periodic(300, self._scan_if_due), name="scan-scheduler"),
            asyncio.create_task(self._periodic(1800, self._backup_if_due), name="backup-scheduler"),
            asyncio.create_task(self._periodic(60, self._notify_media_server), name="media-server-notify"),
            asyncio.create_task(self._periodic(30, self._publish_lrclib), name="lrclib-publish"),
            asyncio.create_task(self._periodic(15, self._embed_lyrics), name="embed-lyrics"),
        ]
        if startup_scan or never_scanned:
            self._tasks.append(asyncio.create_task(self._run_scan("startup"), name="startup-scan"))

    async def stop(self) -> None:
        self._stop.set()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _periodic(self, interval: float, fn) -> None:
        await asyncio.sleep(5)
        while not self._stop.is_set():
            try:
                await fn()
            except Exception:
                log.exception("Error en tarea periódica %s", getattr(fn, "__name__", fn))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def _lookup_loop(self) -> None:
        client: LrclibClient | None = None
        client_rpm = None
        while not self._stop.is_set():
            try:
                with get_conn() as conn:
                    rpm = settings_store.get(conn, "lrclib_requests_per_minute")
                    job = queue.claim_lookup(conn)
                if job is None:
                    await asyncio.sleep(3)
                    continue
                if client is None or client_rpm != rpm:
                    if client:
                        client.close()
                    client, client_rpm = LrclibClient(per_minute=rpm), rpm
                await asyncio.to_thread(self._run_lookup_safe, job, client)
            except asyncio.CancelledError:
                break
            except Exception:
                log.exception("Error en bucle de búsquedas")
                await asyncio.sleep(10)
        if client:
            client.close()

    @staticmethod
    def _run_lookup_safe(job: dict, client: LrclibClient) -> None:
        try:
            pipeline.run_lookup(job, client)
        except Exception as exc:
            log.exception("Error en búsqueda del trabajo %s", job["id"])
            with get_conn() as conn, transaction(conn):
                queue.fail_or_retry(conn, job, T("error.internal_detail", error=type(exc).__name__, detail=str(exc)[:400]))

    async def _maintenance(self) -> None:
        def work():
            with get_conn() as conn:
                n = queue.recover_stale(conn)
                if n:
                    log.warning("Recuperados %d trabajos sin latido", n)
                with transaction(conn):
                    cleanup_sessions(conn)
                    conn.execute("DELETE FROM auth_failures WHERE (locked_until IS NULL OR locked_until < ?)"
                                 " AND window_start < ?", (utcnow().isoformat(), _hours_ago(24)))
        await asyncio.to_thread(work)

    async def _scan_if_due(self) -> None:
        if scanner.is_scanning():
            return
        with get_conn() as conn:
            hours = settings_store.get(conn, "scan_interval_hours")
            if not schedule.is_open(settings_store.get(conn, "scan_schedule")):
                return  # fuera de horario: el escaneo vencido se hará al abrirse la franja
            last = conn.execute("SELECT started_at FROM scan_history WHERE status IN ('completed','error')"
                                " ORDER BY id DESC LIMIT 1").fetchone()
        last_dt = parse_iso(last["started_at"]) if last else None
        if last_dt is None or (utcnow() - last_dt).total_seconds() >= hours * 3600:
            await self._run_scan("scheduled")

    async def _run_scan(self, trigger: str) -> None:
        try:
            await asyncio.to_thread(scanner.run_scan, trigger)
        except RuntimeError as exc:
            log.info("Escaneo omitido: %s", exc)

    async def _notify_media_server(self) -> None:
        await asyncio.to_thread(media_server.notify_if_queue_drained)

    async def _publish_lrclib(self) -> None:
        def work():
            with get_conn() as conn:
                if not settings_store.get(conn, "lrclib_publish_enabled"):
                    return
                client = LrclibClient(per_minute=settings_store.get(conn, "lrclib_requests_per_minute"))
                try:
                    lrclib_publish.run_pending(conn, client)
                finally:
                    client.close()
        await asyncio.to_thread(work)

    async def _embed_lyrics(self) -> None:
        def work():
            with get_conn() as conn:
                embed.run_pending(conn)
        await asyncio.to_thread(work)

    async def _backup_if_due(self) -> None:
        from .config import get_config
        with get_conn() as conn:
            hours = settings_store.get(conn, "backup_interval_hours")
            keep = settings_store.get(conn, "backup_keep")
        backups = sorted(get_config().backups_dir.glob("orquestarr-*.db"))
        if backups and time.time() - backups[-1].stat().st_mtime < hours * 3600:
            return
        path = await asyncio.to_thread(backup_database, keep)
        log.info("Respaldo de SQLite creado: %s", path.name)


def _hours_ago(h: int) -> str:
    from datetime import timedelta
    return (utcnow() - timedelta(hours=h)).isoformat(timespec="seconds")
