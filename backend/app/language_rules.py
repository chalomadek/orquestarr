"""Idioma forzado por artista o por carpeta (reglas en el ajuste language_rules).

Prioridad: regla de artista (coincidencia exacta, sin distinguir mayúsculas, con el
artista o el artista del álbum) > regla de carpeta más específica (prefijo de la ruta
relativa) > ninguna (el worker usa el idioma preferido global o la detección automática).
"""
from __future__ import annotations

from typing import Any


def language_for(rules: list[dict], track: dict[str, Any]) -> str | None:
    names = {(track.get(k) or "").strip().casefold() for k in ("artist", "album_artist")} - {""}
    for r in rules:
        if r["type"] == "artist" and r["value"].casefold() in names:
            return r["language"]
    path = (track.get("path") or "").casefold()
    best: tuple[int, str] | None = None
    for r in rules:
        if r["type"] != "folder":
            continue
        prefix = r["value"].casefold().strip("/") + "/"
        if path.startswith(prefix) and (best is None or len(prefix) > best[0]):
            best = (len(prefix), r["language"])
    return best[1] if best else None
