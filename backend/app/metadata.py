"""Lectura de metadatos y letras incrustadas con Mutagen (solo lectura).

Ninguna función de este módulo escribe en los archivos de audio.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import mutagen
from mutagen.id3 import ID3, ID3NoHeaderError

from .lyrics import lrc

log = logging.getLogger("orquestarr.metadata")

HASH_CHUNK = 64 * 1024


@dataclass
class EmbeddedLyrics:
    synced: str | None = None      # LRC serializado
    plain: str | None = None
    synced_tag: str | None = None
    plain_tag: str | None = None


@dataclass
class TrackMeta:
    artist: str | None = None
    title: str | None = None
    album: str | None = None
    album_artist: str | None = None
    genres: list[str] = field(default_factory=list)
    duration: float | None = None
    embedded: EmbeddedLyrics = field(default_factory=EmbeddedLyrics)
    error: str | None = None


def content_hash(path: Path, size: int | None = None) -> str:
    """Huella parcial: sha256(tamaño + primeros 64 KiB + últimos 64 KiB).

    Barata en un NAS (no lee el archivo completo) y suficiente para detectar
    cambios de contenido y archivos movidos.
    """
    size = size if size is not None else path.stat().st_size
    h = hashlib.sha256()
    h.update(str(size).encode())
    with open(path, "rb") as f:
        h.update(f.read(HASH_CHUNK))
        if size > HASH_CHUNK * 2:
            f.seek(-HASH_CHUNK, os.SEEK_END)
            h.update(f.read(HASH_CHUNK))
    return h.hexdigest()


def _first(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
        if value is None:
            return None
    s = str(value).strip()
    return s[:500] or None


def _sylt_to_lrc(frame) -> str | None:
    # format: 1 = frames MPEG, 2 = milisegundos. Solo soportamos ms.
    if getattr(frame, "format", 2) != 2:
        return None
    lines = [lrc.Line(t / 1000.0, (text or "").strip()) for text, t in frame.text]
    if not lines:
        return None
    return lrc.serialize(sorted(lines, key=lambda x: x.time))


def _classify_text(text: str | None, emb: EmbeddedLyrics, tag: str) -> None:
    """Un campo de texto puede contener LRC (sincronizada) o letra plana."""
    if not text or not text.strip():
        return
    parsed = lrc.parse(text)
    if parsed.synced and parsed.text_lines:
        if emb.synced is None:
            emb.synced, emb.synced_tag = text.strip() + "\n", tag
    elif emb.plain is None:
        emb.plain, emb.plain_tag = text.strip(), tag


def _read_id3(tags, emb: EmbeddedLyrics) -> None:
    for frame in tags.getall("SYLT"):
        s = _sylt_to_lrc(frame)
        if s:
            emb.synced, emb.synced_tag = s, "ID3:SYLT"
            break
    for frame in tags.getall("USLT"):
        _classify_text(str(frame.text), emb, "ID3:USLT")
    for frame in tags.getall("TXXX"):
        desc = (frame.desc or "").upper()
        if desc in ("LYRICS", "UNSYNCEDLYRICS", "SYNCEDLYRICS", "LYRICS_SYNCED"):
            _classify_text(_first(frame.text), emb, f"ID3:TXXX:{desc}")


def _genres(value) -> list[str]:
    """Géneros como lista de textos (TCON de ID3 resuelve los códigos numéricos)."""
    if value is None:
        return []
    items = getattr(value, "genres", None)
    if items is None:
        items = value if isinstance(value, (list, tuple)) else [value]
    out = []
    for g in items:
        for part in str(g).replace(";", "/").split("/"):
            part = part.strip()
            if part and part not in out:
                out.append(part[:100])
    return out[:20]


def read_metadata(path: Path) -> TrackMeta:
    meta = TrackMeta()
    try:
        audio = mutagen.File(str(path))
    except Exception as exc:  # mutagen lanza varias clases según formato
        meta.error = f"mutagen: {type(exc).__name__}"
        audio = None
    if audio is not None:
        if audio.info is not None and getattr(audio.info, "length", None):
            meta.duration = float(audio.info.length)
        tags = audio.tags
        if tags is not None:
            if isinstance(tags, ID3) or hasattr(tags, "getall"):
                try:
                    meta.artist = _first(tags.get("TPE1"))
                    meta.title = _first(tags.get("TIT2"))
                    meta.album = _first(tags.get("TALB"))
                    meta.album_artist = _first(tags.get("TPE2"))
                    meta.genres = _genres(tags.get("TCON"))
                    _read_id3(tags, meta.embedded)
                except Exception as exc:
                    meta.error = f"id3: {type(exc).__name__}"
            else:
                keys = {str(k).lower(): k for k in tags.keys()}

                def g(*names: str):
                    for n in names:
                        if n.lower() in keys:
                            return tags[keys[n.lower()]]
                    return None

                meta.artist = _first(g("artist", "©ART", "Author", "WM/AlbumArtist"))
                meta.title = _first(g("title", "©nam", "Title"))
                meta.album = _first(g("album", "©alb", "WM/AlbumTitle"))
                meta.album_artist = _first(g("albumartist", "album artist", "aART", "WM/AlbumArtist"))
                meta.genres = _genres(g("genre", "©gen", "WM/Genre"))
                for name in ("syncedlyrics", "lyrics_synced"):
                    _classify_text(_first(g(name)), meta.embedded, f"TAG:{name.upper()}")
                for name in ("lyrics", "unsyncedlyrics", "©lyr", "WM/Lyrics"):
                    _classify_text(_first(g(name)), meta.embedded, f"TAG:{name.upper()}")
    # AAC ADTS y WAV pueden llevar ID3 sin que mutagen.File lo exponga
    if audio is None or audio.tags is None:
        try:
            tags = ID3(str(path))
            meta.artist = meta.artist or _first(tags.get("TPE1"))
            meta.title = meta.title or _first(tags.get("TIT2"))
            meta.album = meta.album or _first(tags.get("TALB"))
            meta.genres = meta.genres or _genres(tags.get("TCON"))
            _read_id3(tags, meta.embedded)
        except (ID3NoHeaderError, Exception):
            pass
    if not meta.duration:
        meta.duration = ffprobe_duration(path)
    if not meta.title:
        meta.title = path.stem
    return meta


def ffprobe_duration(path: Path) -> float | None:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
            capture_output=True, timeout=60, check=False,
        )
        data = json.loads(out.stdout or b"{}")
        d = float(data.get("format", {}).get("duration", 0) or 0)
        return d or None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
