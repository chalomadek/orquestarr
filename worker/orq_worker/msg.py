"""Mensajes traducibles para el backend (mismo formato que backend/app/i18n).

El worker no traduce: envía la clave y los datos, y el backend los muestra en el idioma
de quien consulta. Las claves están en backend/app/i18n/{es,en}.json.
"""
from __future__ import annotations

import json
from typing import Any

MARK = "\x1e"


def T(key: str, **params: Any) -> str:
    if not params:
        return MARK + key
    return MARK + key + MARK + json.dumps(params, ensure_ascii=False, separators=(",", ":"), default=str)
