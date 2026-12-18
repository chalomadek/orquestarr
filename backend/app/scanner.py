"""Escaneo recursivo e incremental de la biblioteca.

Políticas:
- Archivo con mismo tamaño y mtime -> sin cambios (no se relee).
- Cambio de tamaño/mtime -> se releen metadatos y huella; si la huella cambió, la
  canción vuelve a evaluarse (lyrics_state = 'unchecked').
- Ruta nueva cuya huella coincide con una canción que ya no existe en su ruta ->
  se considera movida: se actualiza la ruta y se conserva el historial/letras.
- Canción no encontrada -> missing=1 (borrado lógico). Se cancelan sus trabajos
  pendientes. Tras `missing_retention_days` se purga de la base de datos.
"""
from __future__ import annotations

import fnmatch
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

from . import settings_store
from .config import get_config
from .db import get_conn, history, iso_in, now_iso, transaction
from .metadata import TrackMeta, content_hash, read_metadata
from .paths import TEMP_MARKER, is_audio, to_relative_unresolved
from .i18n import T, clip

log = logging.getLogger("orquestarr.scanner")

_scan_lock = threading.Lock()
_progress: dict = {"running": False}


@dataclass
class ScanStats:
    files_seen: int = 0
    new: int = 0
    modified: int = 0
    moved: int = 0
    missing: int = 0
    unchanged: int = 0
    errors: int = 0
    changed_track_ids: list[int] = field(default_factory=list)


def scan_progress() -> dict:
    return dict(_progress)


def is_scanning() -> bool:
    return _scan_lock.locked()


def _excluded(name: str, patterns: list[str]) -> bool:
    if name.startswith("."):
        return True
    return any(fnmatch.fnmatch(name, p) for p in patterns)


def iter_audio_files(root: Path, patterns: list[str]):
    """Recorre la biblioteca sin seguir enlaces simbólicos de directorio."""
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            log.warning("No se puede leer el directorio %s: %s", d, exc.strerror)
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    if not _excluded(e.name, patterns):
                        stack.append(Path(e.path))
                elif e.is_file(follow_symlinks=False) and is_audio(e.name) and TEMP_MARKER not in e.name:
                    yield Path(e.path), e.stat(follow_symlinks=False)
            except OSError:
                continue


def _track_values(meta: TrackMeta, has_lrc: bool) -> dict:
    return {
        "artist": meta.artist, "title": meta.title, "album": meta.album,
        "album_artist": meta.album_artist, "duration": meta.duration,
        "has_external_lrc": int(has_lrc),
        "has_embedded_synced": int(bool(meta.embedded.synced)),
        "has_embedded_plain": int(bool(meta.embedded.plain)),
        "metadata_error": meta.error,
    }


def run_scan(trigger: str = "manual") -> dict:
    if not _scan_lock.acquire(blocking=False):
        raise RuntimeError(T("scan.running"))
    cfg = get_config()
    try:
        with get_conn() as conn:
            patterns = settings_store.get(conn, "scan_exclude_patterns")
            retention = settings_store.get(conn, "missing_retention_days")
            auto_process = settings_store.get(conn, "auto_process_new")
            cur = conn.execute(
                "INSERT INTO scan_history(trigger, status, started_at) VALUES (?, 'running', ?)",
                (trigger, now_iso()))
            scan_id = cur.lastrowid
        _progress.clear()
        _progress.update(running=True, scan_id=scan_id, files_seen=0, started_at=now_iso())
        stats = ScanStats()
        try:
            root = cfg.music_root
            if not root.is_dir():
                raise RuntimeError(T("scan.no_library", path=str(root)))
            _do_scan(root, patterns, stats)
            _purge_missing(retention)
            status, error = "completed", None
        except Exception as exc:  # registrar y continuar
            log.exception("Error de escaneo")
            status, error = "error", clip(str(exc), 500)
        with get_conn() as conn:
            conn.execute(
                "UPDATE scan_history SET status=?, finished_at=?, files_seen=?, new_count=?, modified_count=?,"
                " moved_count=?, missing_count=?, unchanged_count=?, error_count=?, error=? WHERE id=?",
                (status, now_iso(), stats.files_seen, stats.new, stats.modified, stats.moved, stats.missing,
                 stats.unchanged, stats.errors, error, scan_id))
            with transaction(conn):
                history(conn, "scan", f"scan_{status}",
                        T("hist.scan_done", trigger=T("trigger." + trigger), files=stats.files_seen, new=stats.new,
                          modified=stats.modified, moved=stats.moved, missing=stats.missing),
                        details={"scan_id": scan_id, "error": error})
        if status == "completed" and auto_process and stats.changed_track_ids:
            from . import queue
            queue.enqueue_lookups(stats.changed_track_ids, reason=T("reason.scan"))
        return {"scan_id": scan_id, "status": status, "error": error, **{
            k: getattr(stats, k) for k in ("files_seen", "new", "modified", "moved", "missing", "unchanged", "errors")}}
    finally:
        _progress["running"] = False
        _scan_lock.release()


def _in_scope(rel: str, scope: list[str] | None) -> bool:
    return scope is None or any(s == "" or rel == s or rel.startswith(s + "/") for s in scope)


def _do_scan(root: Path, patterns: list[str], stats: ScanStats, scope: list[str] | None = None) -> None:
    """Escanea toda la biblioteca o, con `scope`, solo esas carpetas (rutas relativas).

    Con `scope`, solo pueden quedar como eliminadas las canciones de esas carpetas.
    """
    with get_conn() as conn:
        known = {r["path"]: dict(r) for r in conn.execute(
            "SELECT id, path, size, mtime, content_hash, missing FROM tracks")}
    seen_paths: set[str] = set()
    new_files: list[tuple[Path, str, os.stat_result]] = []

    walk_roots = [root] if scope is None else [root / s for s in scope]
    for abs_path, st in (item for r in walk_roots for item in iter_audio_files(r, patterns)):
        stats.files_seen += 1
        _progress["files_seen"] = stats.files_seen
        rel = to_relative_unresolved(abs_path)
        seen_paths.add(rel)
        has_lrc = abs_path.with_suffix(".lrc").is_file()
        row = known.get(rel)
        if row is None:
            new_files.append((abs_path, rel, st))
            continue
        if row["size"] == st.st_size and abs(row["mtime"] - st.st_mtime) < 1e-3 and not row["missing"]:
            stats.unchanged += 1
            with get_conn() as conn:
                conn.execute("UPDATE tracks SET last_scanned_at=?, has_external_lrc=? WHERE id=?",
                             (now_iso(), int(has_lrc), row["id"]))
            continue
        try:
            meta = read_metadata(abs_path)
            h = content_hash(abs_path, st.st_size)
        except OSError as exc:
            stats.errors += 1
            log.warning("Error leyendo %s: %s", rel, exc.strerror)
            continue
        vals = _track_values(meta, has_lrc)
        changed = h != row["content_hash"] or row["missing"]
        with get_conn() as conn, transaction(conn):
            conn.execute(
                "UPDATE tracks SET artist=:artist, title=:title, album=:album, album_artist=:album_artist,"
                " duration=:duration, has_external_lrc=:has_external_lrc, has_embedded_synced=:has_embedded_synced,"
                " has_embedded_plain=:has_embedded_plain, metadata_error=:metadata_error, size=:size, mtime=:mtime,"
                " content_hash=:hash, missing=0, missing_since=NULL, last_scanned_at=:now, updated_at=:now"
                + (", lyrics_state=CASE WHEN skipped=1 THEN lyrics_state ELSE 'unchecked' END" if changed else "")
                + " WHERE id=:id",
                {**vals, "size": st.st_size, "mtime": st.st_mtime, "hash": h, "now": now_iso(), "id": row["id"]})
            history(conn, "scan", "track_modified" if not row["missing"] else "track_restored",
                    T("hist.track_modified" if not row["missing"] else "hist.track_restored", path=rel), track_id=row["id"])
        stats.modified += 1
        if changed:
            stats.changed_track_ids.append(row["id"])

    vanished = {p: r for p, r in known.items()
                if p not in seen_paths and not r["missing"] and _in_scope(p, scope)}
    by_hash: dict[str, dict] = {}
    for r in vanished.values():
        if r["content_hash"]:
            by_hash.setdefault(r["content_hash"], r)
    # Canciones ya marcadas como eliminadas también pueden "reaparecer" movidas.
    for p, r in known.items():
        if r["missing"] and r["content_hash"] and p not in seen_paths:
            by_hash.setdefault(r["content_hash"], r)

    for abs_path, rel, st in new_files:
        try:
            meta = read_metadata(abs_path)
            h = content_hash(abs_path, st.st_size)
        except OSError as exc:
            stats.errors += 1
            log.warning("Error leyendo %s: %s", rel, exc.strerror)
            continue
        has_lrc = abs_path.with_suffix(".lrc").is_file()
        vals = _track_values(meta, has_lrc)
        now = now_iso()
        moved_from = by_hash.pop(h, None)
        with get_conn() as conn, transaction(conn):
            if moved_from is not None:
                conn.execute(
                    "UPDATE tracks SET path=:path, artist=:artist, title=:title, album=:album, album_artist=:album_artist,"
                    " duration=:duration, has_external_lrc=:has_external_lrc, has_embedded_synced=:has_embedded_synced,"
                    " has_embedded_plain=:has_embedded_plain, metadata_error=:metadata_error, size=:size, mtime=:mtime,"
                    " missing=0, missing_since=NULL, last_scanned_at=:now, updated_at=:now,"
                    " lyrics_state=CASE WHEN :has_external_lrc=1 OR skipped=1 OR lyrics_state IN ('synced','instrumental')"
                    "   THEN lyrics_state ELSE 'unchecked' END WHERE id=:id",
                    {**vals, "path": rel, "size": st.st_size, "mtime": st.st_mtime, "now": now, "id": moved_from["id"]})
                # Si la canción tenía un .lrc escrito por Orquestarr y ahora no lo tiene, se reevalúa.
                if not has_lrc:
                    conn.execute("UPDATE tracks SET lyrics_state='unchecked' WHERE id=? AND lyrics_state='synced'"
                                 " AND lyrics_source IN ('external_lrc','lrclib_synced','aligned','transcribed','manual')",
                                 (moved_from["id"],))
                history(conn, "scan", "track_moved", T("hist.track_moved", old=moved_from["path"], new=rel),
                        track_id=moved_from["id"], details={"from": moved_from["path"], "to": rel})
                vanished.pop(moved_from["path"], None)
                stats.moved += 1
                stats.changed_track_ids.append(moved_from["id"])
            else:
                cur = conn.execute(
                    "INSERT INTO tracks(path, artist, title, album, album_artist, duration, format, size, mtime,"
                    " content_hash, has_external_lrc, has_embedded_synced, has_embedded_plain, metadata_error,"
                    " first_seen_at, last_scanned_at, updated_at) VALUES (:path, :artist, :title, :album,"
                    " :album_artist, :duration, :format, :size, :mtime, :hash, :has_external_lrc,"
                    " :has_embedded_synced, :has_embedded_plain, :metadata_error, :now, :now, :now)",
                    {**vals, "path": rel, "format": abs_path.suffix.lower().lstrip("."), "size": st.st_size,
                     "mtime": st.st_mtime, "hash": h, "now": now})
                history(conn, "scan", "track_new", T("hist.track_new", path=rel), track_id=cur.lastrowid)
                stats.new += 1
                stats.changed_track_ids.append(cur.lastrowid)

    for p, r in vanished.items():
        with get_conn() as conn, transaction(conn):
            conn.execute("UPDATE tracks SET missing=1, missing_since=?, updated_at=? WHERE id=? AND missing=0",
                         (now_iso(), now_iso(), r["id"]))
            conn.execute("UPDATE jobs SET status='cancelled', finished_at=?, updated_at=?, error=?"
                         " WHERE track_id=? AND status='pending'", (now_iso(), now_iso(), T("job.file_removed"), r["id"]))
            conn.execute("UPDATE jobs SET cancel_requested=1, updated_at=? WHERE track_id=? AND status IN"
                         " ('searching','separating','transcribing','aligning')", (now_iso(), r["id"]))
            history(conn, "scan", "track_missing", T("hist.track_missing", path=p), track_id=r["id"])
        stats.missing += 1


def run_scoped_scan(scope: list[str], trigger: str = "import") -> dict:
    """Escaneo parcial de carpetas concretas (p. ej. lo que acaba de importar Lidarr).

    Espera a que termine un escaneo en curso. No se registra en scan_history (para no
    alterar el horario ni el «Último escaneo» del panel), solo en el Historial.
    """
    cfg = get_config()
    root = cfg.music_root
    scope = sorted({s.strip("/") for s in scope})
    # Quitar carpetas contenidas en otras de la lista.
    scope = [s for s in scope if not any(o != s and (o == "" or s.startswith(o + "/")) for o in scope)]
    stats = ScanStats()
    with _scan_lock:
        with get_conn() as conn:
            patterns = settings_store.get(conn, "scan_exclude_patterns")
            auto_process = settings_store.get(conn, "auto_process_new")
        _progress.clear()
        _progress.update(running=True, scan_id=None, files_seen=0, started_at=now_iso(), scope=scope)
        try:
            _do_scan(root, patterns, stats, scope=scope)
        finally:
            _progress["running"] = False
    with get_conn() as conn, transaction(conn):
        history(conn, "scan", "import_scan",
                T("hist.import_scan", folders=len(scope), new=stats.new, modified=stats.modified,
                  moved=stats.moved, missing=stats.missing),
                details={"trigger": trigger, "folders": scope[:50]})
    queued = {"created": 0, "skipped": 0}
    if auto_process and stats.changed_track_ids:
        from . import queue
        queued = queue.enqueue_lookups(stats.changed_track_ids, reason=T("reason.import"))
    return {"folders": scope, "queued": queued["created"], **{
        k: getattr(stats, k) for k in ("files_seen", "new", "modified", "moved", "missing", "unchanged", "errors")}}


def _purge_missing(retention_days: int) -> None:
    if retention_days <= 0:
        cutoff = now_iso()
    else:
        cutoff = iso_in(-retention_days * 86400)
    with get_conn() as conn, transaction(conn):
        rows = conn.execute("SELECT id, path FROM tracks WHERE missing=1 AND missing_since < ?", (cutoff,)).fetchall()
        for r in rows:
            history(conn, "scan", "track_purged", T("hist.track_purged", path=r["path"]), details={"path": r["path"]})
            conn.execute("DELETE FROM tracks WHERE id=?", (r["id"],))
