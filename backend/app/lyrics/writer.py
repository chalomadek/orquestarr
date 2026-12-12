"""Escritura atómica y segura de archivos .lrc.

Reglas:
- Nunca se sobrescribe un .lrc existente salvo `overwrite=True`, que solo se usa
  cuando el administrador lo autoriza explícitamente desde la interfaz. Aun así,
  el original se copia antes a /data/backups/lrc/.
- Escritura: archivo temporal oculto en el mismo directorio (necesario para que el
  renombrado sea atómico en el mismo sistema de archivos), fsync, y luego
  `os.link` (falla si el destino ya existe -> sin carreras) o `os.replace` cuando
  hay autorización para sobrescribir. El temporal se elimina siempre.
- Solo se escriben rutas dentro de /music con extensión .lrc.
"""
from __future__ import annotations

import errno
import os
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path

from ..config import get_config
from ..db import utcnow
from ..paths import TEMP_MARKER, UnsafePathError, lrc_path_for, to_relative_unresolved


class LrcConflict(Exception):
    def __init__(self, path: Path):
        super().__init__(f"ya existe {path.name}")
        self.path = path


@dataclass
class WriteResult:
    path: Path
    rel_path: str
    overwritten: bool
    backup_path: Path | None


def _backup_existing(target: Path) -> Path:
    cfg = get_config()
    rel = to_relative_unresolved(target)
    dest = cfg.backups_dir / "lrc" / utcnow().strftime("%Y%m%d-%H%M%S") / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(target, dest)
    return dest


def write_lrc(audio_rel: str, content: str, *, overwrite: bool = False) -> WriteResult:
    target = lrc_path_for(audio_rel)
    if target.suffix != ".lrc":
        raise UnsafePathError("solo se pueden escribir archivos .lrc")
    if not target.parent.is_dir():
        raise FileNotFoundError(str(target.parent))
    exists = target.exists() or target.is_symlink()
    if exists and not overwrite:
        raise LrcConflict(target)
    if target.is_symlink():
        raise UnsafePathError("el .lrc de destino es un enlace simbólico")

    data = content.encode("utf-8")
    tmp = target.parent / f".{target.stem}{TEMP_MARKER}{secrets.token_hex(4)}.lrc"
    backup = None
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        if exists:
            backup = _backup_existing(target)
            os.replace(tmp, target)
        else:
            try:
                os.link(tmp, target)  # atómico y nunca sobrescribe
            except FileExistsError:
                raise LrcConflict(target)
            except OSError as exc:
                if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.EMLINK):
                    raise
                # Sistemas de archivos sin enlaces duros: creación exclusiva.
                try:
                    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                except FileExistsError:
                    raise LrcConflict(target)
                try:
                    os.write(fd, data)
                    os.fsync(fd)
                finally:
                    os.close(fd)
        _fsync_dir(target.parent)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return WriteResult(target, to_relative_unresolved(target), exists, backup)


def _fsync_dir(d: Path) -> None:
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def read_text_file(path: Path, limit: int = 1_000_000) -> str:
    with open(path, "rb") as f:
        raw = f.read(limit)
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            if enc == "utf-16" and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                continue
            return text
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")
