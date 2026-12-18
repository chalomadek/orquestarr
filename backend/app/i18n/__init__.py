"""Traducción de los mensajes que genera el servidor (español e inglés).

Los mensajes se crean con ``T(clave, **datos)``, que devuelve una cadena codificada
(marca + clave + datos en JSON). Así se pueden guardar en la base de datos (Historial,
motivos de Revisión, errores de trabajos…) y traducirse cuando se muestran, en el idioma
de quien los consulta. Un middleware traduce las respuestas JSON de la API.

Los textos antiguos sin codificar se muestran tal cual.
"""
from __future__ import annotations

import contextvars
import json
import string
from functools import lru_cache
from pathlib import Path
from typing import Any

MARK = "\x1e"  # separador de registro ASCII: no aparece en etiquetas ni rutas reales
LANGS = ("es", "en")
DEFAULT_LANG = "es"

_lang: contextvars.ContextVar[str] = contextvars.ContextVar("ui_lang", default=DEFAULT_LANG)


def T(key: str, **params: Any) -> str:
    """Mensaje traducible. Los parámetros deben ser serializables en JSON."""
    if not params:
        return MARK + key
    return MARK + key + MARK + json.dumps(params, ensure_ascii=False, separators=(",", ":"), default=str)


def is_msg(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(MARK)


@lru_cache(maxsize=None)
def catalog(lang: str) -> dict[str, str]:
    return json.loads((Path(__file__).parent / f"{lang}.json").read_text(encoding="utf-8"))


def set_lang(lang: str | None) -> contextvars.Token:
    return _lang.set(lang if lang in LANGS else DEFAULT_LANG)


def get_lang() -> str:
    return _lang.get()


def pick_lang(header: str | None, setting: str | None = None, accept: str | None = None) -> str:
    """Idioma de una petición: cabecera X-UI-Lang de la web, ajuste global o Accept-Language."""
    for cand in (header, setting):
        if cand in LANGS:
            return cand
    for part in (accept or "").split(","):
        code = part.split(";")[0].strip().lower()[:2]
        if code in LANGS:
            return code
    return DEFAULT_LANG


class _Formatter(string.Formatter):
    def __init__(self, lang: str):
        self.lang = lang

    def format_field(self, value: Any, spec: str) -> str:
        out = super().format_field(value, spec)
        if self.lang == "es" and isinstance(value, float):
            out = out.replace(".", ",")
        return out


def render(value: Any, lang: str | None = None) -> Any:
    """Traduce una cadena codificada (y las anidadas en sus datos). Lo demás se devuelve igual."""
    if not is_msg(value):
        return value
    lang = lang or get_lang()
    body = value[len(MARK):]
    key, _, raw = body.partition(MARK)
    params: dict[str, Any] = {}
    if raw:
        try:
            params = json.loads(raw)
        except ValueError:
            params = {}
    params = {k: _render_param(v, lang) for k, v in params.items()}
    template = catalog(lang).get(key) or catalog(DEFAULT_LANG).get(key)
    if template is None:
        return key.split(".", 1)[-1]  # p. ej. un código de fuente sin etiqueta
    try:
        return _Formatter(lang).vformat(template, (), params)
    except (KeyError, IndexError, ValueError):
        return template


def _render_param(v: Any, lang: str) -> Any:
    if isinstance(v, list):
        return "; ".join(str(_render_param(i, lang)) for i in v)
    return render(v, lang)


def render_tree(obj: Any, lang: str | None = None) -> Any:
    """Recorre una estructura JSON traduciendo todas las cadenas codificadas."""
    lang = lang or get_lang()
    if isinstance(obj, str):
        return render(obj, lang) if obj.startswith(MARK) else obj
    if isinstance(obj, list):
        return [render_tree(i, lang) for i in obj]
    if isinstance(obj, dict):
        return {(render(k, lang) if is_msg(k) else k): render_tree(v, lang) for k, v in obj.items()}
    return obj


def plain(value: Any, lang: str = DEFAULT_LANG) -> str:
    """Texto legible para logs o la CLI."""
    return str(render(value, lang)) if is_msg(value) else str(value)


def clip(value: str | None, n: int) -> str | None:
    """Recorta texto libre; los mensajes codificados no se recortan para no romper sus datos."""
    if value is None or is_msg(value):
        return value
    return value[:n]
