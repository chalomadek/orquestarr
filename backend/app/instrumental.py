"""Detección previa de canciones instrumentales, antes de encolar la transcripción con IA.

Solo usa señales baratas (título y género). La comprobación de voz tras Demucs la hace
el worker. En ambos casos la canción va a Revisión con el motivo: nunca se omite sola.
"""
from __future__ import annotations

import re
import unicodedata

from .i18n import T


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def _has_word(text: str, word: str) -> bool:
    w = _fold(word).strip()
    if not w:
        return False
    return re.search(r"(?<![0-9a-z])" + re.escape(w) + r"(?![0-9a-z])", _fold(text)) is not None


def metadata_reason(title: str | None, genres: list[str], words: list[str], genre_list: list[str]) -> str | None:
    """Motivo (mensaje traducible) si el título o el género sugieren una canción instrumental."""
    for w in words:
        if title and _has_word(title, w):
            return T("instr.by_title", word=w)
    wanted = {_fold(g).strip() for g in genre_list if g.strip()}
    for g in genres:
        if _fold(g).strip() in wanted:
            return T("instr.by_genre", genre=g)
    return None
