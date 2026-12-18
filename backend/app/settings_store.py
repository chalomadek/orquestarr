"""Preferencias de aplicación persistidas en la tabla settings, con validación."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Callable

from . import schedule
from .db import dumps, loads, now_iso
from .i18n import T, is_msg, plain


@dataclass(frozen=True)
class Spec:
    default: Any
    validate: Callable[[Any], Any]
    description: str


def _int(lo: int, hi: int) -> Callable[[Any], int]:
    def v(x: Any) -> int:
        if isinstance(x, bool):
            raise ValueError(T("val.int"))
        x = int(x)
        if not lo <= x <= hi:
            raise ValueError(T("val.range", lo=lo, hi=hi))
        return x
    return v


def _float(lo: float, hi: float) -> Callable[[Any], float]:
    def v(x: Any) -> float:
        if isinstance(x, bool):
            raise ValueError(T("val.number"))
        x = float(x)
        if not lo <= x <= hi:
            raise ValueError(T("val.range", lo=lo, hi=hi))
        return x
    return v


def _bool(x: Any) -> bool:
    if isinstance(x, bool):
        return x
    raise ValueError(T("val.bool"))


def _choice(*options: str) -> Callable[[Any], str]:
    def v(x: Any) -> str:
        if x not in options:
            raise ValueError(T("val.choice", options=", ".join(options)))
        return x
    return v


def _lang(x: Any) -> str:
    x = (x or "").strip().lower()
    if x and not (x.isalpha() and 2 <= len(x) <= 3):
        raise ValueError(T("val.lang"))
    return x


def _patterns(x: Any) -> list[str]:
    if not isinstance(x, list) or not all(isinstance(i, str) and 0 < len(i) < 100 for i in x):
        raise ValueError(T("val.patterns"))
    if len(x) > 50:
        raise ValueError(T("val.max_patterns", n=50))
    return x



def _language_rules(x: Any) -> list[dict]:
    if not isinstance(x, list) or len(x) > 500:
        raise ValueError(T("val.rules", n=500))
    out = []
    for i, r in enumerate(x, 1):
        if not isinstance(r, dict) or r.get("type") not in ("artist", "folder"):
            raise ValueError(T("val.rule_type", i=i))
        value = r.get("value")
        if not isinstance(value, str) or not value.strip() or len(value) > 300:
            raise ValueError(T("val.rule_value", i=i))
        lang = _lang(r.get("language"))
        if not lang:
            raise ValueError(T("val.rule_lang", i=i))
        value = value.strip()
        if r["type"] == "folder":
            value = value.replace("\\", "/").strip("/")
            if not value or ".." in value.split("/"):
                raise ValueError(T("val.rule_folder", i=i))
        out.append({"type": r["type"], "value": value, "language": lang})
    return out


def _url(x: Any) -> str:
    x = (x or "").strip().rstrip("/")
    if x and not (x.startswith("http://") or x.startswith("https://")) or len(x) > 300 or any(c.isspace() for c in x):
        raise ValueError(T("val.url"))
    return x


def _text(maxlen: int) -> Callable[[Any], str]:
    def v(x: Any) -> str:
        if x is None:
            return ""
        if not isinstance(x, str) or len(x) > maxlen:
            raise ValueError(T("val.text", n=maxlen))
        return x.strip()
    return v


def _prefixes(x: Any) -> list[str]:
    """Rutas absolutas de la biblioteca tal como las ve otra aplicación (p. ej. Lidarr)."""
    if not isinstance(x, list) or len(x) > 10:
        raise ValueError(T("val.prefixes", n=10))
    out = []
    for i, p in enumerate(x, 1):
        if not isinstance(p, str):
            raise ValueError(T("val.prefix", i=i))
        p = p.strip().replace("\\", "/").rstrip("/")
        if not p:
            continue
        if not p.startswith("/") or len(p) > 300 or ".." in p.split("/") or "\x00" in p:
            raise ValueError(T("val.prefix", i=i))
        if p not in out:
            out.append(p)
    return out


EXTRA_SOURCE_IDS = ("megalobiz", "netease", "musixmatch")  # orden por defecto; ver lyrics/sources


def _sources(x: Any) -> list[dict]:
    """Orden y activación de las fuentes que se consultan después de LRCLIB."""
    if not isinstance(x, list) or len(x) > 20:
        raise ValueError(T("val.sources"))
    out, seen = [], set()
    for i, r in enumerate(x, 1):
        if not isinstance(r, dict) or r.get("id") not in EXTRA_SOURCE_IDS:
            raise ValueError(T("val.source_unknown", i=i))
        if r["id"] in seen:
            raise ValueError(T("val.source_repeated", i=i))
        if not isinstance(r.get("enabled"), bool):
            raise ValueError(T("val.source_enabled", i=i))
        seen.add(r["id"])
        out.append({"id": r["id"], "enabled": r["enabled"]})
    out += [{"id": sid, "enabled": False} for sid in EXTRA_SOURCE_IDS if sid not in seen]
    return out


SPECS: dict[str, Spec] = {
    "scan_interval_hours": Spec(24, _int(1, 24 * 30), "Intervalo entre escaneos automáticos (horas)"),
    "scan_on_startup": Spec(False, _bool, "Escanear al iniciar el contenedor"),
    "scan_exclude_patterns": Spec(["@eaDir", "#recycle", "@Recycle", ".Trash*", "lost+found"], _patterns,
                                  "Carpetas a excluir (patrones fnmatch)"),
    "auto_process_new": Spec(True, _bool, "Encolar búsqueda de letras para canciones nuevas o modificadas"),
    "auto_align": Spec(True, _bool, "Sincronizar automáticamente letras sin timestamps"),
    "auto_transcribe": Spec(True, _bool, "Transcribir automáticamente canciones sin letra"),
    "lrclib_enabled": Spec(True, _bool, "Consultar LRCLIB"),
    "lrclib_min_score": Spec(0.80, _float(0.5, 1.0), "Puntuación mínima de coincidencia (todas las fuentes)"),
    "lrclib_requests_per_minute": Spec(30, _int(1, 120), "Límite de consultas por minuto a LRCLIB"),
    "read_txt_sidecar": Spec(True, _bool, "Usar como letra el .txt con el mismo nombre que la canción"),
    "lyrics_sources": Spec([{"id": sid, "enabled": False} for sid in EXTRA_SOURCE_IDS], _sources,
                           "Fuentes adicionales (después de LRCLIB), en orden"),
    "megalobiz_api_key": Spec("", _text(200), "Clave de la API de Megalobiz (opcional, sube los límites)"),
    "musixmatch_api_key": Spec("", _text(200), "Clave de la API oficial de Musixmatch"),
    "lrclib_publish_enabled": Spec(False, _bool, "Publicar en LRCLIB las letras que genera Orquestarr"),
    "lrclib_publish_auto": Spec(False, _bool, "Publicar automáticamente al guardarlas (si no, solo con el botón)"),
    "lrclib_publish_min_score": Spec(0.85, _float(0.5, 1.0),
                                     "Calidad mínima de las guardadas sin revisión para publicarlas"),
    "embed_lyrics_enabled": Spec(False, _bool, "Escribir también la letra dentro del archivo de audio"),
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
    "instrumental_detection": Spec(True, _bool, "Detectar canciones instrumentales antes de transcribir"),
    "instrumental_title_words": Spec(["instrumental", "karaoke", "inst.", "off vocal", "backing track"], _patterns,
                                     "Palabras del título que indican una canción instrumental"),
    "instrumental_genres": Spec(["Instrumental", "Classical", "Ambient"], _patterns,
                                "Géneros que indican una canción instrumental"),
    "auto_save_min_score": Spec(0.70, _float(0.0, 1.0), "Calidad mínima para guardar sin revisión"),
    "job_max_attempts": Spec(3, _int(1, 10), "Reintentos automáticos por trabajo"),
    "worker_stale_minutes": Spec(10, _int(2, 240), "Minutos sin latido antes de recuperar un trabajo"),
    "missing_retention_days": Spec(30, _int(0, 3650), "Días que se conservan canciones eliminadas"),
    "backup_interval_hours": Spec(24, _int(1, 24 * 30), "Intervalo de respaldo de SQLite (horas)"),
    "backup_keep": Spec(7, _int(1, 365), "Respaldos a conservar"),
    "ui_language": Spec("auto", _choice("auto", "es", "en"), "Idioma de la interfaz"),
    "session_hours": Spec(12, _int(1, 24 * 30), "Duración de la sesión (horas)"),
    "queue_paused": Spec(False, _bool, "Cola de IA en pausa"),
    "ai_schedule": Spec({"enabled": False, "windows": [{"days": [0, 1, 2, 3, 4, 5, 6], "start": "01:00", "end": "08:00"}]},
                        schedule.validate, "Horario de la IA (transcribir y sincronizar)"),
    "ai_schedule_manual_bypass": Spec(True, _bool,
                                      "Los reprocesos manuales de una sola canción ignoran el horario"),
    "scan_schedule": Spec({"enabled": False, "windows": [{"days": [0, 1, 2, 3, 4, 5, 6], "start": "01:00", "end": "08:00"}]},
                          schedule.validate, "Horario de los escaneos automáticos"),
    "language_rules": Spec([], _language_rules, "Idioma por artista o carpeta"),
    "import_hook_enabled": Spec(False, _bool, "Recibir avisos de importación (Lidarr u otras herramientas)"),
    "import_path_prefixes": Spec([], _prefixes, "Ruta de la biblioteca en la otra aplicación"),
    "media_server_type": Spec("none", _choice("none", "navidrome", "jellyfin", "plex"),
                              "Servidor multimedia a avisar al terminar la cola"),
    "media_server_url": Spec("", _url, "URL del servidor multimedia"),
    "media_server_user": Spec("", _text(100), "Usuario administrador (solo Navidrome)"),
    "media_server_secret": Spec("", _text(500), "Contraseña (Navidrome) o token/clave API (Jellyfin, Plex)"),
}

READ_ONLY_IN_FORM = {"queue_paused"}
SECRET_KEYS = {"media_server_secret", "megalobiz_api_key", "musixmatch_api_key"}
SECRET_MASK = "••••••••"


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
            errors[key] = T("val.unknown_setting")
            continue
        try:
            clean[key] = spec.validate(value)
        except (ValueError, TypeError) as exc:
            errors[key] = str(exc) if is_msg(str(exc)) else T("val.invalid")
    if errors:
        raise SettingsError(errors)
    return clean


class SettingsError(ValueError):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {plain(v)}" for k, v in errors.items()))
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
