"""Cliente LRCLIB con emparejamiento conservador.

API pública: https://lrclib.net/docs
- GET /api/get?artist_name&track_name&album_name&duration  (coincidencia exacta, ±2 s)
- GET /api/search?track_name&artist_name                     (lista de candidatos)

Toda respuesta externa se valida: tipos, longitud y contenido.
"""
from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

import httpx

from ..config import APP_NAME, APP_VERSION, get_config

log = logging.getLogger("orquestarr.lrclib")

MAX_LYRICS_CHARS = 100_000
USER_AGENT = f"{APP_NAME}/{APP_VERSION} (self-hosted; https://github.com/)"


class LrclibError(RuntimeError):
    """Error de red o de servicio: el trabajo debe reintentarse más tarde."""


@dataclass
class Candidate:
    id: int | None
    artist: str
    title: str
    album: str
    duration: float | None
    synced: str | None
    plain: str | None
    instrumental: bool
    score: float = 0.0
    breakdown: dict | None = None


@dataclass
class MatchResult:
    best: Candidate | None
    ambiguous: bool
    candidates: list[Candidate]
    reason: str


_FEAT_RE = re.compile(r"\s*[\(\[]?\s*(?:feat\.?|ft\.?|featuring|con|with)\s+[^\)\]]*[\)\]]?", re.I)
_PAREN_RE = re.compile(r"\s*[\(\[][^\)\]]*(?:remaster|version|versi[oó]n|live|en vivo|mono|stereo|edit|mix|deluxe|bonus|explicit|acoustic|ac[uú]stic)[^\)\]]*[\)\]]", re.I)
_DASH_SUFFIX_RE = re.compile(r"\s+-\s+(?:\d{4}\s+)?(?:remaster(?:ed)?|live|single version|radio edit|mono|stereo).*$", re.I)


def normalize(s: str | None, *, strip_extras: bool = True) -> str:
    s = (s or "").strip()
    if strip_extras:
        s = _PAREN_RE.sub("", s)
        s = _DASH_SUFFIX_RE.sub("", s)
        s = _FEAT_RE.sub("", s)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().replace("&", " and ").replace("’", "'")
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\b(the|el|la|los|las)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def similarity(a: str | None, b: str | None) -> float:
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    # Contención total (p. ej. "Artista" vs "Artista y Banda") cuenta, pero menos que igualdad.
    if na in nb or nb in na:
        ratio = max(ratio, 0.85 * min(len(na), len(nb)) / max(len(na), len(nb)) + 0.15)
    return ratio


def duration_score(local: float | None, remote: float | None) -> float | None:
    if not local or not remote:
        return None
    diff = abs(local - remote)
    if diff <= 2:
        return 1.0
    if diff <= 4:
        return 0.8
    if diff <= 8:
        return 0.4
    return 0.0


def score_candidate(c: Candidate, artist: str | None, title: str | None, album: str | None,
                    duration: float | None) -> Candidate:
    t = similarity(title, c.title)
    a = similarity(artist, c.artist) if artist else 0.5
    d = duration_score(duration, c.duration)
    al = similarity(album, c.album) if album and c.album else None
    if d is None:
        score = 0.55 * t + 0.45 * a
        score *= 0.9  # sin duración la confianza es menor
    else:
        score = 0.45 * t + 0.35 * a + 0.20 * d
        if d == 0.0:
            score = min(score, 0.5)  # duración muy distinta: nunca aceptar automáticamente
    if al is not None and al > 0.8:
        score = min(1.0, score + 0.03)
    if t < 0.6 or (artist and a < 0.5):
        score = min(score, 0.5)
    c.score = round(score, 4)
    c.breakdown = {"title": round(t, 3), "artist": round(a, 3),
                   "duration": d, "album": None if al is None else round(al, 3)}
    return c


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.replace("\x00", "").strip()
    if not value:
        return None
    return value[:MAX_LYRICS_CHARS]


def _parse_candidate(obj: Any) -> Candidate | None:
    if not isinstance(obj, dict):
        return None
    try:
        dur = obj.get("duration")
        dur = float(dur) if isinstance(dur, (int, float)) and 0 < dur < 36000 else None
        cid = obj.get("id")
        return Candidate(
            id=int(cid) if isinstance(cid, int) else None,
            artist=str(obj.get("artistName") or "")[:300],
            title=str(obj.get("trackName") or obj.get("name") or "")[:300],
            album=str(obj.get("albumName") or "")[:300],
            duration=dur,
            synced=_clean_text(obj.get("syncedLyrics")),
            plain=_clean_text(obj.get("plainLyrics")),
            instrumental=bool(obj.get("instrumental")),
        )
    except (TypeError, ValueError):
        return None


class RateLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self, per_minute: int) -> None:
        interval = 60.0 / max(1, per_minute)
        with self._lock:
            delta = time.monotonic() - self._last
            if delta < interval:
                time.sleep(interval - delta)
            self._last = time.monotonic()


_limiter = RateLimiter()


class LrclibClient:
    def __init__(self, base_url: str | None = None, transport: httpx.BaseTransport | None = None,
                 per_minute: int = 30, timeout: float = 15.0) -> None:
        self.base_url = (base_url or get_config().lrclib_url).rstrip("/")
        self.per_minute = per_minute
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout, transport=transport,
                                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                                    follow_redirects=False)

    def close(self) -> None:
        self._client.close()

    def _get(self, path: str, params: dict) -> Any:
        _limiter.wait(self.per_minute)
        try:
            r = self._client.get(path, params={k: v for k, v in params.items() if v not in (None, "")})
        except httpx.HTTPError as exc:
            raise LrclibError(f"error de red: {type(exc).__name__}") from exc
        if r.status_code == 404:
            return None
        if r.status_code == 429 or r.status_code >= 500:
            raise LrclibError(f"LRCLIB respondió {r.status_code}")
        if r.status_code != 200:
            log.info("LRCLIB %s devolvió %s", path, r.status_code)
            return None
        if len(r.content) > 5_000_000:
            raise LrclibError("respuesta demasiado grande")
        try:
            return r.json()
        except ValueError as exc:
            raise LrclibError("respuesta no es JSON") from exc

    def get_exact(self, artist: str, title: str, album: str | None, duration: float | None) -> Candidate | None:
        if not (artist and title and duration):
            return None
        data = self._get("/api/get", {"artist_name": artist, "track_name": title,
                                      "album_name": album or "", "duration": int(round(duration))})
        return _parse_candidate(data) if data else None

    def search(self, artist: str | None, title: str) -> list[Candidate]:
        data = self._get("/api/search", {"track_name": title, "artist_name": artist or ""})
        if not isinstance(data, list):
            return []
        out = []
        for obj in data[:50]:
            c = _parse_candidate(obj)
            if c is not None:
                out.append(c)
        return out

    def find(self, artist: str | None, title: str | None, album: str | None, duration: float | None,
             min_score: float = 0.8) -> MatchResult:
        if not title:
            return MatchResult(None, False, [], "sin título")
        candidates: list[Candidate] = []
        exact = self.get_exact(artist or "", title, album, duration) if artist else None
        if exact is not None:
            candidates.append(exact)
        if exact is None or not (exact.synced or exact.plain or exact.instrumental):
            seen = {c.id for c in candidates}
            for c in self.search(artist, title):
                if c.id not in seen:
                    candidates.append(c)
                    seen.add(c.id)
        return choose(candidates, artist, title, album, duration, min_score)


def choose(candidates: list[Candidate], artist: str | None, title: str | None, album: str | None,
           duration: float | None, min_score: float) -> MatchResult:
    usable = [score_candidate(c, artist, title, album, duration) for c in candidates
              if c.synced or c.plain or c.instrumental]
    if not usable:
        return MatchResult(None, False, [], "sin resultados")
    # Preferir sincronizada ante empate de puntuación.
    usable.sort(key=lambda c: (c.score, 1 if c.synced else 0), reverse=True)
    best = usable[0]
    if best.score < min_score:
        ambiguous = best.score >= min_score - 0.15
        return MatchResult(best if ambiguous else None, ambiguous, usable[:5],
                           f"mejor coincidencia {best.score:.2f} < {min_score:.2f}")
    # Ambigüedad: otro candidato casi igual de bueno con letra claramente distinta.
    for other in usable[1:5]:
        if best.score - other.score > 0.05 or other.score < min_score:
            continue
        a = normalize(best.plain or best.synced or "", strip_extras=False)[:2000]
        b = normalize(other.plain or other.synced or "", strip_extras=False)[:2000]
        if a and b and SequenceMatcher(None, a, b).quick_ratio() < 0.6:
            return MatchResult(best, True, usable[:5], "varias coincidencias con letras distintas")
    return MatchResult(best, False, usable[:5], "ok")
