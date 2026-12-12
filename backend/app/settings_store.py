"""Preferencias de aplicación persistidas en la tabla settings, con validación."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Callable

from .db import dumps, loads, now_iso


@dataclass(frozen=True)
class Spec:
    default: Any
    validate: Callable[[Any], Any]
    description: str


def _int(lo: int, hi: int) -> Callable[[Any], int]:
    def v(x: Any) -> int:
        if isinstance(x, bool):
            raise ValueError("debe ser entero")
        x = int(x)
        if not lo <= x <= hi:
            raise ValueError(f"debe estar entre {lo} y {hi}")
        return x
    return v


def _float(lo: float, hi: float) -> Callable[[Any], float]:
    def v(x: Any) -> float:
        if isinstance(x, bool):
            raise ValueError("debe ser numérico")
        x = float(x)
        if not lo <= x <= hi:
            raise ValueError(f"debe estar entre {lo} y {hi}")
        return x
    return v


def _bool(x: Any) -> bool:
    if isinstance(x, bool):
        return x
    raise ValueError("debe ser verdadero o falso")


def _choice(*options: str) -> Callable[[Any], str]:
    def v(x: Any) -> str:
        if x not in options:
            raise ValueError(f"debe ser uno de: {', '.join(options)}")
        return x
    return v


def _lang(x: Any) -> str:
    x = (x or "").strip().lower()
    if x and not (x.isalpha() and 2 <= len(x) <= 3):
        raise ValueError("código ISO 639-1 (ej. es, en) o vacío para automático")
    return x


def _patterns(x: Any) -> list[str]:
    if not isinstance(x, list) or not all(isinstance(i, str) and 0 < len(i) < 100 for i in x):
        raise ValueError("lista de patrones de texto")
    if len(x) > 50:
        raise ValueError("máximo 50 patrones")
    return x


SPECS: dict[str, Spec] = {
    "scan_interval_hours": Spec(24, _int(1, 24 * 30), "Intervalo entre escaneos automáticos (horas)"),
    "scan_on_startup": Spec(False, _bool, "Escanear al iniciar el contenedor"),
    "scan_exclude_patterns": Spec(["@eaDir", "#recycle", "@Recycle", ".Trash*", "lost+found"], _patterns,
                                  "Carpetas a excluir (patrones fnmatch)"),
    "auto_process_new": Spec(True, _bool, "Encolar búsqueda de letras para canciones nuevas o modificadas"),
    "auto_align": Spec(True, _bool, "Sincronizar automáticamente letras sin timestamps"),
    "auto_transcribe": Spec(True, _bool, "Transcribir automáticamente canciones sin letra"),
    "lrclib_enabled": Spec(True, _bool, "Consultar LRCLIB"),
    "lrclib_min_score": Spec(0.80, _float(0.5, 1.0), "Puntuación mínima de coincidencia LRCLIB"),
    "lrclib_requests_per_minute": Spec(30, _int(1, 120), "Límite de consultas por minuto a LRCLIB"),
    "export_embedded_synced": Spec(False, _bool, "Exportar letras sincronizadas incrustadas a .lrc"),
    "preferred_language": Spec("", _lang, "Idioma preferido (vacío = detección automática)"),
    "whisper_model": Spec("small", _choice("tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"),
                          "Modelo Faster-Whisper"),
    "whisper_compute_type": Spec("int8", _choice("int8", "int8_float32", "float32"), "Tipo de cómputo"),
    "whisper_beam_size": Spec(3, _int(1, 10), "Beam size (mayor = más preciso y más lento)"),
    "demucs_model": Spec("htdemucs", _choice("htdemucs", "htdemucs_ft", "mdx_extra_q"), "Modelo Demucs"),
    "demucs_for_align": Spec(True, _bool, "Separar voz con Demucs antes de alinear letras conocidas"),
    "cpu_threads": Spec(3, _int(1, 16), "Hilos de CPU para IA (N100 tiene 4 núcleos)"),
    "min_free_memory_mb": Spec(2500, _int(500, 16000), "Memoria libre mínima para iniciar un trabajo de IA (MB)"),
    "max_track_minutes": Spec(15, _int(1, 120), "Duración máxima para procesar con IA (minutos)"),
    "auto_save_min_score": Spec(0.70, _float(0.0, 1.0), "Calidad mínima para guardar sin revisión"),
    "job_max_attempts": Spec(3, _int(1, 10), "Reintentos automáticos por trabajo"),
    "worker_stale_minutes": Spec(10, _int(2, 240), "Minutos sin latido antes de recuperar un trabajo"),
    "missing_retention_days": Spec(30, _int(0, 3650), "Días que se conservan canciones eliminadas"),
    "backup_interval_hours": Spec(24, _int(1, 24 * 30), "Intervalo de respaldo de SQLite (horas)"),
    "backup_keep": Spec(7, _int(1, 365), "Respaldos a conservar"),
    "session_hours": Spec(12, _int(1, 24 * 30), "Duración de la sesión (horas)"),
    "queue_paused": Spec(False, _bool, "Cola de IA en pausa"),
}

READ_ONLY_IN_FORM = {"queue_paused"}


def get_all(conn: sqlite3.Connection) -> dict[str, Any]:
    values = {k: s.default for k, s in SPECS.items()}
    for row in conn.execute("SELECT key, value FROM settings"):
        if row["key"] in SPECS:
            try:
                values[row["key"]] = SPECS[row["key"]].validate(loads(row["value"]))
            except (ValueError, TypeError):
                pass  # valor corrupto -> default
    return values


def get(conn: sqlite3.Connection, key: str) -> Any:
    spec = SPECS[key]
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is None:
        return spec.default
    try:
        return spec.validate(loads(row["value"]))
    except (ValueError, TypeError):
        return spec.default


def validate_updates(updates: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for key, value in updates.items():
        spec = SPECS.get(key)
        if spec is None:
            errors[key] = "ajuste desconocido"
            continue
        try:
            clean[key] = spec.validate(value)
        except (ValueError, TypeError) as exc:
            errors[key] = str(exc)
    if errors:
        raise SettingsError(errors)
    return clean


class SettingsError(ValueError):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def set_many(conn: sqlite3.Connection, updates: dict[str, Any]) -> dict[str, Any]:
    clean = validate_updates(updates)
    ts = now_iso()
    for key, value in clean.items():
        conn.execute(
            "INSERT INTO settings(key, value, updated_at) VALUES (?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, dumps(value), ts),
        )
    return clean
