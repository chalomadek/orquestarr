"""Aviso a un servidor multimedia (Navidrome, Jellyfin o Plex) cuando la cola termina.

Solo se avisa cuando NO queda ningún trabajo activo (pendiente o en ejecución) y se
escribió al menos un .lrc desde el último aviso: un único reescaneo por tanda, no
uno por archivo.

- Navidrome: API Subsonic `startScan` (requiere usuario administrador). Escaneo rápido.
- Jellyfin: `POST /Library/Refresh` con clave API (Panel de control → Claves API).
- Plex: `GET /library/sections/{id}/refresh` de las bibliotecas de música, con X-Plex-Token.

Los mensajes de error nunca incluyen credenciales ni la URL completa con parámetros.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import sqlite3
from typing import Any

import httpx

from . import queue, settings_store
from .config import APP_VERSION
from .db import dumps, get_conn, history, loads, now_iso, transaction
from .i18n import T

log = logging.getLogger("orquestarr.media_server")

STATE_KEY = "_media_notify_state"
TIMEOUT = 15.0
RETRY_SECONDS = 15 * 60
MAX_FAILURES = 3
LABELS = {"navidrome": "Navidrome", "jellyfin": "Jellyfin", "plex": "Plex"}


class MediaServerError(RuntimeError):
    pass


def _config(conn: sqlite3.Connection) -> dict:
    s = settings_store.get_all(conn)
    return {"type": s["media_server_type"], "url": s["media_server_url"], "user": s["media_server_user"],
            "secret": s["media_server_secret"]}


def _client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, follow_redirects=False,
                        headers={"User-Agent": f"Orquestarr/{APP_VERSION}", "Accept": "application/json"})


def _check(r: httpx.Response, what: str) -> httpx.Response:
    if r.status_code in (401, 403):
        raise MediaServerError(T("media.bad_credentials", what=what, status=r.status_code))
    if r.status_code >= 400:
        raise MediaServerError(T("media.http", what=what, status=r.status_code))
    return r


# ---- Navidrome (Subsonic) ------------------------------------------------------

def _subsonic(client: httpx.Client, cfg: dict, endpoint: str, **extra: Any) -> dict:
    if not cfg["user"] or not cfg["secret"]:
        raise MediaServerError(T("media.navidrome_needs_user"))
    salt = secrets.token_hex(8)
    token = hashlib.md5((cfg["secret"] + salt).encode()).hexdigest()  # esquema de autenticación Subsonic
    params = {"u": cfg["user"], "t": token, "s": salt, "v": "1.16.1", "c": "orquestarr", "f": "json", **extra}
    r = _check(client.get(f"{cfg['url']}/rest/{endpoint}", params=params), endpoint)
    try:
        body = r.json()["subsonic-response"]
    except (ValueError, KeyError, TypeError):
        raise MediaServerError(T("media.navidrome_unexpected", what=endpoint))
    if body.get("status") != "ok":
        msg = (body.get("error") or {}).get("message") or "error desconocido"
        raise MediaServerError(T("media.error_from", what=endpoint, message=msg))
    return body


# ---- Jellyfin ------------------------------------------------------------------

def _jellyfin_headers(cfg: dict) -> dict:
    if not cfg["secret"]:
        raise MediaServerError(T("media.jellyfin_needs_key"))
    return {"Authorization": f'MediaBrowser Token="{cfg["secret"]}"'}


# ---- Plex ----------------------------------------------------------------------

def _plex_music_sections(client: httpx.Client, cfg: dict) -> list[str]:
    if not cfg["secret"]:
        raise MediaServerError(T("media.plex_needs_token"))
    r = _check(client.get(f"{cfg['url']}/library/sections", headers={"X-Plex-Token": cfg["secret"]}),
               "library/sections")
    try:
        dirs = r.json()["MediaContainer"].get("Directory", [])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise MediaServerError(T("media.plex_unexpected"))
    return [str(d["key"]) for d in dirs if d.get("type") == "artist" and "key" in d]


# ---- Operaciones -----------------------------------------------------------------

def test_connection(cfg: dict) -> str:
    """Comprueba URL y credenciales sin lanzar ningún escaneo."""
    if cfg["type"] == "none":
        raise MediaServerError(T("media.none"))
    if not cfg["url"]:
        raise MediaServerError(T("media.no_url"))
    try:
        with _client() as client:
            if cfg["type"] == "navidrome":
                body = _subsonic(client, cfg, "ping")
                return T("media.navidrome_ok", version=body.get("serverVersion") or body.get("version", "") or "?")
            if cfg["type"] == "jellyfin":
                r = _check(client.get(f"{cfg['url']}/System/Info", headers=_jellyfin_headers(cfg)), "System/Info")
                info = r.json() if r.content else {}
                return T("media.jellyfin_ok", version=info.get("Version", "") or "?")
            sections = _plex_music_sections(client, cfg)
            if not sections:
                raise MediaServerError(T("media.plex_no_music"))
            return T("media.plex_ok", n=len(sections))
    except httpx.HTTPError as exc:
        raise MediaServerError(T("media.connect_failed", error=type(exc).__name__)) from None


def trigger_rescan(cfg: dict) -> str:
    try:
        with _client() as client:
            if cfg["type"] == "navidrome":
                _subsonic(client, cfg, "startScan")
                return T("media.navidrome_scan")
            if cfg["type"] == "jellyfin":
                _check(client.post(f"{cfg['url']}/Library/Refresh", headers=_jellyfin_headers(cfg)), "Library/Refresh")
                return T("media.jellyfin_scan")
            if cfg["type"] == "plex":
                sections = _plex_music_sections(client, cfg)
                if not sections:
                    raise MediaServerError(T("media.plex_no_music_short"))
                for key in sections:
                    _check(client.get(f"{cfg['url']}/library/sections/{key}/refresh",
                                      headers={"X-Plex-Token": cfg["secret"]}), "refresh")
                return T("media.plex_scan", n=len(sections))
    except httpx.HTTPError as exc:
        raise MediaServerError(T("media.connect_failed", error=type(exc).__name__)) from None
    raise MediaServerError(T("media.none"))


def _get_state(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (STATE_KEY,)).fetchone()
    state = loads(row["value"], {}) if row else {}
    return state if isinstance(state, dict) else {}


def _set_state(conn: sqlite3.Connection, state: dict) -> None:
    conn.execute("INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET"
                 " value=excluded.value, updated_at=excluded.updated_at", (STATE_KEY, dumps(state), now_iso()))


def notify_if_queue_drained() -> str | None:
    """Llamado cada minuto por el planificador. Devuelve el resultado si avisó."""
    from datetime import datetime, timezone
    with get_conn() as conn:
        cfg = _config(conn)
        state = _get_state(conn)
        if cfg["type"] == "none" or not cfg["url"]:
            return None
        if "marker" not in state:
            # Primera vez: no avisar por letras escritas antes de configurar el servidor.
            with transaction(conn):
                _set_state(conn, {"marker": now_iso(), "failures": 0})
            return None
        active = conn.execute(f"SELECT COUNT(*) FROM jobs WHERE status IN {queue._in(queue.ACTIVE)}").fetchone()[0]
        if active:
            return None
        written, last_ts = conn.execute(
            "SELECT COUNT(*), MAX(updated_at) FROM lyrics WHERE status='written' AND updated_at>?",
            (state["marker"],)).fetchone()
        if not written:
            return None
        if state.get("failures", 0) >= MAX_FAILURES:
            return None  # se reintenta cuando se escriba otra letra nueva tras un aviso fallido
        last = state.get("last_attempt")
        if last and (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() < RETRY_SECONDS:
            return None
    label = LABELS.get(cfg["type"], cfg["type"])
    try:
        msg = trigger_rescan(cfg)
    except MediaServerError as exc:
        with get_conn() as conn, transaction(conn):
            failures = state.get("failures", 0) + 1
            new_state = {**state, "failures": failures, "last_attempt": now_iso()}
            if failures >= MAX_FAILURES:
                # Se abandona esta tanda; la próxima letra escrita vuelve a activar el aviso.
                new_state = {"marker": last_ts, "failures": 0, "last_attempt": now_iso()}
            _set_state(conn, new_state)
            history(conn, "error", "media_server_error", T("hist.media_error", server=label, error=str(exc)))
        log.warning("Aviso a %s fallido: %s", label, exc)
        return None
    with get_conn() as conn, transaction(conn):
        _set_state(conn, {"marker": last_ts, "failures": 0, "last_attempt": now_iso()})
        history(conn, "system", "media_server_notified",
                T("hist.media_notified", n=written, message=msg))
    log.info("%s (%d letras nuevas)", msg, written)
    return msg
