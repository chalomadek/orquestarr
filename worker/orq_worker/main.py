"""Bucle principal del worker: reclama trabajos, vigila recursos y comunica resultados.

No expone puertos. Solo habla con la API interna del backend (red Docker interna)
usando el token de /data/config/internal.token.
"""
from __future__ import annotations

import logging
import logging.handlers
import multiprocessing as mp
import os
import queue as queue_mod
import shutil
import signal
import socket
import time
from pathlib import Path

import httpx

from . import __version__, resources
from .processor import child_main
from .msg import T

log = logging.getLogger("orq_worker")

BACKEND = os.environ.get("ORQ_BACKEND_URL", "http://orquestarr:8090").rstrip("/")
DATA = Path(os.environ.get("ORQ_DATA_ROOT", "/data"))
WORKER_ID = os.environ.get("ORQ_WORKER_ID") or f"{socket.gethostname()}-{os.getpid()}"
IDLE_POLL = float(os.environ.get("ORQ_POLL_SECONDS", "10"))
CANCEL_GRACE = 30.0
EMERGENCY_FREE_MB = int(os.environ.get("ORQ_EMERGENCY_FREE_MB", "300"))

_stop = False
ALIVE_FILE = Path(os.environ.get("ORQ_ALIVE_FILE", "/tmp/orq-worker.alive"))


def touch_alive() -> None:
    try:
        ALIVE_FILE.touch()
    except OSError:
        pass


def _handle_stop(signum, frame):  # noqa: ARG001
    global _stop
    _stop = True


class Backend:
    def __init__(self) -> None:
        self.client = httpx.Client(base_url=BACKEND, timeout=30)
        self.token: str | None = None

    def _auth(self) -> dict:
        if self.token is None:
            env = os.environ.get("ORQ_INTERNAL_TOKEN")
            if env:
                self.token = env
            else:
                p = DATA / "config" / "internal.token"
                self.token = p.read_text().strip()
        return {"authorization": f"Bearer {self.token}"}

    def post(self, path: str, body: dict, *, retry_for: float = 0) -> dict | None:
        deadline = time.monotonic() + retry_for
        delay = 2.0
        while True:
            try:
                r = self.client.post(path, json=body, headers=self._auth())
                if r.status_code == 401:
                    self.token = None
                if r.status_code < 500:
                    if r.status_code >= 400:
                        log.warning("Backend %s -> %s: %s", path, r.status_code, r.text[:300])
                        return None
                    return r.json()
            except (httpx.HTTPError, OSError) as exc:
                log.debug("Backend no disponible (%s): %s", path, exc)
            if time.monotonic() >= deadline or _stop:
                return None
            time.sleep(delay)
            delay = min(30.0, delay * 1.5)


class _LogFormatter(logging.Formatter):
    """Los mensajes traducibles (clave + datos) se escriben legibles en los logs."""

    def format(self, record: logging.LogRecord) -> str:
        return super().format(record).replace("\x1e", " ")


def setup_logging() -> None:
    level = os.environ.get("ORQ_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for h in logging.getLogger().handlers:
        h.setFormatter(_LogFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    try:
        (DATA / "logs").mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(DATA / "logs" / "worker.log", maxBytes=5_000_000, backupCount=5,
                                                  encoding="utf-8")
        fh.setFormatter(_LogFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger().addHandler(fh)
    except OSError:
        pass
    logging.getLogger("httpx").setLevel(logging.WARNING)


def model_env() -> dict:
    models = DATA / "models"
    return {
        "HF_HOME": str(models / "hf"),
        "TORCH_HOME": str(models / "torch"),
        # Datos de NLTK incluidos en la imagen (solo lectura); ver docker/worker.Dockerfile.
        "NLTK_DATA": os.environ.get("NLTK_DATA", "/usr/local/share/nltk_data"),
        "XDG_CACHE_HOME": str(models / "cache"),
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "TOKENIZERS_PARALLELISM": "false",
        "ORQ_DATA_ROOT": str(DATA),
        "ORQ_MUSIC_ROOT": os.environ.get("ORQ_MUSIC_ROOT", "/music"),
    }


def info(status: str, extra: dict | None = None) -> dict:
    d = {
        "memory_available": resources.available_memory(),
        "memory_limit": resources.cgroup_limit(),
        "memory_used": resources.cgroup_current(),
        "cpu_limit": resources.cpu_limit(),
        "rss": resources.process_rss(),
        "uptime": round(time.monotonic() - START, 0),
    }
    if extra:
        d.update(extra)
    return d


START = time.monotonic()


def versions() -> dict:
    out = {}
    try:
        from importlib.metadata import version
        for pkg, key in (("torch", "torch"), ("faster-whisper", "faster_whisper"), ("demucs", "demucs"),
                         ("whisperx", "whisperx"), ("ctranslate2", "ctranslate2")):
            try:
                out[key] = version(pkg)
            except Exception:  # noqa: BLE001
                out[key] = None
    except ImportError:
        pass
    return out


def run_one(backend: Backend, job: dict) -> None:
    job_id = job["id"]
    tmp = DATA / "temp" / f"job-{job_id}"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    env = model_env() | {"TMPDIR": str(tmp)}
    for d in ("hf", "torch", "whisper", "align", "cache"):
        (DATA / "models" / d).mkdir(parents=True, exist_ok=True)
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    cancel = ctx.Event()
    proc = ctx.Process(target=child_main, args=(job, env, q, cancel), name=f"job-{job_id}", daemon=True)
    log.info("Iniciando trabajo %s (%s): %s", job_id, job["type"], job["track"]["path"])
    t0 = time.monotonic()
    proc.start()
    last_sent = 0.0
    latest: dict | None = None
    outcome: tuple[str, object] | None = None
    cancel_at: float | None = None
    peak_rss = 0
    min_avail = None
    killed_reason = None
    try:
        while True:
            try:
                kind, payload = q.get(timeout=1.0)
                if kind == "progress":
                    latest = payload
                else:
                    outcome = (kind, payload)
                    break
            except queue_mod.Empty:
                pass
            touch_alive()
            peak_rss = max(peak_rss, resources.peak_rss_of(proc.pid) if proc.pid else 0)
            avail = resources.available_memory()
            min_avail = avail if min_avail is None else min(min_avail, avail)
            if avail < EMERGENCY_FREE_MB * 2**20 and killed_reason is None:
                killed_reason = T("ai.critical_memory", mb=avail // 2**20)
                log.error("Memoria crítica (%s MB libres): trabajo detenido para proteger el sistema", avail // 2**20)
                proc.kill()
            now = time.monotonic()
            if now - last_sent >= 2.0:
                body = {"worker_id": WORKER_ID, **(latest or {"status": None, "progress": None,
                                                              "detail": "iniciando"})}
                resp = backend.post(f"/internal/jobs/{job_id}/progress", body, retry_for=5)
                last_sent = now
                if resp and resp.get("cancel") and not cancel.is_set():
                    log.info("Cancelación solicitada para el trabajo %s", job_id)
                    cancel.set()
                    cancel_at = now
            if cancel_at and now - cancel_at > CANCEL_GRACE and proc.is_alive():
                log.warning("El trabajo %s no se detuvo a tiempo; terminando proceso", job_id)
                proc.kill()
                outcome = ("cancelled", None)
                break
            if not proc.is_alive():
                # Vaciar mensajes pendientes
                try:
                    while True:
                        kind, payload = q.get_nowait()
                        if kind != "progress":
                            outcome = (kind, payload)
                except queue_mod.Empty:
                    pass
                if outcome is None:
                    if killed_reason:
                        outcome = ("postpone", killed_reason)
                    elif cancel.is_set():
                        outcome = ("cancelled", None)
                    else:
                        code = proc.exitcode
                        key = "ai.exit_code_oom" if code in (-9, 137) else "ai.exit_code"
                        outcome = ("error", {"message": T(key, code=code),
                                             "retryable": True})
                break
            if _stop:
                cancel.set()
                proc.join(10)
                if proc.is_alive():
                    proc.kill()
                outcome = ("shutdown", None)
                break
    finally:
        if proc.is_alive():
            proc.join(5)
            if proc.is_alive():
                proc.kill()
        proc.join(5)
        q.close()
        shutil.rmtree(tmp, ignore_errors=True)  # limpiar temporales siempre

    elapsed = round(time.monotonic() - t0, 1)
    metrics = {"elapsed_seconds": elapsed, "peak_rss_mb": round(peak_rss / 2**20),
               "min_available_mb": None if min_avail is None else round(min_avail / 2**20)}
    kind, payload = outcome
    log.info("Trabajo %s terminado: %s en %.1fs (pico RSS %s MB)", job_id, kind, elapsed, metrics["peak_rss_mb"])
    if kind == "result":
        result = dict(payload)
        result["metrics"] = {**(result.get("metrics") or {}), **metrics}
        backend.post(f"/internal/jobs/{job_id}/result", {"worker_id": WORKER_ID, "result": result}, retry_for=600)
    elif kind == "cancelled":
        backend.post(f"/internal/jobs/{job_id}/cancelled", {"worker_id": WORKER_ID}, retry_for=120)
    elif kind == "postpone":
        backend.post(f"/internal/jobs/{job_id}/postpone", {"worker_id": WORKER_ID, "seconds": 900,
                                                            "reason": str(payload)}, retry_for=120)
    elif kind == "error":
        p = payload or {}
        if p.get("traceback"):
            log.error("Traza del error:\n%s", p["traceback"])
        backend.post(f"/internal/jobs/{job_id}/fail", {"worker_id": WORKER_ID, "error": p.get("message", "error"),
                                                        "retryable": bool(p.get("retryable", True)),
                                                        "metrics": metrics}, retry_for=120)
    # 'shutdown': el backend recuperará el trabajo cuando el worker vuelva a arrancar.


def main() -> None:
    setup_logging()
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    (DATA / "temp").mkdir(parents=True, exist_ok=True)
    # Limpiar temporales de ejecuciones anteriores interrumpidas
    for d in (DATA / "temp").glob("job-*"):
        shutil.rmtree(d, ignore_errors=True)
    backend = Backend()
    vers = versions()
    log.info("Worker %s (%s) conectando a %s", WORKER_ID, __version__, BACKEND)
    hello = None
    while hello is None and not _stop:
        try:
            hello = backend.post("/internal/worker/hello", {"worker_id": WORKER_ID, "version": __version__,
                                                            "info": info("starting", vers)}, retry_for=60)
        except FileNotFoundError:
            log.warning("Esperando el token interno en %s", DATA / "config" / "internal.token")
            time.sleep(5)
        if hello is None:
            time.sleep(5)
    if hello:
        log.info("Conectado. Trabajos interrumpidos recuperados: %s", hello.get("recovered"))
    last_beat = 0.0
    status = "idle"
    reason = None
    while not _stop:
        touch_alive()
        now = time.monotonic()
        beat = None
        if now - last_beat > 15:
            beat = backend.post("/internal/worker/heartbeat", {"worker_id": WORKER_ID, "status": status,
                                                                "info": info(status, {**vers,
                                                                                      "postponed_reason": reason})})
            last_beat = now
        settings = (beat or {}).get("settings") or (hello or {}).get("settings") or {}
        if (beat or {}).get("paused") or settings.get("queue_paused"):
            status = "paused"
            time.sleep(IDLE_POLL)
            continue
        ok, why = resources.check_memory(int(settings.get("min_free_memory_mb", 2500)))
        if not ok:
            if status != "waiting_memory":
                log.warning("Trabajos de IA pospuestos: %s", why)
            status, reason = "waiting_memory", why
            time.sleep(max(IDLE_POLL, 30))
            continue
        reason = None
        resp = backend.post("/internal/jobs/claim", {"worker_id": WORKER_ID})
        job = (resp or {}).get("job")
        if not job:
            status = "idle"
            time.sleep(IDLE_POLL)
            continue
        status = "busy"
        backend.post("/internal/worker/heartbeat", {"worker_id": WORKER_ID, "status": "busy",
                                                    "info": info("busy", {**vers, "current_job": job["id"]})})
        try:
            run_one(backend, job)
        except Exception:  # noqa: BLE001
            log.exception("Error inesperado gestionando el trabajo %s", job.get("id"))
            backend.post(f"/internal/jobs/{job['id']}/fail", {"worker_id": WORKER_ID,
                                                               "error": T("ai.worker_internal"),
                                                               "retryable": True}, retry_for=60)
        status = "idle"
        last_beat = 0.0
    log.info("Worker detenido")


if __name__ == "__main__":
    main()
