"""Dependencias comunes de la API: conexión, usuario autenticado y CSRF."""
from __future__ import annotations

import hmac
import sqlite3
from typing import Iterator

from fastapi import Depends, HTTPException, Request

from .. import security
from ..db import connect
from ..i18n import T

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_db() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def current_user(request: Request, conn: sqlite3.Connection = Depends(get_db)) -> dict:
    token = request.cookies.get(security.SESSION_COOKIE)
    session = security.get_session(conn, token)
    if session is None:
        raise HTTPException(status_code=401, detail=T("auth.not_authenticated"))
    if request.method not in SAFE_METHODS:
        sent = request.headers.get(security.CSRF_HEADER, "")
        if not sent or not hmac.compare_digest(sent, session["csrf_token"]):
            raise HTTPException(status_code=403, detail=T("auth.bad_csrf"))
    security.touch_session(conn, session["id_hash"])
    return {"id": session["user_id"], "username": session["username"], "csrf_token": session["csrf_token"],
            "session_hash": session["id_hash"]}
