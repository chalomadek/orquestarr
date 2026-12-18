"""Megalobiz: API pública y gratuita de letras sincronizadas.

Documentación: https://megalobiz.com/developers
- Sin clave: 30 consultas/min y 1000/día por IP. Con clave gratuita (cabecera X-API-Key):
  300/min y 20 000/día.
- Uso personal y no comercial; pide User-Agent descriptivo y enlazar a la página de la letra
  (se guarda en los detalles como source_url).
"""
from __future__ import annotations

from ..lrclib import Candidate
from .base import Source, SourceError, clean_lyrics
from ...i18n import T

BASE = "https://api.megalobiz.com/api/public/v1"


class Megalobiz(Source):
    id = "megalobiz"
    label = "Megalobiz"
    key_setting = "megalobiz_api_key"
    per_minute = 25
    max_variants = 2

    def rate(self) -> int:
        return 250 if self.api_key else 25

    def _headers(self) -> dict:
        return {"X-API-Key": self.api_key} if self.api_key else {}

    def search(self, artist, title, album, duration):
        params = {"title": title, "artist": artist, "limit": 10,
                  "duration": int(round(duration)) if duration else None}
        data = self.request(f"{BASE}/search", params=params, headers=self._headers())
        if data is None:
            return []
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise SourceError(T("source.unexpected", source="Megalobiz"))
        out = []
        for r in data["results"][:20]:
            if not isinstance(r, dict) or not isinstance(r.get("id"), int):
                continue
            dur = r.get("duration")
            out.append(Candidate(
                id=None, ref=r["id"], url=str(r.get("url") or "")[:300] or None,
                artist=str(r.get("artist") or "")[:300], title=str(r.get("title") or "")[:300], album="",
                duration=float(dur) if isinstance(dur, (int, float)) and 0 < dur < 36000 else None,
                synced=None, plain=None, instrumental=False, fetched=False))
        return out

    def fetch(self, c, flags):
        data = self.request(f"{BASE}/lrc/{int(c.ref)}", headers=self._headers())
        if isinstance(data, dict):
            c.synced = clean_lyrics(data.get("lrc"))
