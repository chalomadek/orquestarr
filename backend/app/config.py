"""Configuración de proceso (variables de entorno).

Las rutas del host se gestionan en .env / docker-compose; dentro del contenedor
siempre se usan /music y /data. Aquí solo se leen las rutas internas, que pueden
sobrescribirse para pruebas.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "Orquestarr"
APP_VERSION = "0.6.0"


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "si", "sí"}


@dataclass
class Config:
    music_root: Path = field(default_factory=lambda: Path(os.environ.get("ORQ_MUSIC_ROOT", "/music")))
    data_root: Path = field(default_factory=lambda: Path(os.environ.get("ORQ_DATA_ROOT", "/data")))
    # "auto" -> Secure si la petición llega por HTTPS (X-Forwarded-Proto desde NPM)
    cookie_secure: str = field(default_factory=lambda: os.environ.get("ORQ_COOKIE_SECURE", "auto").lower())
    internal_port: int = field(default_factory=lambda: int(os.environ.get("ORQ_INTERNAL_PORT", "8090")))
    public_port: int = field(default_factory=lambda: int(os.environ.get("ORQ_PORT", "8080")))
    frontend_dir: Path = field(default_factory=lambda: Path(os.environ.get("ORQ_FRONTEND_DIR", "/app/frontend")))
    lrclib_url: str = field(default_factory=lambda: os.environ.get("ORQ_LRCLIB_URL", "https://lrclib.net"))
    disable_background: bool = field(default_factory=lambda: _bool(os.environ.get("ORQ_DISABLE_BACKGROUND"), False))
    log_level: str = field(default_factory=lambda: os.environ.get("ORQ_LOG_LEVEL", "INFO").upper())

    @property
    def config_dir(self) -> Path:
        return self.data_root / "config"

    @property
    def database_dir(self) -> Path:
        return self.data_root / "database"

    @property
    def database_path(self) -> Path:
        return self.database_dir / "orquestarr.db"

    @property
    def backups_dir(self) -> Path:
        return self.data_root / "backups"

    @property
    def models_dir(self) -> Path:
        return self.data_root / "models"

    @property
    def temp_dir(self) -> Path:
        return self.data_root / "temp"

    @property
    def logs_dir(self) -> Path:
        return self.data_root / "logs"

    @property
    def internal_token_path(self) -> Path:
        return self.config_dir / "internal.token"

    @property
    def setup_token_path(self) -> Path:
        return self.config_dir / "setup.token"

    def ensure_dirs(self) -> None:
        for d in (self.config_dir, self.database_dir, self.backups_dir, self.models_dir,
                  self.temp_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)


_config: Config | None = None


def get_config() -> Config:
    global _config
    if _config is None:
        _config = Config()
    return _config


def reset_config(cfg: Config | None = None) -> Config:
    """Usado en pruebas."""
    global _config
    _config = cfg or Config()
    return _config
