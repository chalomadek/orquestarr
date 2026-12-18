"""Avisos de importación (Lidarr u otra herramienta): escaneo inmediato de las carpetas recibidas.

- Las rutas llegan como las ve la otra aplicación; se traducen a rutas relativas de
  /music con los prefijos configurados (`import_path_prefixes`).
- Las carpetas se acumulan unos segundos y se escanean juntas en un hilo aparte, para
  que la respuesta HTTP sea inmediata y varias importaciones seguidas se agrupen.
"""
from __future__ import annotations

import hmac
import logging
import secrets
import sqlite3
import threading
import time
from pathlib import PurePosixPath

from .config import get_config
from .db import now_iso
from .paths import UnsafePathError, is_audio, resolve_in_music

log = logging.getLogger("orquestarr.import_hook")

KEY_SETTING = "import_hook_key"
MAX_PATHS = 500
DEBOUNCE_SECONDS = 5.0

_pending: set[str] = set()
_cv = threading.Condition()
_thread: threading.Thread | None = None
_last_result: dict | None = None


# ---------------------------------------------------------------- clave

def get_key(conn: sqlite3.Connection, *, create: bool = True) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (KEY_SETTING,)).fetchone()
    if row is not None:
        import json
        try:
            value = json.loads(row["value"])
        except ValueError:
            value = None
        if isinstance(value, str) and len(value) >= 32:
            return value
    return regenerate_key(conn) if create else None


def regenerate_key(conn: sqlite3.Connection) -> str:
    import json
    key = secrets.token_hex(24)
    conn.execute("INSERT INTO settings(key, value, updated_at) VALUES (?,?,?)"
                 " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                 (KEY_SETTING, json.dumps(key), now_iso()))
    return key


def key_matches(conn: sqlite3.Connection, sent: str | None) -> bool:
    expected = get_key(conn, create=False)
    if not expected or not sent:
        return False
    return hmac.compare_digest(sent.encode(), expected.encode())


# ---------------------------------------------------------------- rutas

def _norm(p: str) -> str:
    p = p.replace("\\", "/").strip()
    while "//" in p:
        p = p.replace("//", "/")
    return p.rstrip("/") or "/"


def map_path(raw: str, prefixes: list[str]) -> str | None:
    """Ruta de la otra aplicación -> ruta relativa dentro de /music (o None si no corresponde)."""
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw or len(raw) > 4096:
        return None
    p = _norm(raw)
    roots = [_norm(str(get_config().music_root))] + [_norm(x) for x in prefixes if x and x.strip()]
    for root in roots:
        if root == "/":
            continue
        if p == root:
            return ""
        if p.startswith(root + "/"):
            rel = p[len(root) + 1:]
            try:
                resolve_in_music(rel)
            except UnsafePathError:
                return None
            return PurePosixPath(rel).as_posix()
    return None


def folder_for(rel: str) -> str:
    """Carpeta a escanear para una ruta relativa: la propia carpeta, o la del archivo."""
    if rel == "":
        return ""
    abs_path = resolve_in_music(rel)
    if abs_path.is_dir():
        return rel
    if is_audio(rel) or abs_path.is_file() or not abs_path.exists():
        parent = PurePosixPath(rel).parent.as_posix()
        return "" if parent == "." else parent
    return rel


def paths_from_payload(payload: dict) -> tuple[list[str], str]:
    """Extrae rutas de un aviso de Lidarr o del formato genérico. Devuelve (rutas, tipo de evento)."""
    event = str(payload.get("eventType") or payload.get("event") or "generic")
    out: list[str] = []

    def add(v):
        if isinstance(v, str):
            out.append(v)

    for key in ("trackFiles", "deletedFiles"):
        for f in payload.get(key) or []:
            if isinstance(f, dict):
                add(f.get("path"))
    for f in payload.get("renamedTrackFiles") or []:
        if isinstance(f, dict):
            add(f.get("path"))
            add(f.get("previousPath"))
    tf = payload.get("trackFile")
    if isinstance(tf, dict):
        add(tf.get("path"))
    if not out and event in ("AlbumDelete", "ArtistDelete"):
        art = payload.get("artist")
        if isinstance(art, dict):
            add(art.get("path"))
    add(payload.get("path"))
    for p in payload.get("paths") or []:
        add(p)
    return out[:MAX_PATHS], event


# ---------------------------------------------------------------- cola

def submit(folders: list[str]) -> None:
    global _thread
    with _cv:
        _pending.update(folders)
        _cv.notify()
        if get_config().disable_background:
            return
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_loop, name="import-hook", daemon=True)
            _thread.start()


def flush() -> dict | None:
    """Escanea ya lo pendiente (usado por las pruebas y por el hilo)."""
    global _last_result
    with _cv:
        folders = sorted(_pending)
        _pending.clear()
    if not folders:
        return None
    from . import scanner
    try:
        _last_result = scanner.run_scoped_scan(folders, trigger="import")
    except Exception:
        log.exception("Error en el escaneo de importación")
        _last_result = None
    return _last_result


def _loop() -> None:
    while True:
        with _cv:
            while not _pending:
                _cv.wait()
        time.sleep(DEBOUNCE_SECONDS)  # agrupar avisos seguidos (p. ej. un aviso por disco)
        flush()


def reset() -> None:
    with _cv:
        _pending.clear()

