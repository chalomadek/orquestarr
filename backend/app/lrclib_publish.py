"""Publicación opcional en LRCLIB de las letras sincronizadas que genera Orquestarr.

Reglas (desactivado por defecto; ver Configuración → «Publicar en LRCLIB»):
- Solo letras sincronizadas guardadas (.lrc escrito) cuyo origen es la IA de Orquestarr
  (alineadas o transcritas), o una edición manual en Revisión de una de ellas.
  Nunca lo que vino de LRCLIB u otras fuentes, ni .lrc preexistentes o incrustados.
- Las guardadas automáticamente necesitan una calidad mínima; las aprobadas en Revisión no.
- Requiere título, artista, álbum y duración en las etiquetas.
- Antes de enviar se consulta LRCLIB: si ya tiene letra sincronizada para esa canción y
  duración (±2 s), no se envía (publicar crearía una revisión nueva que pasaría a ser la vigente).
- El token de publicación se obtiene resolviendo la prueba de trabajo de LRCLIB en un
  proceso aparte. Se respetan 429/503 y Retry-After.
"""
from __future__ import annotations

import logging
import os
import random
import sqlite3
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

from . import settings_store
from .db import history, loads, now_iso, transaction, utcnow
from .lyrics import lrc
from .lyrics.lrclib import LrclibClient, LrclibError

log = logging.getLogger("orquestarr.lrclib_publish")

APP_SOURCES = ("aligned", "transcribed")
ACTIVE = ("pending", "publishing")
MAX_ATTEMPTS = 5
POW_SECONDS = 240  # el desafío caduca a los 5 minutos
STATUS_LABELS = {"pending": "En cola", "publishing": "Publicando", "published": "Publicada",
                 "skipped": "No enviada", "error": "Error"}


class NotEligible(ValueError):
    pass


# ---------------------------------------------------------------------------
# Elegibilidad
# ---------------------------------------------------------------------------

def _origin(conn: sqlite3.Connection, row: sqlite3.Row) -> tuple[str | None, bool]:
    """(origen de IA o None, aprobada por una persona)."""
    details = loads(row["details"]) if row["details"] else {}
    details = details if isinstance(details, dict) else {}
    approved = bool(details.get("approved_by"))
    if row["source"] in APP_SOURCES:
        return row["source"], approved
    if row["source"] == "manual" and details.get("from_lyrics_id"):
        prev = conn.execute("SELECT source FROM lyrics WHERE id=? AND track_id=?",
                            (details["from_lyrics_id"], row["track_id"])).fetchone()
        if prev and prev["source"] in APP_SOURCES:
            return prev["source"], approved
    return None, approved


def check(conn: sqlite3.Connection, lyrics_id: int, min_score: float | None = None) -> tuple[sqlite3.Row, sqlite3.Row]:
    """Devuelve (lyrics, track) o lanza NotEligible con el motivo."""
    row = conn.execute("SELECT * FROM lyrics WHERE id=?", (lyrics_id,)).fetchone()
    if row is None:
        raise NotEligible("la letra ya no existe")
    track = conn.execute("SELECT * FROM tracks WHERE id=?", (row["track_id"],)).fetchone()
    if track is None or track["missing"]:
        raise NotEligible("la canción ya no está en la biblioteca")
    if track["skipped"]:
        raise NotEligible("la canción está omitida")
    if row["kind"] != "synced" or row["status"] != "written":
        raise NotEligible("no es la letra sincronizada guardada actualmente")
    origin, approved = _origin(conn, row)
    if origin is None:
        raise NotEligible("la letra no la generó Orquestarr (solo se publican las alineadas o transcritas con IA)")
    if not approved:
        if min_score is None:
            min_score = settings_store.get(conn, "lrclib_publish_min_score")
        if (row["quality_score"] or 0) < min_score:
            raise NotEligible(f"guardada sin revisión con calidad {row['quality_score'] or 0:.2f} "
                              f"(< {min_score:.2f}); apruébela en Revisión o baje el mínimo")
    missing = [n for n, v in (("título", track["title"]), ("artista", track["artist"]),
                              ("álbum", track["album"]), ("duración", track["duration"])) if not v]
    if missing:
        raise NotEligible("faltan etiquetas: " + ", ".join(missing))
    return row, track


def current_lyrics_id(conn: sqlite3.Connection, track_id: int) -> int | None:
    r = conn.execute("SELECT id FROM lyrics WHERE track_id=? AND status='written' AND kind='synced'"
                     " ORDER BY id DESC LIMIT 1", (track_id,)).fetchone()
    return r["id"] if r else None


# ---------------------------------------------------------------------------
# Cola
# ---------------------------------------------------------------------------

def enqueue(conn: sqlite3.Connection, lyrics_id: int, *, trigger: str, username: str | None = None) -> dict:
    """Añade la letra a la cola de publicación. Lanza NotEligible. Idempotente.

    Una publicación con error vuelve a la cola; una publicada o descartada por existir ya
    en LRCLIB no se repite.
    """
    if not settings_store.get(conn, "lrclib_publish_enabled"):
        raise NotEligible("la publicación en LRCLIB está desactivada en Configuración")
    row, track = check(conn, lyrics_id)
    ts = now_iso()
    existing = conn.execute("SELECT * FROM lrclib_publications WHERE lyrics_id=?", (lyrics_id,)).fetchone()
    if existing is not None:
        if existing["status"] == "error" or (existing["status"] == "skipped" and trigger == "manual"):
            conn.execute("UPDATE lrclib_publications SET status='pending', attempts=0, not_before=NULL, message=NULL,"
                         " trigger=?, username=?, updated_at=? WHERE id=?", (trigger, username, ts, existing["id"]))
        return dict(conn.execute("SELECT * FROM lrclib_publications WHERE id=?", (existing["id"],)).fetchone())
    cur = conn.execute("INSERT INTO lrclib_publications(track_id, lyrics_id, status, trigger, username, created_at,"
                       " updated_at) VALUES (?,?,?,?,?,?,?)", (track["id"], lyrics_id, "pending", trigger, username, ts, ts))
    return dict(conn.execute("SELECT * FROM lrclib_publications WHERE id=?", (cur.lastrowid,)).fetchone())


def auto_enqueue(conn: sqlite3.Connection, lyrics_id: int, *, force: bool | None = None,
                 username: str | None = None) -> bool:
    """Tras guardar una letra: encola si corresponde. force=True/False anula la opción automática."""
    try:
        if not settings_store.get(conn, "lrclib_publish_enabled"):
            return False
        wanted = settings_store.get(conn, "lrclib_publish_auto") if force is None else force
        if not wanted:
            return False
        enqueue(conn, lyrics_id, trigger="auto" if force is None else "manual", username=username)
        return True
    except NotEligible:
        return False


def enqueue_existing(conn: sqlite3.Connection, username: str | None) -> dict:
    """Encola todas las letras guardadas que cumplen las reglas y aún no se enviaron."""
    if not settings_store.get(conn, "lrclib_publish_enabled"):
        raise NotEligible("la publicación en LRCLIB está desactivada en Configuración")
    min_score = settings_store.get(conn, "lrclib_publish_min_score")
    rows = conn.execute(
        "SELECT l.id FROM lyrics l JOIN tracks t ON t.id=l.track_id"
        " WHERE l.status='written' AND l.kind='synced' AND t.missing=0 AND t.skipped=0"
        " AND l.source IN ('aligned','transcribed','manual')"
        " AND NOT EXISTS (SELECT 1 FROM lrclib_publications p WHERE p.lyrics_id=l.id)").fetchall()
    queued, reasons = 0, {}
    for r in rows:
        try:
            check(conn, r["id"], min_score)
        except NotEligible as exc:
            key = str(exc).split(" (")[0].split(":")[0]
            reasons[key] = reasons.get(key, 0) + 1
            continue
        enqueue(conn, r["id"], trigger="bulk", username=username)
        queued += 1
    return {"queued": queued, "not_eligible": reasons}


def cancel(conn: sqlite3.Connection, pub_id: int) -> bool:
    return conn.execute("DELETE FROM lrclib_publications WHERE id=? AND status='pending'", (pub_id,)).rowcount > 0


def recover(conn: sqlite3.Connection) -> int:
    return conn.execute("UPDATE lrclib_publications SET status='pending', updated_at=? WHERE status='publishing'",
                        (now_iso(),)).rowcount


# ---------------------------------------------------------------------------
# Envío
# ---------------------------------------------------------------------------

def payload_for(row: sqlite3.Row, track: sqlite3.Row) -> dict:
    parsed = lrc.parse(row["content"])
    lines = lrc.normalize_lines(parsed.lines)
    synced = lrc.serialize(lines).strip()  # sin cabeceras [ar:] [by:]…
    plain = "\n".join(ln.text.strip() for ln in lines).strip()
    while "\n\n\n" in plain:
        plain = plain.replace("\n\n\n", "\n\n")
    return {"trackName": track["title"], "artistName": track["artist"], "albumName": track["album"],
            "duration": round(float(track["duration"])), "plainLyrics": plain, "syncedLyrics": synced}


def solve_challenge(prefix: str, target: str, seconds: int = POW_SECONDS) -> str | None:
    """Resuelve la prueba de trabajo en un proceso hijo con prioridad baja."""
    if not (prefix.isalnum() and len(prefix) <= 128 and len(target) == 64
            and all(c in "0123456789abcdefABCDEF" for c in target)):
        raise LrclibError("desafío con formato inesperado")
    root = Path(__file__).resolve().parent.parent
    try:
        r = subprocess.run([sys.executable, "-m", "app.lyrics.pow", prefix, target, str(seconds)],
                           cwd=root, capture_output=True, text=True, timeout=seconds + 30,
                           preexec_fn=(lambda: os.nice(10)) if hasattr(os, "nice") else None)
    except subprocess.TimeoutExpired:
        return None
    nonce = r.stdout.strip()
    return nonce if r.returncode == 0 and nonce.isdigit() else None


def _retry_after(resp: Any, default: float) -> float:
    try:
        v = float(resp.headers.get("Retry-After", default))
    except (TypeError, ValueError):
        v = default
    return max(1.0, min(v, 3600.0)) + random.uniform(0.5, 3.0)


def _message(resp: Any) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            return f"{data.get('name') or ''} {data.get('message') or ''}".strip()[:300]
    except ValueError:
        pass
    return (resp.text or "")[:200]


def _finish(conn: sqlite3.Connection, pub: dict, status: str, message: str, *, delay: float | None = None) -> str:
    ts = now_iso()
    nb = (utcnow() + timedelta(seconds=delay)).isoformat(timespec="seconds") if delay else None
    with transaction(conn):
        conn.execute("UPDATE lrclib_publications SET status=?, message=?, not_before=?, updated_at=?,"
                     " published_at=CASE WHEN ?='published' THEN ? ELSE published_at END WHERE id=?",
                     (status, message[:500], nb, ts, status, ts, pub["id"]))
        if status in ("published", "skipped", "error"):
            event = {"published": "lrclib_published", "skipped": "lrclib_skipped", "error": "lrclib_error"}[status]
            text = {"published": "Letra publicada en LRCLIB", "skipped": "No se publicó en LRCLIB",
                    "error": "Error al publicar en LRCLIB"}[status]
            history(conn, "lookup", event, f"{text}: {message}" if message else text, track_id=pub["track_id"],
                    username=pub.get("username"), details={"lyrics_id": pub["lyrics_id"], "publication_id": pub["id"]})
    return status


def _retry(conn: sqlite3.Connection, pub: dict, message: str, delay: float) -> str:
    if pub["attempts"] >= MAX_ATTEMPTS:
        return _finish(conn, pub, "error", f"{message} (tras {pub['attempts']} intentos)")
    return _finish(conn, pub, "pending", message, delay=delay)


def claim(conn: sqlite3.Connection) -> dict | None:
    with transaction(conn):
        row = conn.execute("SELECT * FROM lrclib_publications WHERE status='pending'"
                           " AND (not_before IS NULL OR not_before <= ?) ORDER BY id LIMIT 1",
                           (now_iso(),)).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE lrclib_publications SET status='publishing', attempts=attempts+1, updated_at=?"
                     " WHERE id=?", (now_iso(), row["id"]))
    pub = dict(row)
    pub["attempts"] += 1
    return pub


def publish_one(conn: sqlite3.Connection, pub: dict, client: LrclibClient, solver=solve_challenge) -> str:
    """Procesa una publicación reclamada. Devuelve el estado final."""
    try:
        row, track = check(conn, pub["lyrics_id"])
    except NotEligible as exc:
        return _finish(conn, pub, "skipped", str(exc))
    body = payload_for(row, track)
    if not body["syncedLyrics"]:
        return _finish(conn, pub, "skipped", "la letra no tiene líneas con tiempo")
    try:
        existing = client.get_exact(track["artist"], track["title"], track["album"], track["duration"])
        if existing is not None and (existing.synced or existing.instrumental) and (
                existing.duration is None or abs(existing.duration - track["duration"]) <= 2):
            what = "marcada como instrumental" if existing.instrumental and not existing.synced else "con letra sincronizada"
            ref = f" (id {existing.id})" if existing.id else ""
            return _finish(conn, pub, "skipped", f"LRCLIB ya tiene esta canción {what}{ref}")

        resp = client.post("/api/request-challenge")
        if resp.status_code in (429, 503):
            return _retry(conn, pub, f"LRCLIB pidió esperar ({resp.status_code})", _retry_after(resp, 60))
        if resp.status_code != 200:
            return _retry(conn, pub, f"desafío rechazado ({resp.status_code}) {_message(resp)}", 600)
        try:
            ch = resp.json()
            prefix, target = str(ch["prefix"]), str(ch["target"])
        except (ValueError, KeyError, TypeError):
            return _retry(conn, pub, "respuesta del desafío no válida", 600)
        nonce = solver(prefix, target)
        if nonce is None:
            return _retry(conn, pub, "no se resolvió la prueba de trabajo a tiempo", 300)

        resp = client.post("/api/publish", body, headers={"X-Publish-Token": f"{prefix}:{nonce}"})
    except LrclibError as exc:
        return _retry(conn, pub, str(exc), 300 * pub["attempts"])
    if resp.status_code in (200, 201):
        return _finish(conn, pub, "published", f"{track['artist']} — {track['title']}")
    if resp.status_code in (429, 503):
        return _retry(conn, pub, f"LRCLIB pidió esperar ({resp.status_code})", _retry_after(resp, 60))
    msg = _message(resp)
    if resp.status_code == 400 and "PublishToken" in msg:
        return _retry(conn, pub, "token de publicación rechazado", 30)
    if resp.status_code >= 500:
        return _retry(conn, pub, f"LRCLIB respondió {resp.status_code}", 600 * pub["attempts"])
    return _finish(conn, pub, "error", f"LRCLIB respondió {resp.status_code}: {msg}")


def run_pending(conn: sqlite3.Connection, client: LrclibClient, *, limit: int = 20, solver=solve_challenge) -> int:
    """Publica hasta `limit` letras en cola, de a una. Devuelve cuántas se procesaron."""
    done = 0
    while done < limit and settings_store.get(conn, "lrclib_publish_enabled"):
        pub = claim(conn)
        if pub is None:
            break
        try:
            publish_one(conn, pub, client, solver)
        except Exception as exc:  # nunca dejar una publicación en 'publishing'
            log.exception("Error publicando en LRCLIB (%s)", pub["id"])
            _retry(conn, pub, f"error interno: {type(exc).__name__}", 600)
        done += 1
    return done


# ---------------------------------------------------------------------------
# Consultas para la API
# ---------------------------------------------------------------------------

def for_track(conn: sqlite3.Connection, track_id: int) -> dict:
    enabled = bool(settings_store.get(conn, "lrclib_publish_enabled"))
    lid = current_lyrics_id(conn, track_id)
    pub = None
    if lid is not None:
        r = conn.execute("SELECT * FROM lrclib_publications WHERE lyrics_id=?", (lid,)).fetchone()
        pub = dict(r) if r else None
    reason = None
    if lid is None:
        reason = "no hay letra sincronizada guardada"
    else:
        try:
            check(conn, lid)
        except NotEligible as exc:
            reason = str(exc)
    last = conn.execute("SELECT * FROM lrclib_publications WHERE track_id=? AND status='published'"
                        " ORDER BY id DESC LIMIT 1", (track_id,)).fetchone()
    return {"enabled": enabled, "lyrics_id": lid, "eligible": reason is None, "reason": reason,
            "publication": pub, "last_published": dict(last) if last else None}


def overview(conn: sqlite3.Connection, limit: int = 50) -> dict:
    counts = {r["status"]: r["n"] for r in
              conn.execute("SELECT status, COUNT(*) n FROM lrclib_publications GROUP BY status")}
    items = [dict(r) for r in conn.execute(
        "SELECT p.*, t.artist, t.title, t.album FROM lrclib_publications p LEFT JOIN tracks t ON t.id=p.track_id"
        " ORDER BY p.updated_at DESC, p.id DESC LIMIT ?", (limit,))]
    return {"enabled": bool(settings_store.get(conn, "lrclib_publish_enabled")),
            "auto": bool(settings_store.get(conn, "lrclib_publish_auto")), "counts": counts, "items": items}
