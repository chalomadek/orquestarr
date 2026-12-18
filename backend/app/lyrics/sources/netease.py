"""NetEase Cloud Music (music.163.com): API no oficial y sin documentar.

Puede dejar de funcionar sin aviso y sus términos no autorizan este uso: la fuente viene
desactivada y el usuario decide activarla. No se envían cookies ni identidades ajenas.
- Búsqueda: /api/cloudsearch/pc (devuelve duración en ms).
- Letra: /api/song/lyric?id=…&lv=1 (LRC; a veces con créditos en chino al principio).
"""
from __future__ import annotations

import re

from ..lrclib import Candidate
from .base import Source, SourceError, clean_lyrics, map_lrc_lines
from ...i18n import T

BASE = "https://music.163.com/api"
_CREDIT = re.compile(r"^\s*[一-鿿]{1,8}\s*[:：]")
_FULLWIDTH = str.maketrans({"，": ", ", "。": ". ", "！": "! ", "？": "? ", "；": "; ", "：": ": ", "（": "(", "）": ")",
                            "　": " "})
_NO_LYRICS = ("纯音乐", "暂无歌词")


def clean_netease(text: str | None) -> str | None:
    text = clean_lyrics(text)
    if not text or any(m in text for m in _NO_LYRICS):
        return None

    def fn(body: str) -> str | None:
        if _CREDIT.match(body):
            return None
        body = body.translate(_FULLWIDTH)
        return re.sub(r"\s+", " ", body).strip().rstrip(",").strip()

    return map_lrc_lines(text, fn) or None


class NetEase(Source):
    id = "netease"
    label = "NetEase"
    official = False
    per_minute = 20

    def search(self, artist, title, album, duration):
        data = self.request(f"{BASE}/cloudsearch/pc", params={"s": f"{artist} {title}".strip(), "type": 1,
                                                                "limit": 10, "offset": 0})
        if data is None:
            return []
        if not isinstance(data, dict):
            raise SourceError(T("source.unexpected", source="NetEase"))
        if data.get("code") not in (200, None):
            raise SourceError(T("source.returned", source="NetEase", code=data.get("code")))
        songs = (data.get("result") or {}).get("songs") if isinstance(data.get("result"), dict) else None
        out = []
        for s in (songs or [])[:10]:
            if not isinstance(s, dict) or not isinstance(s.get("id"), int):
                continue
            artists = s.get("ar") if isinstance(s.get("ar"), list) else []
            names = ", ".join(str(a.get("name") or "") for a in artists if isinstance(a, dict))
            dt = s.get("dt")
            out.append(Candidate(
                id=None, ref=s["id"], url=f"https://music.163.com/#/song?id={s['id']}",
                artist=names[:300], title=str(s.get("name") or "")[:300],
                album=str((s.get("al") or {}).get("name") or "")[:300] if isinstance(s.get("al"), dict) else "",
                duration=dt / 1000.0 if isinstance(dt, (int, float)) and 0 < dt < 36_000_000 else None,
                synced=None, plain=None, instrumental=False, fetched=False))
        return out

    def fetch(self, c, flags):
        data = self.request(f"{BASE}/song/lyric", params={"id": int(c.ref), "lv": 1})
        if not isinstance(data, dict) or data.get("nolyric") or data.get("uncollected"):
            return
        lrc = data.get("lrc") if isinstance(data.get("lrc"), dict) else {}
        text = clean_netease(lrc.get("lyric"))
        if not text:
            return
        if re.search(r"^\[\d{1,3}:\d{2}", text, re.M):
            c.synced = text
        else:
            c.plain = text
