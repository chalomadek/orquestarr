"""Acceso a SQLite: conexiones, migraciones, transacciones y respaldos."""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

from .config import get_config

log = logging.getLogger("orquestarr.db")

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_write_lock = threading.RLock()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return utcnow().isoformat(timespec="seconds")


def iso_in(seconds: float) -> str:
    return (utcnow() + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def loads(value: str | None, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or get_config().database_path
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.create_collation("TEXTO", collate_text)
    return conn


@lru_cache(maxsize=65536)
def _text_key(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def collate_text(a: str, b: str) -> int:
    """Orden natural en español: sin distinguir mayúsculas ni tildes (Épsilon junto a Epsilon)."""
    ka, kb = _text_key(a), _text_key(b)
    if ka != kb:
        return -1 if ka < kb else 1
    return (a > b) - (a < b)


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Transacción explícita (BEGIN IMMEDIATE) serializada dentro del proceso."""
    with _write_lock:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")


def migrate(conn: sqlite3.Connection) -> list[str]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    done: list[str] = []
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        version = f.stem
        if version in applied:
            continue
        log.info("Aplicando migración %s", version)
        sql = f.read_text(encoding="utf-8")
        with _write_lock:
            # executescript hace COMMIT implícito; envolvemos en BEGIN/COMMIT propio.
            conn.executescript("BEGIN;\n" + sql + "\nINSERT INTO schema_migrations(version, applied_at) VALUES ('"
                               + version.replace("'", "") + "', '" + now_iso() + "');\nCOMMIT;")
        done.append(version)
    return done


def init_db() -> None:
    cfg = get_config()
    cfg.ensure_dirs()
    with get_conn() as conn:
        check = conn.execute("PRAGMA quick_check").fetchone()[0]
        if check != "ok":
            log.error("SQLite quick_check devolvió: %s. Considere restaurar un respaldo.", check)
        migrate(conn)


def backup_database(keep: int = 7) -> Path:
    """Copia consistente usando la API de backup de SQLite (segura con WAL)."""
    cfg = get_config()
    cfg.backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    target = cfg.backups_dir / f"orquestarr-{stamp}.db"
    tmp = target.with_suffix(".db.tmp")
    src = connect()
    try:
        dst = sqlite3.connect(str(tmp))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    tmp.replace(target)
    backups = sorted(cfg.backups_dir.glob("orquestarr-*.db"))
    for old in backups[:-keep] if keep > 0 else []:
        try:
            old.unlink()
        except OSError:
            pass
    return target


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


def history(conn: sqlite3.Connection, category: str, event: str, message: str = "", *,
            track_id: int | None = None, job_id: int | None = None, details: Any = None,
            username: str | None = None) -> None:
    conn.execute(
        "INSERT INTO processing_history(track_id, job_id, category, event, message, details, username, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (track_id, job_id, category, event, message[:2000] if message else message,
         dumps(details) if details is not None else None, username, now_iso()),
    )
