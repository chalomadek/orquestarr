"""Filtros por columna de la biblioteca y acciones masivas sobre el filtro."""
from mutagen.id3 import ID3, TALB, TIT2, TPE1, Encoding

from app import scanner, settings_store
from app.db import get_conn, transaction

from .conftest import jobs_for, make_tone, track_by_path

SONGS = [
    ("a.mp3", "Luz de Luna", "Ana Gabriel", "Altos", 300),
    ("b.mp3", "Luna Nueva", "Bruno", "Brillo", 350),
    ("c.mp3", "Sol", "Ana Torroja", "Brillo", 400),
    ("d.mp3", "Mar", "Carla", "Costa", 450),
]


def _library(env):
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, {"lrclib_enabled": False})
    for name, title, artist, album, freq in SONGS:
        p = make_tone(env["music"] / name, freq=freq)
        tags = ID3()
        tags.add(TIT2(encoding=Encoding.UTF8, text=title))
        tags.add(TPE1(encoding=Encoding.UTF8, text=artist))
        tags.add(TALB(encoding=Encoding.UTF8, text=album))
        tags.save(str(p))
    scanner.run_scan()
    # Partir de una cola vacía, sea cual sea la política de búsqueda tras el escaneo.
    with get_conn() as conn, transaction(conn):
        conn.execute("DELETE FROM jobs")


def _titles(client, **params):
    r = client.get("/api/tracks", params=params)
    assert r.status_code == 200, r.text
    return sorted(t["title"] for t in r.json()["items"]), r.json()["total"]


def test_column_filters(authed, env):
    _library(env)
    assert _titles(authed, title="luna") == (["Luna Nueva", "Luz de Luna"], 2)
    assert _titles(authed, artist="ana") == (["Luz de Luna", "Sol"], 2)
    assert _titles(authed, album="brillo") == (["Luna Nueva", "Sol"], 2)
    # Los filtros se combinan (AND)
    assert _titles(authed, title="luna", album="brillo") == (["Luna Nueva"], 1)
    assert _titles(authed, artist="ana", q="sol") == (["Sol"], 1)
    # Comodines de LIKE no se interpretan
    assert _titles(authed, title="%")[1] == 4


def test_bulk_preview_and_action_on_filter(authed, env):
    _library(env)
    body = {"action": "transcribe", "filter": {"artist": "ana"}}
    r = authed.post("/api/tracks/actions/preview", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 2 and r.json()["active"] == 0 and r.json()["duration"] > 0
    r = authed.post("/api/tracks/actions", json=body)
    assert r.json() == {"ok": True, "created": 2, "skipped": 0, "replaced": 0}
    assert [j["type"] for j in jobs_for(track_by_path("a.mp3")["id"])] == ["transcribe"]
    assert jobs_for(track_by_path("b.mp3")["id"]) == []
    # Repetir no duplica trabajos activos
    assert authed.post("/api/tracks/actions/preview", json=body).json()["active"] == 2
    assert authed.post("/api/tracks/actions", json=body).json()["created"] == 0


def test_bulk_whole_library_with_exclusions(authed, env):
    _library(env)
    excluded = track_by_path("d.mp3")["id"]
    body = {"action": "lookup", "filter": {}, "exclude_ids": [excluded]}
    assert authed.post("/api/tracks/actions/preview", json=body).json()["count"] == 3
    assert authed.post("/api/tracks/actions", json=body).json()["created"] == 3
    assert jobs_for(excluded) == []
    # Cancelar todo lo filtrado
    r = authed.post("/api/tracks/actions", json={"action": "cancel", "filter": {}})
    assert r.json()["affected"] == 3


def test_bulk_filter_never_includes_missing(authed, env):
    _library(env)
    (env["music"] / "d.mp3").unlink()
    scanner.run_scan()
    with get_conn() as conn, transaction(conn):
        conn.execute("DELETE FROM jobs")
    body = {"action": "lookup", "filter": {"missing": True}}
    assert authed.post("/api/tracks/actions/preview", json=body).json()["count"] == 3
    assert authed.post("/api/tracks/actions", json=body).json()["created"] == 3


def test_bulk_requires_targets(authed, env):
    _library(env)
    r = authed.post("/api/tracks/actions", json={"action": "lookup", "filter": {"title": "no-existe"}})
    assert r.status_code == 422
    r = authed.post("/api/tracks/actions", json={"action": "lookup"})
    assert r.status_code == 422
