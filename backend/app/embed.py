"""Letras escritas también dentro del archivo de audio (opcional, desactivado por defecto).

Reglas:
- Solo se escribe la letra sincronizada del `.lrc` que hay junto a la canción, en la
  etiqueta de letra estándar de cada formato (la que leen Navidrome, Jellyfin y Plex):
  USLT de ID3 (MP3, WAV), LYRICS (FLAC, OGG, Opus), ©lyr (M4A) y WM/Lyrics (WMA).
  El AAC sin contenedor (ADTS) no admite etiquetas fiables: se omite.
- Si el archivo ya trae una letra que no escribió Orquestarr, no se reemplaza sin la
  confirmación del administrador. Antes de reemplazarla se guarda en
  /data/backups/embedded/ (solo la etiqueta, no el audio) para poder restaurarla.
- Escritura atómica: copia oculta en la misma carpeta, se escribe y se comprueba la
  etiqueta y la duración en la copia, y solo entonces reemplaza al original. Si algo
  falla, el original queda intacto. Después se actualiza la huella de la canción para
  que el escaneo no la tome como modificada.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import mutagen
from mutagen.id3 import USLT

from . import settings_store
from .config import get_config
from .db import history, now_iso, transaction, utcnow
from .i18n import T, clip
from .lyrics import lrc
from .lyrics.writer import read_text_file
from .metadata import content_hash, ffprobe_duration
from .paths import TEMP_MARKER, UnsafePathError, lrc_path_for, resolve_in_music

log = logging.getLogger("orquestarr.embed")

SUPPORTED = {".mp3": "id3", ".wav": "id3", ".flac": "vorbis", ".ogg": "vorbis", ".opus": "vorbis",
             ".m4a": "mp4", ".wma": "asf"}
TAG_NAMES = {"id3": "ID3:USLT", "vorbis": "LYRICS", "mp4": "©lyr", "asf": "WM/Lyrics"}
STATUSES = ("pending", "written", "needs_confirm", "skipped", "error", "restored")
DURATION_TOLERANCE = 0.5


class EmbedError(Exception):
    pass


def _norm(text: str | None) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def _sha(text: str) -> str:
    return hashlib.sha256(_norm(text).encode("utf-8")).hexdigest()


def kind_for(path: str) -> str | None:
    return SUPPORTED.get(Path(path).suffix.lower())


# ---------------------------------------------------------------- etiquetas

def _open(path: Path):
    f = mutagen.File(str(path))
    if f is None:
        raise EmbedError(T("embed.unreadable"))
    return f


def read_tag(f, kind: str) -> str | None:
    tags = f.tags
    if tags is None:
        return None
    if kind == "id3":
        frames = tags.getall("USLT")
        return str(frames[0].text) if frames else None
    key = {"vorbis": "LYRICS", "mp4": "\xa9lyr", "asf": "WM/Lyrics"}[kind]
    if kind == "vorbis":
        values = tags.get(key) or tags.get(key.lower())
    else:
        values = tags.get(key)
    if not values:
        return None
    return str(values[0])


def _write_tag(f, kind: str, text: str | None) -> None:
    if kind == "id3":
        if f.tags is None:
            f.add_tags()
        f.tags.delall("USLT")
        if text is not None:
            f.tags.add(USLT(encoding=3, lang="und", desc="", text=text))
        return
    if f.tags is None:
        f.add_tags()
    key = {"vorbis": "LYRICS", "mp4": "\xa9lyr", "asf": "WM/Lyrics"}[kind]
    if text is None:
        for k in ([key, key.lower()] if kind == "vorbis" else [key]):
            if k in f.tags:
                del f.tags[k]
    else:
        f.tags[key] = [text]


def _atomic_write(audio: Path, kind: str, text: str | None) -> os.stat_result:
    """Escribe la etiqueta en una copia, la comprueba y reemplaza el original."""
    st = audio.stat()
    free = shutil.disk_usage(audio.parent).free
    if free < st.st_size + 64 * 2**20:
        raise EmbedError(T("embed.no_space"))
    before = ffprobe_duration(audio)
    tmp = audio.parent / f".{audio.stem}{TEMP_MARKER}{secrets.token_hex(4)}{audio.suffix}"
    try:
        shutil.copy2(audio, tmp)
        f = _open(tmp)
        _write_tag(f, kind, text)
        f.save()
        got = _norm(read_tag(_open(tmp), kind))
        if got != _norm(text):
            raise EmbedError(T("embed.verify_failed"))
        if before:
            after = ffprobe_duration(tmp)
            if after is None or abs(after - before) > DURATION_TOLERANCE:
                raise EmbedError(T("embed.verify_duration"))
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
        now = audio.stat()
        if (now.st_size, now.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
            raise EmbedError(T("embed.changed_meanwhile"))
        os.replace(tmp, audio)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return audio.stat()


def _refresh_track(conn: sqlite3.Connection, track_id: int, audio: Path, st: os.stat_result) -> None:
    """Actualiza la huella para que el próximo escaneo no tome la canción como modificada."""
    conn.execute("UPDATE tracks SET size=?, mtime=?, content_hash=?, updated_at=? WHERE id=?",
                 (st.st_size, st.st_mtime, content_hash(audio, st.st_size), now_iso(), track_id))


def _backup(track: dict, kind: str, value: str) -> str:
    cfg = get_config()
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    dest = cfg.backups_dir / "embedded" / stamp[:8] / f"{track['id']}-{stamp}-{secrets.token_hex(2)}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({"track_id": track["id"], "path": track["path"], "tag": TAG_NAMES[kind],
                                "value": value, "saved_at": now_iso()}, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    return str(dest.relative_to(cfg.backups_dir))


def _load_backup(name: str | None) -> dict | None:
    if not name:
        return None
    root = get_config().backups_dir.resolve()
    p = (root / name).resolve()
    if root not in p.parents or not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- cola

def enabled(conn: sqlite3.Connection) -> bool:
    return bool(settings_store.get(conn, "embed_lyrics_enabled"))


def enqueue(conn: sqlite3.Connection, track_id: int, *, trigger: str, username: str | None = None,
            confirm: bool = False, restore: bool = False) -> dict:
    """Pone la canción en la cola de escritura (o de restauración). Idempotente."""
    ts = now_iso()
    row = conn.execute("SELECT * FROM embedded_lyrics WHERE track_id=?", (track_id,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO embedded_lyrics(track_id, status, trigger, confirm_replace, restore, username,"
                     " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                     (track_id, "pending", trigger, int(confirm), int(restore), username, ts, ts))
    else:
        conn.execute("UPDATE embedded_lyrics SET status='pending', trigger=?, confirm_replace=?, restore=?,"
                     " message=NULL, attempts=0, username=?, updated_at=? WHERE id=?",
                     (trigger, int(confirm or (bool(row["confirm_replace"]) and row["status"] == "pending")),
                      int(restore), username, ts, row["id"]))
    return dict(conn.execute("SELECT * FROM embedded_lyrics WHERE track_id=?", (track_id,)).fetchone())


def auto_enqueue(conn: sqlite3.Connection, track_id: int) -> bool:
    """Tras guardar un .lrc: encola la escritura si la opción está activa."""
    if not enabled(conn) or kind_for(_track_path(conn, track_id) or "") is None:
        return False
    enqueue(conn, track_id, trigger="auto")
    return True


def _track_path(conn: sqlite3.Connection, track_id: int) -> str | None:
    r = conn.execute("SELECT path FROM tracks WHERE id=?", (track_id,)).fetchone()
    return r["path"] if r else None


def enqueue_existing(conn: sqlite3.Connection, username: str | None) -> dict:
    """Encola las canciones con .lrc que aún no tienen la letra escrita en el archivo."""
    rows = conn.execute(
        "SELECT t.id, t.path FROM tracks t LEFT JOIN embedded_lyrics e ON e.track_id=t.id"
        " WHERE t.missing=0 AND t.has_external_lrc=1 AND t.lyrics_state='synced'"
        " AND (e.id IS NULL OR e.status IN ('error','skipped'))").fetchall()
    n = 0
    for r in rows:
        if kind_for(r["path"]):
            enqueue(conn, r["id"], trigger="bulk", username=username)
            n += 1
    return {"queued": n}


def confirm_all(conn: sqlite3.Connection, username: str | None) -> dict:
    rows = conn.execute("SELECT track_id FROM embedded_lyrics WHERE status='needs_confirm'").fetchall()
    for r in rows:
        enqueue(conn, r["track_id"], trigger="manual", username=username, confirm=True)
    return {"queued": len(rows)}


def _finish(conn: sqlite3.Connection, row: dict, status: str, message: str | None = None, **fields: Any) -> str:
    sets = {"status": status, "message": clip(message, 500) if message else None, "updated_at": now_iso(),
            "attempts": row["attempts"] + 1, **fields}
    conn.execute(f"UPDATE embedded_lyrics SET {', '.join(k + '=?' for k in sets)} WHERE id=?",
                 (*sets.values(), row["id"]))
    return status


def process_one(conn: sqlite3.Connection, row: dict) -> str:
    track = conn.execute("SELECT * FROM tracks WHERE id=?", (row["track_id"],)).fetchone()
    if track is None or track["missing"]:
        return _finish(conn, row, "skipped", T("track.not_found"))
    track = dict(track)
    kind = kind_for(track["path"])
    if kind is None:
        return _finish(conn, row, "skipped", T("embed.unsupported", ext=Path(track["path"]).suffix.lower()))
    try:
        audio = resolve_in_music(track["path"], must_exist=True)
    except (FileNotFoundError, UnsafePathError) as exc:
        return _finish(conn, row, "error", T("track.file_inaccessible", error=type(exc).__name__))
    try:
        if row["restore"]:
            return _restore(conn, row, track, audio, kind)
        return _write(conn, row, track, audio, kind)
    except EmbedError as exc:
        status = _finish(conn, row, "error", str(exc))
    except (OSError, mutagen.MutagenError, ValueError) as exc:
        log.warning("No se pudo escribir la letra en %s: %s", track["path"], exc)
        status = _finish(conn, row, "error", T("embed.failed", error=f"{type(exc).__name__}: {exc}"))
    history(conn, "write", "embed_error", T("hist.embed_error", error=row_message(conn, row["id"])),
            track_id=track["id"])
    return status


def row_message(conn: sqlite3.Connection, row_id: int) -> str:
    r = conn.execute("SELECT message FROM embedded_lyrics WHERE id=?", (row_id,)).fetchone()
    return (r["message"] if r else "") or ""


def _write(conn: sqlite3.Connection, row: dict, track: dict, audio: Path, kind: str) -> str:
    try:
        lrc_file = lrc_path_for(track["path"])
    except UnsafePathError as exc:
        raise EmbedError(str(exc))
    if not lrc_file.is_file():
        return _finish(conn, row, "skipped", T("embed.no_lrc"))
    text = _norm(read_text_file(lrc_file))
    if not lrc.parse(text).synced:
        return _finish(conn, row, "skipped", T("embed.not_synced"))
    existing = _norm(read_tag(_open(audio), kind))
    new_hash = _sha(text)
    if existing == text:
        return _finish(conn, row, "written", T("embed.already"), content_hash=new_hash, confirm_replace=0)
    ours = bool(existing) and row["content_hash"] is not None and _sha(existing) == row["content_hash"]
    backup_file = row["backup_file"]
    if existing and not ours:
        if not row["confirm_replace"]:
            status = _finish(conn, row, "needs_confirm", T("embed.foreign", chars=len(existing)))
            history(conn, "write", "embed_needs_confirm", T("hist.embed_needs_confirm", path=track["path"]),
                    track_id=track["id"])
            return status
        backup_file = _backup(track, kind, existing)
    st = _atomic_write(audio, kind, text)
    with transaction(conn):
        _refresh_track(conn, track["id"], audio, st)
        status = _finish(conn, row, "written", None, content_hash=new_hash, backup_file=backup_file,
                         confirm_replace=0, written_at=now_iso())
        history(conn, "write", "embed_written",
                T("hist.embed_written_replaced" if existing and not ours else "hist.embed_written",
                  path=track["path"], tag=TAG_NAMES[kind]),
                track_id=track["id"], details={"backup": backup_file})
    return status


def _restore(conn: sqlite3.Connection, row: dict, track: dict, audio: Path, kind: str) -> str:
    existing = _norm(read_tag(_open(audio), kind))
    if existing and (row["content_hash"] is None or _sha(existing) != row["content_hash"]) \
            and not row["confirm_replace"]:
        # La letra actual ya no es la que escribió Orquestarr: no se toca.
        return _finish(conn, row, "error", T("embed.restore_changed"), restore=0)
    backup = _load_backup(row["backup_file"])
    if row["backup_file"] and backup is None:
        return _finish(conn, row, "error", T("embed.backup_missing"), restore=0)
    value = backup["value"] if backup else None
    st = _atomic_write(audio, kind, value)
    with transaction(conn):
        _refresh_track(conn, track["id"], audio, st)
        status = _finish(conn, row, "restored", None, restore=0, content_hash=None, confirm_replace=0)
        history(conn, "write", "embed_restored",
                T("hist.embed_restored" if value else "hist.embed_removed", path=track["path"]), track_id=track["id"])
    return status


def run_pending(conn: sqlite3.Connection, *, limit: int = 20, include_writes: bool | None = None) -> int:
    """Procesa la cola. Si la opción está desactivada solo se atienden las restauraciones."""
    writes = enabled(conn) if include_writes is None else include_writes
    done = 0
    for _ in range(limit):
        row = conn.execute("SELECT * FROM embedded_lyrics WHERE status='pending'"
                           + ("" if writes else " AND restore=1") + " ORDER BY id LIMIT 1").fetchone()
        if row is None:
            break
        # Sin transacción alrededor: la copia y la escritura del audio pueden tardar unos
        # segundos y no deben bloquear la base de datos. Las actualizaciones finales sí van juntas.
        process_one(conn, dict(row))
        done += 1
    return done


# ---------------------------------------------------------------- consultas

def for_track(conn: sqlite3.Connection, track_id: int) -> dict:
    t = conn.execute("SELECT path, has_external_lrc FROM tracks WHERE id=?", (track_id,)).fetchone()
    row = conn.execute("SELECT * FROM embedded_lyrics WHERE track_id=?", (track_id,)).fetchone()
    return {"enabled": enabled(conn), "supported": bool(t and kind_for(t["path"])),
            "tag": TAG_NAMES.get(kind_for(t["path"]) or "") if t else None,
            "has_lrc": bool(t and t["has_external_lrc"]), "item": dict(row) if row else None}


def overview(conn: sqlite3.Connection, limit: int = 100) -> dict:
    counts = {s: 0 for s in STATUSES}
    for r in conn.execute("SELECT status, COUNT(*) AS n FROM embedded_lyrics GROUP BY status"):
        counts[r["status"]] = r["n"]
    items = [dict(r) for r in conn.execute(
        "SELECT e.*, t.path, t.artist, t.title FROM embedded_lyrics e JOIN tracks t ON t.id=e.track_id"
        " WHERE e.status IN ('needs_confirm','error') ORDER BY e.status, e.updated_at DESC LIMIT ?", (limit,))]
    return {"enabled": enabled(conn), "counts": counts, "items": items}
