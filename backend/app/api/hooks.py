"""Avisos de importación desde Lidarr u otras herramientas (ver app/import_hook.py).

`POST /api/hooks/import` no usa la sesión: se autentica con la clave de Configuración →
Integraciones, enviada como contraseña de autenticación básica (campo «Password» del
webhook de Lidarr), en la cabecera `X-Api-Key` o en el parámetro `apikey`.
"""
from __future__ import annotations

import base64
import binascii
import sqlite3
import threading
import time
from collections import deque

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import import_hook, settings_store
from ..db import history, transaction
from ..i18n import T
from .deps import client_ip, current_user, get_db

router = APIRouter(prefix="/api/hooks", tags=["hooks"])

FAIL_WINDOW = 600.0
FAIL_LIMIT = 10
_fails: dict[str, deque] = {}
_fails_lock = threading.Lock()


def _blocked(ip: str) -> bool:
    now = time.monotonic()
    with _fails_lock:
        q = _fails.get(ip)
        while q and now - q[0] > FAIL_WINDOW:
            q.popleft()
        return bool(q) and len(q) >= FAIL_LIMIT


def _record_fail(ip: str) -> None:
    with _fails_lock:
        _fails.setdefault(ip, deque(maxlen=FAIL_LIMIT * 2)).append(time.monotonic())


def reset_limits() -> None:
    with _fails_lock:
        _fails.clear()


def _sent_key(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(auth[6:].strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None
        return decoded.split(":", 1)[1] if ":" in decoded else decoded
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-api-key") or request.query_params.get("apikey")


@router.post("/import", status_code=202)
async def import_notice(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    ip = client_ip(request)
    if _blocked(ip):
        raise HTTPException(429, T("hook.too_many"))
    if not import_hook.key_matches(conn, _sent_key(request)):
        _record_fail(ip)
        raise HTTPException(401, T("hook.bad_key"))
    if not settings_store.get(conn, "import_hook_enabled"):
        raise HTTPException(403, T("hook.disabled"))
    body = await request.body()
    if len(body) > 2_000_000:
        raise HTTPException(413, T("hook.too_large"))
    try:
        import json
        payload = json.loads(body or b"{}")
    except ValueError:
        raise HTTPException(400, T("hook.bad_json"))
    if not isinstance(payload, dict):
        raise HTTPException(400, T("hook.bad_json"))

    raw, event = import_hook.paths_from_payload(payload)
    if event == "Test":
        with transaction(conn):
            history(conn, "scan", "import_hook_test", T("hist.import_hook_test", ip=ip))
        return {"ok": True, "event": event, "folders": []}

    prefixes = settings_store.get(conn, "import_path_prefixes")
    folders, ignored = set(), []
    for p in raw:
        rel = import_hook.map_path(p, prefixes)
        if rel is None:
            ignored.append(p[:300])
            continue
        folders.add(import_hook.folder_for(rel))
    if ignored:
        with transaction(conn):
            history(conn, "scan", "import_hook_ignored",
                    T("hist.import_hook_ignored", n=len(ignored), example=ignored[0]),
                    details={"event": event, "paths": ignored[:20]})
    if folders:
        import_hook.submit(sorted(folders))
    return {"ok": True, "event": event, "folders": sorted(folders), "ignored": ignored[:20]}


@router.get("/import/key")
def get_key(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    with transaction(conn):
        key = import_hook.get_key(conn)
    return {"key": key, "path": "/api/hooks/import"}


@router.post("/import/key")
def regenerate_key(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    with transaction(conn):
        key = import_hook.regenerate_key(conn)
        history(conn, "settings", "import_hook_key", T("hist.import_hook_key"), username=user["username"])
    return {"key": key, "path": "/api/hooks/import"}
