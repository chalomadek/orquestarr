"""Autenticación: contraseñas (scrypt), sesiones, CSRF, fuerza bruta, tokens."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import sqlite3
from pathlib import Path

from .config import get_config
from .db import iso_in, now_iso, parse_iso, utcnow

SESSION_COOKIE = "orq_session"
CSRF_HEADER = "x-csrf-token"

# scrypt: N=2^15, r=8, p=1 (~32 MiB, ~50-100 ms en un N100)
_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
MAX_FAILURES = 5
FAILURE_WINDOW_S = 15 * 60
LOCK_S = 15 * 60


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, maxmem=64 * 1024 * 1024, **_SCRYPT)
    return "scrypt${n}${r}${p}${salt}${dk}".format(
        **_SCRYPT, salt=base64.b64encode(salt).decode(), dk=base64.b64encode(dk).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(expected),
                            maxmem=64 * 1024 * 1024)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, expected)


# Hash ficticio para igualar tiempos cuando el usuario no existe.
_DUMMY_HASH: str | None = None


def dummy_verify(password: str) -> None:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
    verify_password(password, _DUMMY_HASH)


def validate_new_password(password: str, username: str = "") -> list[str]:
    errors = []
    if len(password) < 10:
        errors.append("la contraseña debe tener al menos 10 caracteres")
    if len(password) > 256:
        errors.append("la contraseña es demasiado larga")
    if username and username.lower() in password.lower():
        errors.append("la contraseña no debe contener el nombre de usuario")
    if len(set(password)) < 5:
        errors.append("la contraseña es demasiado simple")
    return errors


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(conn: sqlite3.Connection, user_id: int, hours: int, ip: str | None, ua: str | None) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    ts = now_iso()
    conn.execute(
        "INSERT INTO sessions(id_hash, user_id, csrf_token, created_at, expires_at, last_seen_at, ip, user_agent)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (token_hash(token), user_id, csrf, ts, iso_in(hours * 3600), ts, (ip or "")[:64], (ua or "")[:300]))
    return token, csrf


def get_session(conn: sqlite3.Connection, token: str | None) -> dict | None:
    if not token or len(token) > 200:
        return None
    row = conn.execute(
        "SELECT s.*, u.username FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.id_hash=?",
        (token_hash(token),)).fetchone()
    if row is None:
        return None
    exp = parse_iso(row["expires_at"])
    if exp is None or exp < utcnow():
        conn.execute("DELETE FROM sessions WHERE id_hash=?", (row["id_hash"],))
        return None
    return dict(row)


def touch_session(conn: sqlite3.Connection, id_hash: str) -> None:
    conn.execute("UPDATE sessions SET last_seen_at=? WHERE id_hash=?", (now_iso(), id_hash))


def delete_session(conn: sqlite3.Connection, token: str) -> None:
    conn.execute("DELETE FROM sessions WHERE id_hash=?", (token_hash(token),))


def cleanup_sessions(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now_iso(),))


# --- Fuerza bruta -------------------------------------------------------------

def is_locked(conn: sqlite3.Connection, keys: list[str]) -> int:
    """Segundos restantes de bloqueo (0 si no hay)."""
    remaining = 0
    now = utcnow()
    for key in keys:
        row = conn.execute("SELECT locked_until FROM auth_failures WHERE key=?", (key,)).fetchone()
        if row and row["locked_until"]:
            until = parse_iso(row["locked_until"])
            if until and until > now:
                remaining = max(remaining, int((until - now).total_seconds()) + 1)
    return remaining


def register_failure(conn: sqlite3.Connection, keys: list[str]) -> None:
    now = utcnow()
    for key in keys:
        row = conn.execute("SELECT * FROM auth_failures WHERE key=?", (key,)).fetchone()
        if row is None or (parse_iso(row["window_start"]) and
                           (now - parse_iso(row["window_start"])).total_seconds() > FAILURE_WINDOW_S):
            conn.execute("INSERT INTO auth_failures(key, failures, window_start, locked_until) VALUES (?,?,?,NULL)"
                         " ON CONFLICT(key) DO UPDATE SET failures=1, window_start=excluded.window_start,"
                         " locked_until=NULL", (key, 1, now_iso()))
            continue
        failures = row["failures"] + 1
        locked = None
        if failures >= MAX_FAILURES:
            # Bloqueo progresivo: 15 min, 30 min, 60 min... (máx. 24 h)
            factor = 2 ** min(6, failures - MAX_FAILURES)
            locked = iso_in(min(LOCK_S * factor, 86400))
        conn.execute("UPDATE auth_failures SET failures=?, locked_until=? WHERE key=?", (failures, locked, key))


def clear_failures(conn: sqlite3.Connection, keys: list[str]) -> None:
    for key in keys:
        conn.execute("DELETE FROM auth_failures WHERE key=?", (key,))


# --- Tokens en /data/config ---------------------------------------------------

def _write_secret(path: Path, value: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, value.encode())
    finally:
        os.close(fd)
    os.chmod(tmp, mode)
    tmp.replace(path)


def ensure_internal_token() -> str:
    """Token compartido backend<->worker, almacenado en /data/config (no en el código)."""
    cfg = get_config()
    env = os.environ.get("ORQ_INTERNAL_TOKEN")
    if env:
        return env
    p = cfg.internal_token_path
    if p.exists():
        value = p.read_text().strip()
        if len(value) >= 32:
            return value
    value = secrets.token_urlsafe(48)
    _write_secret(p, value, 0o640)
    return value


def ensure_setup_token(conn: sqlite3.Connection) -> str | None:
    """Si no hay usuarios, genera un token de configuración inicial de un solo uso."""
    cfg = get_config()
    has_user = conn.execute("SELECT 1 FROM users LIMIT 1").fetchone()
    p = cfg.setup_token_path
    if has_user:
        if p.exists():
            p.unlink()
        return None
    if p.exists():
        value = p.read_text().strip()
        if len(value) >= 16:
            return value
    value = secrets.token_hex(12)
    _write_secret(p, value, 0o600)
    return value


def check_setup_token(candidate: str) -> bool:
    p = get_config().setup_token_path
    if not p.exists() or not candidate:
        return False
    return hmac.compare_digest(p.read_text().strip().encode(), candidate.strip().encode())


def consume_setup_token() -> None:
    p = get_config().setup_token_path
    if p.exists():
        p.unlink()
