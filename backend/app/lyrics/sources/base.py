"""Base común de las fuentes de letras: HTTP con límites y errores tipificados."""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any

import httpx

from ..lrclib import MAX_LYRICS_CHARS, USER_AGENT, Candidate
from ...i18n import T

log = logging.getLogger("orquestarr.sources")

MAX_RESPONSE_BYTES = 5_000_000


class SourceError(RuntimeError):
    """Fallo transitorio (red, 5xx, respuesta inesperada): se puede reintentar más tarde."""


class SourceBlocked(RuntimeError):
    """La fuente pide parar (429, clave rechazada, cuota agotada): se pausa sin reintentar."""

    def __init__(self, message: str, pause_seconds: int = 3600) -> None:
        super().__init__(message)
        self.pause_seconds = max(60, int(pause_seconds))


class _Limiter:
    """Espaciado mínimo entre consultas, compartido por todos los trabajos del proceso."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}

    def wait(self, key: str, per_minute: int) -> None:
        interval = 60.0 / max(1, per_minute)
        with self._lock:
            delta = time.monotonic() - self._last.get(key, 0.0)
            if delta < interval:
                time.sleep(interval - delta)
            self._last[key] = time.monotonic()


limiter = _Limiter()


def clean_lyrics(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return value[:MAX_LYRICS_CHARS] or None


def retry_after(r: httpx.Response, default: int) -> int:
    v = r.headers.get("Retry-After", "")
    return int(v) if v.isdigit() else default


class Source:
    """Interfaz de una fuente. Las subclases implementan search() y fetch()."""

    id = ""
    label = ""
    synced = True            # False: la fuente solo aporta letra sin sincronizar
    key_setting = ""         # ajuste con la clave/token, si la fuente admite una
    key_required = False
    per_minute = 20
    max_variants = 3
    fetch_top = 2            # cuántos candidatos como máximo se descargan por variante
    official = True          # API pública documentada por la propia fuente

    def __init__(self, api_key: str = "", transport: httpx.BaseTransport | None = None, timeout: float = 15.0) -> None:
        self.api_key = (api_key or "").strip()
        self._client = httpx.Client(timeout=timeout, transport=transport, follow_redirects=True,
                                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"})

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "Source":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @property
    def usable(self) -> bool:
        return bool(self.api_key) or not self.key_required

    def rate(self) -> int:
        return self.per_minute

    # --- Interfaz ---
    def search(self, artist: str, title: str, album: str | None, duration: float | None) -> list[Candidate]:
        raise NotImplementedError

    def fetch(self, c: Candidate, flags: dict) -> None:
        """Completa c.synced / c.plain. Por defecto la búsqueda ya trae la letra."""

    # --- HTTP ---
    def request(self, url: str, *, params: dict | None = None, headers: dict | None = None,
                accept_404: bool = True, kind: str = "json") -> Any:
        limiter.wait(self.id, self.rate())
        try:
            r = self._client.get(url, params={k: v for k, v in (params or {}).items() if v not in (None, "")},
                                 headers=headers)
        except httpx.HTTPError as exc:
            raise SourceError(T("source.network", error=type(exc).__name__)) from exc
        if r.status_code == 404 and accept_404:
            return None
        if r.status_code == 429:
            raise SourceBlocked(T("source.rate_limited", source=self.label, status=429), retry_after(r, 900))
        if r.status_code in (401, 403):
            raise SourceBlocked(T("source.access_denied", source=self.label, status=r.status_code), 6 * 3600)
        if r.status_code >= 500:
            raise SourceError(T("source.http", source=self.label, status=r.status_code))
        if r.status_code != 200:
            raise SourceError(T("source.http", source=self.label, status=r.status_code))
        if len(r.content) > MAX_RESPONSE_BYTES:
            raise SourceError(T("source.too_large"))
        if kind == "text":
            return r.text
        try:
            return r.json()
        except ValueError as exc:
            raise SourceError(T("source.not_json")) from exc


_TS_PREFIX = re.compile(r"^((?:\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\])+)(.*)$")


def map_lrc_lines(text: str, fn) -> str:
    """Aplica fn(texto) a cada línea; si devuelve None la línea se descarta.

    Las marcas de tiempo se conservan y las etiquetas ([ar:], [ti:]…) pasan sin cambios.
    """
    out = []
    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        m = _TS_PREFIX.match(line)
        if m:
            body = fn(m.group(2))
            if body is not None:
                out.append(m.group(1) + body)
        elif line.startswith("["):
            out.append(line)
        else:
            body = fn(line)
            if body is not None:
                out.append(body)
    return "\n".join(out).strip()
