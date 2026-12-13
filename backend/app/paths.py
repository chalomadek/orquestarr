"""Validación de rutas: todo acceso a la biblioteca pasa por aquí (anti path traversal)."""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

from .config import get_config

AUDIO_EXTENSIONS = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma"}
TEMP_MARKER = ".orqtmp-"


class UnsafePathError(ValueError):
    pass


def music_root() -> Path:
    return get_config().music_root.resolve()


def to_relative(abs_path: Path) -> str:
    rel = abs_path.resolve().relative_to(music_root())
    return PurePosixPath(*rel.parts).as_posix()


def resolve_in_music(rel_path: str, *, must_exist: bool = False) -> Path:
    """Convierte una ruta relativa almacenada en una ruta absoluta dentro de /music.

    Rechaza rutas absolutas, componentes '..', bytes nulos y enlaces simbólicos que
    escapen de la raíz.
    """
    if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path:
        raise UnsafePathError("ruta vacía o inválida")
    p = PurePosixPath(rel_path)
    if p.is_absolute() or any(part in ("..", "") for part in p.parts):
        raise UnsafePathError("ruta fuera de la biblioteca")
    root = music_root()
    candidate = (root / Path(*p.parts))
    resolved = candidate.resolve(strict=False)
    if resolved != root and root not in resolved.parents:
        raise UnsafePathError("ruta fuera de la biblioteca")
    if must_exist and not resolved.exists():
        raise FileNotFoundError(rel_path)
    return candidate


def lrc_path_for(audio_rel: str) -> Path:
    """Ruta del .lrc junto al audio: mismo nombre base, extensión .lrc."""
    audio = resolve_in_music(audio_rel)
    lrc = audio.with_suffix(".lrc")
    # Validación adicional del resultado
    resolve_in_music(to_relative_unresolved(lrc))
    return lrc


def to_relative_unresolved(abs_path: Path) -> str:
    root = get_config().music_root
    rel = os.path.relpath(str(abs_path), str(root))
    return PurePosixPath(*Path(rel).parts).as_posix()


def is_audio(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in AUDIO_EXTENSIONS


def txt_path_for(audio_rel: str) -> Path:
    """Ruta del .txt de letra junto al audio (mismo nombre base). Solo se lee."""
    audio = resolve_in_music(audio_rel)
    txt = audio.with_suffix(".txt")
    resolve_in_music(to_relative_unresolved(txt))
    return txt
