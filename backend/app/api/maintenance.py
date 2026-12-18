"""Mantenimiento: reparar archivos .lrc con líneas repetidas.

Entre la 0.1.0 y la 0.4.0, guardar desde Revisión duplicaba cada línea del .lrc
(mismo tiempo y mismo texto). Aquí se listan los archivos afectados y, solo con
la confirmación explícita del usuario, se reescriben sin las repeticiones,
guardando antes una copia del original en /data/backups/lrc/.
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import embed
from ..db import history, now_iso, transaction
from ..lyrics.lrc import TS_RE, _ts_to_seconds
from ..lyrics.writer import read_text_file, write_lrc
from ..paths import UnsafePathError, lrc_path_for
from .deps import current_user, get_db
from ..i18n import T

router = APIRouter(prefix="/api/maintenance", tags=["maintenance"])

MAX_LRC_BYTES = 512_000


def dedupe_lrc(text: str) -> tuple[str, int, int]:
    """Quita las líneas con tiempo repetidas exactas (mismos tiempos y mismo texto).

    Conserva todo lo demás tal cual: metadatos, líneas vacías, orden y formato.
    Devuelve (texto nuevo, líneas quitadas, líneas con tiempo).
    """
    seen: set[tuple[tuple[int, ...], str]] = set()
    out: list[str] = []
    removed = timed = 0
    for raw in text.splitlines():
        s = raw.strip()
        times: list[int] = []
        pos = 0
        while (m := TS_RE.match(s, pos)):
            times.append(round(_ts_to_seconds(m) * 100))
            pos = m.end()
        if not times:
            out.append(raw)
            continue
        timed += 1
        key = (tuple(times), s[pos:].strip())
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        out.append(raw)
    new = "\n".join(out) + ("\n" if text.endswith(("\n", "\r")) else "")
    return new, removed, timed


def _from_review(conn: sqlite3.Connection, track_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM lyrics WHERE track_id=? AND status IN ('written','superseded')"
        " AND json_extract(details,'$.approved_by') IS NOT NULL LIMIT 1", (track_id,)).fetchone() is not None


def _inspect(track: sqlite3.Row) -> dict | None:
    try:
        path = lrc_path_for(track["path"])
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_LRC_BYTES:
            return None
        text = read_text_file(path, limit=MAX_LRC_BYTES)
    except (UnsafePathError, OSError):
        return None
    new, removed, timed = dedupe_lrc(text)
    if not removed:
        return None
    return {"path": path, "text": text, "new": new, "removed": removed, "lines": timed}


@router.get("/duplicate-lrc")
def find_duplicates(user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    """Lista los .lrc de la biblioteca con líneas repetidas exactas. No modifica nada."""
    rows = conn.execute("SELECT id, path, artist, title FROM tracks WHERE missing=0 AND has_external_lrc=1"
                        " ORDER BY artist COLLATE NOCASE, title COLLATE NOCASE").fetchall()
    items = []
    for t in rows:
        info = _inspect(t)
        if info is None:
            continue
        items.append({"track_id": t["id"], "artist": t["artist"], "title": t["title"],
                      "lrc_path": t["path"].rsplit(".", 1)[0] + ".lrc", "lines": info["lines"],
                      "duplicates": info["removed"], "from_review": _from_review(conn, t["id"])})
    return {"checked": len(rows), "items": items}


class RepairIn(BaseModel):
    track_ids: list[int] = Field(min_length=1, max_length=20000)


@router.post("/duplicate-lrc/repair")
def repair_duplicates(body: RepairIn, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    """Reescribe los .lrc indicados sin las líneas repetidas, con copia previa de cada original."""
    repaired, removed, failed = 0, 0, []
    unchanged = 0
    for tid in dict.fromkeys(body.track_ids):
        t = conn.execute("SELECT id, path FROM tracks WHERE id=? AND missing=0", (tid,)).fetchone()
        if t is None:
            failed.append({"track_id": tid, "error": T("track.not_found")})
            continue
        info = _inspect(t)  # se vuelve a leer: el archivo pudo cambiar desde la búsqueda
        if info is None:
            unchanged += 1
            continue
        try:
            res = write_lrc(t["path"], info["new"], overwrite=True)
        except (UnsafePathError, OSError) as exc:
            failed.append({"track_id": tid, "error": type(exc).__name__})
            continue
        repaired += 1
        removed += info["removed"]
        with transaction(conn):
            ts = now_iso()
            embed.auto_enqueue(conn, tid)
            # La copia en la base de datos de la letra escrita también se limpia.
            for lyr in conn.execute("SELECT id, content FROM lyrics WHERE track_id=? AND status='written'",
                                    (tid,)).fetchall():
                new, n, timed = dedupe_lrc(lyr["content"])
                if n:
                    conn.execute("UPDATE lyrics SET content=?, line_count=?, updated_at=? WHERE id=?",
                                 (new, timed, ts, lyr["id"]))
            history(conn, "manual", "lrc_deduplicated",
                    T("hist.lrc_deduplicated", n=info["removed"], file=res.path.name),
                    track_id=tid, username=user["username"],
                    details={"removed": info["removed"], "backup": str(res.backup_path) if res.backup_path else None})
    if not repaired and failed and not unchanged:
        raise HTTPException(500, T("maint.repair_failed"))
    return {"ok": True, "repaired": repaired, "removed_lines": removed, "unchanged": unchanged, "failed": failed}
