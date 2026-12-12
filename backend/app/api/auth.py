from __future__ import annotations

import re
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import security, settings_store
from ..config import get_config
from ..db import history, now_iso, transaction
from .deps import client_ip, current_user, get_db

router = APIRouter(prefix="/api/auth", tags=["auth"])

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")


class SetupIn(BaseModel):
    setup_token: str = Field(min_length=8, max_length=200)
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=1, max_length=256)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


def _cookie_secure(request: Request) -> bool:
    mode = get_config().cookie_secure
    if mode in ("true", "1", "yes"):
        return True
    if mode in ("false", "0", "no"):
        return False
    return request.url.scheme == "https"


def _set_cookie(response: Response, request: Request, token: str, hours: int) -> None:
    response.set_cookie(security.SESSION_COOKIE, token, max_age=hours * 3600, httponly=True,
                        secure=_cookie_secure(request), samesite="lax", path="/")


@router.get("/status")
def status(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    has_user = conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None
    session = security.get_session(conn, request.cookies.get(security.SESSION_COOKIE))
    return {"setup_required": not has_user, "authenticated": session is not None,
            "username": session["username"] if session else None,
            "csrf_token": session["csrf_token"] if session else None}


@router.post("/setup")
def setup(body: SetupIn, request: Request, response: Response, conn: sqlite3.Connection = Depends(get_db)):
    ip = client_ip(request)
    keys = [f"ip:{ip}", "setup"]
    with transaction(conn):
        if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise HTTPException(409, "la configuración inicial ya se realizó")
        wait = security.is_locked(conn, keys)
        if wait:
            raise HTTPException(429, f"demasiados intentos; espere {wait} s")
        token_ok = security.check_setup_token(body.setup_token)
        if not token_ok:
            security.register_failure(conn, keys)
            history(conn, "auth", "setup_failed", f"Token de configuración inválido desde {ip}")
    if not token_ok:
        # Fuera de la transacción: el registro del fallo debe confirmarse.
        raise HTTPException(403, "token de configuración inválido")
    with transaction(conn):
        if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise HTTPException(409, "la configuración inicial ya se realizó")
        if not USERNAME_RE.match(body.username):
            raise HTTPException(422, "usuario: 3-32 caracteres (letras, números, . _ -)")
        errors = security.validate_new_password(body.password, body.username)
        if errors:
            raise HTTPException(422, "; ".join(errors))
        cur = conn.execute("INSERT INTO users(username, password_hash, created_at, password_changed_at) VALUES (?,?,?,?)",
                           (body.username, security.hash_password(body.password), now_iso(), now_iso()))
        hours = settings_store.get(conn, "session_hours")
        token, csrf = security.create_session(conn, cur.lastrowid, hours, ip, request.headers.get("user-agent"))
        security.clear_failures(conn, keys)
        history(conn, "auth", "admin_created", f"Administrador '{body.username}' creado", username=body.username)
    security.consume_setup_token()
    _set_cookie(response, request, token, hours)
    return {"ok": True, "username": body.username, "csrf_token": csrf}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, conn: sqlite3.Connection = Depends(get_db)):
    ip = client_ip(request)
    keys = [f"ip:{ip}", f"user:{body.username.lower()}"]
    with transaction(conn):
        wait = security.is_locked(conn, keys)
        if wait:
            raise HTTPException(429, f"demasiados intentos fallidos; espere {wait} s")
    user = conn.execute("SELECT * FROM users WHERE username=?", (body.username,)).fetchone()
    ok = False
    if user is None:
        security.dummy_verify(body.password)
    else:
        ok = security.verify_password(body.password, user["password_hash"])
    if not ok:
        with transaction(conn):
            security.register_failure(conn, keys)
            history(conn, "auth", "login_failed", f"Inicio de sesión fallido desde {ip}")
        raise HTTPException(401, "usuario o contraseña incorrectos")
    with transaction(conn):
        security.clear_failures(conn, keys)
        hours = settings_store.get(conn, "session_hours")
        token, csrf = security.create_session(conn, user["id"], hours, ip, request.headers.get("user-agent"))
        conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (now_iso(), user["id"]))
        security.cleanup_sessions(conn)
        history(conn, "auth", "login", f"Inicio de sesión desde {ip}", username=user["username"])
    _set_cookie(response, request, token, hours)
    return {"ok": True, "username": user["username"], "csrf_token": csrf}


@router.post("/logout")
def logout(request: Request, response: Response, user: dict = Depends(current_user),
           conn: sqlite3.Connection = Depends(get_db)):
    token = request.cookies.get(security.SESSION_COOKIE)
    if token:
        security.delete_session(conn, token)
    response.delete_cookie(security.SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: dict = Depends(current_user)):
    return {"username": user["username"], "csrf_token": user["csrf_token"]}


@router.post("/password")
def change_password(body: PasswordIn, request: Request, response: Response, user: dict = Depends(current_user),
                    conn: sqlite3.Connection = Depends(get_db)):
    row = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
    if not security.verify_password(body.current_password, row["password_hash"]):
        raise HTTPException(403, "la contraseña actual no es correcta")
    errors = security.validate_new_password(body.new_password, row["username"])
    if errors:
        raise HTTPException(422, "; ".join(errors))
    with transaction(conn):
        conn.execute("UPDATE users SET password_hash=?, password_changed_at=? WHERE id=?",
                     (security.hash_password(body.new_password), now_iso(), user["id"]))
        # Cerrar todas las sesiones y abrir una nueva para esta petición.
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
        hours = settings_store.get(conn, "session_hours")
        token, csrf = security.create_session(conn, user["id"], hours, client_ip(request),
                                              request.headers.get("user-agent"))
        history(conn, "auth", "password_changed", "Contraseña cambiada; sesiones cerradas", username=row["username"])
    _set_cookie(response, request, token, hours)
    return {"ok": True, "csrf_token": csrf}


@router.post("/logout-all")
def logout_all(response: Response, user: dict = Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    conn.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
    response.delete_cookie(security.SESSION_COOKIE, path="/")
    return {"ok": True}
