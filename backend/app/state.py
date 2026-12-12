"""Estado en memoria del proceso backend (no persistente)."""
from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_worker: dict = {}


def update_worker(info: dict) -> None:
    with _lock:
        _worker.clear()
        _worker.update(info)
        _worker["last_seen_monotonic"] = time.monotonic()
        _worker["last_seen"] = time.time()


def worker_status(offline_after: float = 90.0) -> dict:
    with _lock:
        if not _worker:
            return {"online": False, "seen": False}
        age = time.monotonic() - _worker["last_seen_monotonic"]
        out = {k: v for k, v in _worker.items() if k != "last_seen_monotonic"}
        out["online"] = age < offline_after
        out["seen"] = True
        out["age_seconds"] = round(age, 1)
        return out


def reset() -> None:
    with _lock:
        _worker.clear()
