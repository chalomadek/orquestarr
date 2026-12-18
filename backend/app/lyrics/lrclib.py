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
from ..i18n import T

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
    ref: Any = None          # identificador propio de la fuente (para pedir la letra después)
    url: str | None = None   # página pública de la letra en la fuente, si la hay
    fetched: bool = True     # False: la búsqueda solo trajo metadatos; falta pedir la letra


@dataclass
class MatchResult:
    best: Candidate | None
    ambiguous: bool
    candidates: list[Candidate]
    reason: str


_FEAT_RE = re.compile(r"\s*[\(\[]?\s*(?:feat\.?|ft\.?|featuring|con|with)\s+[^\)\]]*[\)\]]?", re.I)
_PAREN_RE = re.compile(r"\s*[\(\[][^\)\]]*(?:remaster|version|versi[oó]n|live|en vivo|mono|stereo|edit|mix|deluxe|bonus|explicit|acoustic|ac[uú]stic)[^\)\]]*[\)\]]", re.I)
_DASH_SUFFIX_RE = re.compile(r"\s+-\s+(?:\d{4}\s+)?(?:remaster(?:ed)?|live|single version|radio edit|mono|stereo).*$", re.I)


_FEAT_TITLE_RE = re.compile(r"\s*[\(\[]\s*(?:feat\.?|ft\.?|featuring)\s+[^\)\]]*[\)\]]|\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.I)
_ARTIST_SPLIT_RE = re.compile(r"\s*(?:,|;|/|&|\s(?:feat\.?|ft\.?|featuring|x)\s)\s*", re.I)


def clean_title(title: str | None) -> str:
    """Título sin añadidos de edición (remaster, live, feat…), conservando mayúsculas y acentos."""
    t = (title or "").strip()
    t = _PAREN_RE.sub("", t)
    t = _DASH_SUFFIX_RE.sub("", t)
    t = _FEAT_TITLE_RE.sub("", t)
    return re.sub(r"\s+", " ", t).strip() or (title or "").strip()


def main_artist(artist: str | None) -> str:
    """Primer artista de una lista ("A & B", "A feat. B", "A, B")."""
    a = (artist or "").strip()
    first = _ARTIST_SPLIT_RE.split(a, maxsplit=1)[0].strip()
    return first or a


def query_variants(artist: str | None, title: str | None, limit: int = 3) -> list[tuple[str, str]]:
    """Combinaciones artista/título a probar, de la más literal a la más limpia, sin repetir."""
    a, t = (artist or "").strip(), (title or "").strip()
    out: list[tuple[str, str]] = []
    for va, vt in ((a, t), (a, clean_title(t)), (main_artist(a), clean_title(t))):
        key = (normalize(va, strip_extras=False), normalize(vt, strip_extras=False))
        if vt and key not in {(normalize(x, strip_extras=False), normalize(y, strip_extras=False)) for x, y in out}:
            out.append((va, vt))
    return out[:limit]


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
            raise LrclibError(T("source.network", error=type(exc).__name__)) from exc
        if r.status_code == 404:
            return None
        if r.status_code == 429 or r.status_code >= 500:
            raise LrclibError(T("source.http", source="LRCLIB", status=r.status_code))
        if r.status_code != 200:
            log.info("LRCLIB %s devolvió %s", path, r.status_code)
            return None
        if len(r.content) > 5_000_000:
            raise LrclibError(T("source.too_large"))
        try:
            return r.json()
        except ValueError as exc:
            raise LrclibError(T("source.not_json")) from exc

    def post(self, path: str, body: dict | None = None, headers: dict | None = None) -> httpx.Response:
        """POST sin interpretar la respuesta (la publicación necesita el código y Retry-After)."""
        _limiter.wait(self.per_minute)
        try:
            return self._client.post(path, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise LrclibError(T("source.network", error=type(exc).__name__)) from exc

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
        """Busca con varias combinaciones de artista y título hasta dar con una coincidencia clara.

        La puntuación siempre se calcula contra las etiquetas originales; las variantes
        (título sin «remaster», «feat.», «live»…; solo el artista principal) solo amplían
        la búsqueda.
        """
        if not title:
            return MatchResult(None, False, [], T("match.no_title"))
        candidates: list[Candidate] = []
        seen: set = set()

        def add(cs: list[Candidate]) -> None:
            for c in cs:
                key = c.id if c.id is not None else (c.artist, c.title, c.duration)
                if key not in seen:
                    seen.add(key)
                    candidates.append(c)

        def settled() -> MatchResult | None:
            res = choose(list(candidates), artist, title, album, duration, min_score)
            best = res.best
            if best is not None and not res.ambiguous and best.score >= min_score and (best.synced or best.instrumental):
                return res
            return None

        variants = query_variants(artist, title)
        for i, (va, vt) in enumerate(variants):
            if va and duration:
                exact = self.get_exact(va, vt, album, duration)
                if exact is not None:
                    add([exact])
                    if (res := settled()) is not None:
                        return res
            add(self.search(va or None, vt))
            if (res := settled()) is not None:
                return res
        # Último intento: texto libre (útil cuando el artista está mal etiquetado o separado).
        if variants:
            va, vt = variants[-1]
            add(self.search_text(f"{va} {vt}".strip()))
        return choose(candidates, artist, title, album, duration, min_score)

    def search_text(self, q: str) -> list[Candidate]:
        data = self._get("/api/search", {"q": q})
        if not isinstance(data, list):
            return []
        return [c for c in (_parse_candidate(o) for o in data[:50]) if c is not None]


def choose(candidates: list[Candidate], artist: str | None, title: str | None, album: str | None,
           duration: float | None, min_score: float) -> MatchResult:
    usable = [score_candidate(c, artist, title, album, duration) for c in candidates
              if c.synced or c.plain or c.instrumental]
    if not usable:
        return MatchResult(None, False, [], T("match.no_results"))
    # Preferir sincronizada ante empate de puntuación.
    usable.sort(key=lambda c: (c.score, 1 if c.synced else 0), reverse=True)
    best = usable[0]
    if best.score < min_score:
        ambiguous = best.score >= min_score - 0.15
        return MatchResult(best if ambiguous else None, ambiguous, usable[:5],
                           T("match.below_min", score=float(best.score), min=float(min_score)))
    # Ambigüedad: otro candidato casi igual de bueno con letra claramente distinta.
    for other in usable[1:5]:
        if best.score - other.score > 0.05 or other.score < min_score:
            continue
        a = normalize(best.plain or best.synced or "", strip_extras=False)[:2000]
        b = normalize(other.plain or other.synced or "", strip_extras=False)[:2000]
        if a and b and SequenceMatcher(None, a, b).quick_ratio() < 0.6:
            return MatchResult(best, True, usable[:5], T("match.several"))
    return MatchResult(best, False, usable[:5], "ok")
