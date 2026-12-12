from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FIXTURE_CACHE = Path(__file__).parent / ".fixture-cache"


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", *args], check=True)


def make_tone(path: Path, seconds: float = 12.0, freq: int = 440) -> Path:
    """Genera audio de prueba con ffmpeg (cacheado por formato)."""
    FIXTURE_CACHE.mkdir(exist_ok=True)
    key = FIXTURE_CACHE / f"tone-{freq}-{seconds}{path.suffix}"
    if not key.exists():
        extra = {".m4a": ["-c:a", "aac"], ".aac": ["-c:a", "aac", "-f", "adts"], ".ogg": ["-c:a", "libvorbis"],
                 ".opus": ["-c:a", "libopus"], ".wma": ["-c:a", "wmav2"], ".mp3": ["-c:a", "libmp3lame"],
                 ".flac": ["-c:a", "flac"], ".wav": []}[path.suffix]
        _ffmpeg("-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}", *extra, str(key))
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(key, path)
    return path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    music = tmp_path / "music"
    data = tmp_path / "data"
    music.mkdir()
    data.mkdir()
    monkeypatch.setenv("ORQ_MUSIC_ROOT", str(music))
    monkeypatch.setenv("ORQ_DATA_ROOT", str(data))
    monkeypatch.setenv("ORQ_DISABLE_BACKGROUND", "1")
    monkeypatch.setenv("ORQ_FRONTEND_DIR", str(tmp_path / "nofrontend"))
    monkeypatch.delenv("ORQ_INTERNAL_TOKEN", raising=False)
    from app import config, internal, state
    config.reset_config()
    internal._token = None
    state.reset()
    from app.db import init_db
    init_db()
    # LRCLIB sin espera entre peticiones en pruebas
    from app.lyrics import lrclib
    monkeypatch.setattr(lrclib._limiter, "wait", lambda per_minute: None)
    return {"music": music, "data": data, "tmp": tmp_path}


class FakeLrclib:
    """Transporte httpx que simula LRCLIB."""

    def __init__(self):
        self.records: list[dict] = []
        self.calls: list[str] = []
        self.fail = False

    def add(self, **kw):
        rec = {"id": len(self.records) + 1, "trackName": kw["title"], "artistName": kw["artist"],
               "albumName": kw.get("album", ""), "duration": kw.get("duration", 12.0),
               "instrumental": kw.get("instrumental", False), "plainLyrics": kw.get("plain"),
               "syncedLyrics": kw.get("synced")}
        self.records.append(rec)
        return rec

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(str(request.url))
        if self.fail:
            return httpx.Response(503)
        q = request.url.params
        if request.url.path == "/api/get":
            for r in self.records:
                if (r["trackName"].lower() == q.get("track_name", "").lower()
                        and r["artistName"].lower() == q.get("artist_name", "").lower()
                        and abs(r["duration"] - float(q.get("duration", 0))) <= 2):
                    return httpx.Response(200, json=r)
            return httpx.Response(404, json={"code": 404})
        if request.url.path == "/api/search":
            t = q.get("track_name", "").lower()
            return httpx.Response(200, json=[r for r in self.records if t and t in r["trackName"].lower()])
        return httpx.Response(404)

    def client(self):
        from app.lyrics.lrclib import LrclibClient
        return LrclibClient(base_url="http://lrclib.test", transport=httpx.MockTransport(self.handler))


@pytest.fixture()
def fake_lrclib():
    return FakeLrclib()


@pytest.fixture()
def api(env):
    from fastapi.testclient import TestClient
    from app.main import create_app
    with TestClient(create_app()) as c:
        yield c


def setup_admin(client, env, username="admin", password="contraseña-segura-1"):
    from app.config import get_config
    token = get_config().setup_token_path.read_text().strip()
    r = client.post("/api/auth/setup", json={"setup_token": token, "username": username, "password": password})
    assert r.status_code == 200, r.text
    client.headers["x-csrf-token"] = r.json()["csrf_token"]
    return r.json()


@pytest.fixture()
def authed(api, env):
    setup_admin(api, env)
    return api


@pytest.fixture()
def internal(env):
    from fastapi.testclient import TestClient
    from app.internal import create_internal_app
    from app.security import ensure_internal_token
    token = ensure_internal_token()
    with TestClient(create_internal_app()) as c:
        c.headers["authorization"] = f"Bearer {token}"
        yield c


def run_pending_lookups(fake=None):
    from app import pipeline, queue
    from app.db import get_conn
    results = []
    while True:
        with get_conn() as conn:
            job = queue.claim_lookup(conn)
        if job is None:
            return results
        results.append(pipeline.run_lookup(job, fake.client() if fake else None))


def track_by_path(rel: str) -> dict:
    from app.db import get_conn
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM tracks WHERE path=?", (rel,)).fetchone()
        return dict(r) if r else None


def jobs_for(track_id: int) -> list[dict]:
    from app.db import get_conn
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM jobs WHERE track_id=? ORDER BY id", (track_id,))]


def j(s):
    return json.loads(s) if s else None
