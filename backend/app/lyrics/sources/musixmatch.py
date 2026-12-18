"""Musixmatch: solo con clave de la API oficial (https://docs.musixmatch.com).

- matcher.track.get localiza la canción (título, artista, duración).
- track.subtitle.get entrega la letra sincronizada: según la documentación requiere un
  plan de pago. Si la clave no lo permite, se marca durante 24 h y solo se pide la letra.
- track.lyrics.get entrega la letra sin sincronizar. En el plan gratuito viene recortada
  («NOT for Commercial use»): esa letra parcial se descarta.

Musixmatch responde HTTP 200 y pone el resultado real en message.header.status_code.
No se usa el modo no oficial (token de su aplicación de escritorio).
"""
from __future__ import annotations

from typing import Any

from ..lrclib import Candidate
from .base import Source, SourceBlocked, SourceError, clean_lyrics
from ...i18n import T

BASE = "https://api.musixmatch.com/ws/1.1"
NO_SUBTITLES_FLAG = "no_subtitles"


class Musixmatch(Source):
    id = "musixmatch"
    label = "Musixmatch"
    key_setting = "musixmatch_api_key"
    key_required = True
    per_minute = 30
    max_variants = 2
    fetch_top = 1

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self.flags_to_set: dict[str, str] = {}

    def _call(self, method: str, params: dict) -> Any:
        data = self.request(f"{BASE}/{method}", params={**params, "apikey": self.api_key})
        if not isinstance(data, dict) or not isinstance(data.get("message"), dict):
            raise SourceError(T("source.unexpected", source="Musixmatch"))
        header = data["message"].get("header") or {}
        code = header.get("status_code")
        if code == 200:
            body = data["message"].get("body")
            return body if isinstance(body, dict) else None
        if code == 404:
            return None
        if code == 401:
            raise SourceBlocked(T("source.key_rejected", source="Musixmatch", status=401), 12 * 3600)
        if code == 402:
            raise SourceBlocked(T("source.quota", source="Musixmatch", status=402), 6 * 3600)
        if code == 403:
            return {"_forbidden": True}
        if code == 429:
            raise SourceBlocked(T("source.rate_limited", source="Musixmatch", status=429), 900)
        raise SourceError(T("source.returned", source="Musixmatch", code=code))

    def search(self, artist, title, album, duration):
        body = self._call("matcher.track.get", {"q_track": title, "q_artist": artist})
        t = (body or {}).get("track") if isinstance(body, dict) else None
        if not isinstance(t, dict) or not isinstance(t.get("track_id"), int) or body.get("_forbidden"):
            return []
        length = t.get("track_length")
        return [Candidate(
            id=None, ref=(t["track_id"], bool(t.get("has_subtitles")), bool(t.get("has_lyrics"))),
            url=str(t.get("track_share_url") or "")[:300] or None,
            artist=str(t.get("artist_name") or "")[:300], title=str(t.get("track_name") or "")[:300],
            album=str(t.get("album_name") or "")[:300],
            duration=float(length) if isinstance(length, (int, float)) and 0 < length < 36000 else None,
            synced=None, plain=None, instrumental=bool(t.get("instrumental")) and not t.get("has_lyrics"),
            fetched=False)]

    def fetch(self, c, flags):
        track_id, has_subs, has_lyrics = c.ref
        if has_subs and NO_SUBTITLES_FLAG not in flags:
            body = self._call("track.subtitle.get", {"track_id": track_id, "subtitle_format": "lrc"})
            if isinstance(body, dict) and body.get("_forbidden"):
                self.flags_to_set[NO_SUBTITLES_FLAG] = T("source.no_subtitles")
            elif isinstance(body, dict):
                c.synced = clean_lyrics((body.get("subtitle") or {}).get("subtitle_body"))
                if c.synced:
                    return
        if has_lyrics:
            body = self._call("track.lyrics.get", {"track_id": track_id})
            text = clean_lyrics((body or {}).get("lyrics", {}).get("lyrics_body")) if isinstance(body, dict) else None
            if text and "NOT for Commercial use" not in text and "*******" not in text:
                c.plain = text
