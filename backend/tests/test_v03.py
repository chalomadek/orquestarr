"""0.3.0: horarios, estimaciones, grupos, orden, idioma por artista/carpeta y aviso al servidor multimedia."""
from datetime import datetime

import httpx
import pytest
from mutagen.id3 import ID3, TALB, TIT2, TPE1, TPE2, Encoding

from app import estimates, language_rules, media_server, queue, scanner, schedule, settings_store
from app.db import dumps, get_conn, now_iso, transaction
from app.i18n import plain

from .conftest import make_tone, track_by_path

NIGHT = {"enabled": True, "windows": [{"days": [0, 1, 2, 3, 4, 5, 6], "start": "22:00", "end": "06:00"}]}


# ---- Horarios ------------------------------------------------------------------

def test_schedule_windows_cross_midnight():
    mon_23 = datetime(2026, 12, 7, 23, 0)  # lunes
    assert schedule.is_open(NIGHT, mon_23)
    assert schedule.is_open(NIGHT, datetime(2026, 12, 8, 5, 59))
    assert not schedule.is_open(NIGHT, datetime(2026, 12, 8, 6, 0))
    assert schedule.next_change(NIGHT, datetime(2026, 12, 8, 12, 0)) == datetime(2026, 12, 8, 22, 0)
    assert schedule.next_change(NIGHT, mon_23) == datetime(2026, 12, 8, 6, 0)
    assert schedule.is_open({"enabled": False, "windows": []}, mon_23)


def test_schedule_days_and_finish_time():
    weekend = {"enabled": True, "windows": [{"days": [5, 6], "start": "00:00", "end": "00:00"}]}  # sáb+dom completos
    assert not schedule.is_open(weekend, datetime(2026, 12, 11, 12, 0))  # viernes
    assert schedule.is_open(weekend, datetime(2026, 12, 12, 12, 0))  # sábado
    # 10 h de trabajo empezando el lunes a las 12:00 con franja 22-06: 8 h la primera noche + 2 h la segunda.
    end = schedule.finish_time(NIGHT, 10 * 3600, datetime(2026, 12, 7, 12, 0))
    assert end == datetime(2026, 12, 9, 0, 0)


@pytest.mark.parametrize("bad", [
    {"enabled": True, "windows": []},
    {"enabled": True, "windows": [{"days": [7], "start": "01:00", "end": "02:00"}]},
    {"enabled": True, "windows": [{"days": [1], "start": "25:00", "end": "02:00"}]},
    {"enabled": "sí", "windows": []},
])
def test_schedule_validation(bad):
    with pytest.raises(ValueError):
        schedule.validate(bad)


def _ai_job(env, name="s.mp3", priority=0):
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, {"lrclib_enabled": False})
    make_tone(env["music"] / name)
    scanner.run_scan()
    with get_conn() as conn, transaction(conn):
        conn.execute("DELETE FROM jobs")
        tid = track_by_path(name)["id"]
        return queue.enqueue(conn, tid, "transcribe", payload={}, priority=priority)


def _set(**values):
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, values)


def test_claim_respects_ai_schedule(env, monkeypatch):
    _ai_job(env)
    monkeypatch.setattr(schedule, "is_open", lambda sched, now=None: not sched.get("enabled"))
    _set(ai_schedule=NIGHT)
    with get_conn() as conn:
        assert queue.claim_ai(conn, "w") is None
    _set(ai_schedule={**NIGHT, "enabled": False})
    with get_conn() as conn:
        assert queue.claim_ai(conn, "w") is not None


def test_manual_single_track_bypasses_schedule(env, monkeypatch):
    jid = _ai_job(env, priority=queue.MANUAL_SINGLE_PRIORITY)
    monkeypatch.setattr(schedule, "is_open", lambda sched, now=None: not sched.get("enabled"))
    _set(ai_schedule=NIGHT)
    with get_conn() as conn:
        assert queue.claim_ai(conn, "w")["id"] == jid
        conn.execute("UPDATE jobs SET status='pending' WHERE id=?", (jid,))
    _set(ai_schedule_manual_bypass=False)
    with get_conn() as conn:
        assert queue.claim_ai(conn, "w") is None


# ---- Estimaciones ----------------------------------------------------------------

def test_estimates_use_measured_jobs(env):
    jid = _ai_job(env)
    with get_conn() as conn:
        r = estimates.ratios(conn)
        assert r["transcribe"]["measured"] is False and r["transcribe"]["low"] == estimates.FALLBACK[0]
        tid = conn.execute("SELECT track_id FROM jobs WHERE id=?", (jid,)).fetchone()[0]
        dur = conn.execute("SELECT duration FROM tracks WHERE id=?", (tid,)).fetchone()[0]
        with transaction(conn):
            conn.execute("DELETE FROM jobs")
            for secs in (dur * 2, dur * 2, dur * 2, dur * 4):
                conn.execute("INSERT INTO jobs(track_id, type, status, payload, metrics, started_at, finished_at,"
                             " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                             (tid, "transcribe", "completed", "{}", dumps({"seconds": secs}), now_iso(), now_iso(),
                              now_iso(), now_iso()))
        r = estimates.ratios(conn)["transcribe"]
        assert r["measured"] and r["samples"] == 4 and r["median"] == 2.0
        est = estimates.for_audio(conn, "transcribe", 100)
        assert est["measured"] and est["low"] == 200


def test_queue_endpoint_reports_estimate_and_schedule(authed, env):
    _ai_job(env)
    data = authed.get("/api/queue").json()
    assert data["estimate"]["jobs"] == 1 and data["estimate"]["high"] > 0 and data["estimate"]["finish_high"]
    assert data["schedule"] == {"enabled": False, "open": True, "next_change": None}


# ---- Biblioteca: orden, estados múltiples, grupos -------------------------------

def _tagged(env, name, title, artist, album, album_artist=None, freq=440):
    p = make_tone(env["music"] / name, freq=freq)
    tags = ID3()
    tags.add(TIT2(encoding=Encoding.UTF8, text=title))
    tags.add(TPE1(encoding=Encoding.UTF8, text=artist))
    tags.add(TALB(encoding=Encoding.UTF8, text=album))
    if album_artist:
        tags.add(TPE2(encoding=Encoding.UTF8, text=album_artist))
    tags.save(str(p))


@pytest.fixture()
def lib(env):
    _set(lrclib_enabled=False)
    _tagged(env, "a.mp3", "Alfa", "Ana", "Uno", freq=300)
    _tagged(env, "b.mp3", "Beta", "Ana", "Dos", freq=350)
    _tagged(env, "c.mp3", "Gama", "Bruno", "Uno", freq=400)
    _tagged(env, "d.mp3", "Delta", "Ana", "Éxitos", album_artist="Varios", freq=450)
    _tagged(env, "e.mp3", "Épsilon", "Carla", "Éxitos", album_artist="Varios", freq=500)
    scanner.run_scan()
    with get_conn() as conn, transaction(conn):
        conn.execute("DELETE FROM jobs")
        conn.execute("UPDATE tracks SET lyrics_state='synced' WHERE path='a.mp3'")
        conn.execute("UPDATE tracks SET lyrics_state='plain' WHERE path='b.mp3'")
        conn.execute("UPDATE tracks SET lyrics_state='review' WHERE path='c.mp3'")
    return env


def test_sort_direction(authed, lib):
    titles = lambda **p: [t["title"] for t in authed.get("/api/tracks", params=p).json()["items"]]  # noqa: E731
    assert titles(sort="title") == ["Alfa", "Beta", "Delta", "Épsilon", "Gama"]
    assert titles(sort="title", dir="desc") == ["Gama", "Épsilon", "Delta", "Beta", "Alfa"]


def test_multi_state_filter(authed, lib):
    r = authed.get("/api/tracks", params={"state": "plain,review"}).json()
    assert sorted(t["title"] for t in r["items"]) == ["Beta", "Gama"]
    assert authed.get("/api/tracks", params={"state": "inventado"}).json()["total"] == 0


def test_groups_and_group_filter(authed, lib):
    arts = authed.get("/api/tracks/groups", params={"by": "artist"}).json()
    assert [(g["artist"], g["tracks"], g["done"]) for g in arts["items"]] == [("Ana", 3, 1), ("Bruno", 1, 0),
                                                                             ("Carla", 1, 0)]
    albums = authed.get("/api/tracks/groups", params={"by": "album", "sort": "tracks"}).json()["items"]
    assert {(g["album"], g["artist"], g["tracks"]) for g in albums} == {
        ("Uno", "Ana", 1), ("Uno", "Bruno", 1), ("Dos", "Ana", 1), ("Éxitos", "Varios", 2)}
    import json
    grp = [{"by": "album", "album": "Éxitos", "artist": "Varios"}, {"by": "artist", "artist": "Bruno"}]
    r = authed.get("/api/tracks", params={"groups": json.dumps(grp), "sort": "title"}).json()
    assert [t["title"] for t in r["items"]] == ["Delta", "Épsilon", "Gama"]
    # Acción masiva sobre los grupos seleccionados
    body = {"action": "lookup", "filter": {"groups": grp}}
    assert authed.post("/api/tracks/actions/preview", json=body).json()["count"] == 3
    assert authed.post("/api/tracks/actions", json=body).json()["created"] == 3


def test_preview_includes_estimate_for_ai(authed, lib):
    r = authed.post("/api/tracks/actions/preview", json={"action": "transcribe", "filter": {}}).json()
    assert r["count"] == 5 and r["estimate"]["measured"] is False and r["estimate"]["high"] > r["estimate"]["low"]
    assert "estimate" not in authed.post("/api/tracks/actions/preview", json={"action": "lookup", "filter": {}}).json()


# ---- Idioma por artista o carpeta -------------------------------------------------

def test_language_rules_priority():
    rules = settings_store.SPECS["language_rules"].validate([
        {"type": "folder", "value": "/Rock/", "language": "en"},
        {"type": "folder", "value": "Rock/Latino", "language": "es"},
        {"type": "artist", "value": "Soda Stereo", "language": "es"},
        {"type": "artist", "value": "Queen", "language": "EN"},
    ])
    assert rules[0]["value"] == "Rock" and rules[3]["language"] == "en"
    assert language_rules.language_for(rules, {"artist": "queen", "path": "Rock/Latino/x.mp3"}) == "en"
    assert language_rules.language_for(rules, {"artist": "X", "path": "Rock/Latino/x.mp3"}) == "es"
    assert language_rules.language_for(rules, {"artist": "X", "path": "Rock/a.mp3"}) == "en"
    assert language_rules.language_for(rules, {"artist": "X", "path": "Rockabilly/a.mp3"}) is None
    assert language_rules.language_for(rules, {"artist": "", "album_artist": "Soda Stereo", "path": "a.mp3"}) == "es"
    with pytest.raises(ValueError):
        settings_store.SPECS["language_rules"].validate([{"type": "folder", "value": "../x", "language": "es"}])


def test_claim_sends_forced_language(env, internal):
    _ai_job(env, name="Latino/s.mp3")
    _set(language_rules=[{"type": "folder", "value": "Latino", "language": "es"}])
    job = internal.post("/internal/jobs/claim", json={"worker_id": "w"}).json()["job"]
    assert job["language"] == "es" and "album_artist" not in job["track"]


# ---- Servidor multimedia ------------------------------------------------------------

class FakeServer:
    def __init__(self, kind):
        self.kind = kind
        self.calls = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path, dict(request.url.params), dict(request.headers)))
        path = request.url.path
        if self.kind == "navidrome":
            return httpx.Response(200, json={"subsonic-response": {"status": "ok", "version": "1.16.1"}})
        if self.kind == "jellyfin":
            if request.headers.get("authorization") != 'MediaBrowser Token="clave"':
                return httpx.Response(401)
            return httpx.Response(200 if path == "/System/Info" else 204, json={"Version": "10.11.0"})
        if path == "/library/sections":
            return httpx.Response(200, json={"MediaContainer": {"Directory": [
                {"key": "3", "type": "artist"}, {"key": "1", "type": "movie"}]}})
        return httpx.Response(200)


@pytest.fixture()
def fake_server(monkeypatch):
    holder = {}

    def make(kind):
        srv = FakeServer(kind)
        holder["srv"] = srv
        monkeypatch.setattr(media_server, "_client",
                            lambda: httpx.Client(transport=httpx.MockTransport(srv.handler)))
        return srv
    return make


def _write_lyrics(track_id):
    with get_conn() as conn, transaction(conn):
        conn.execute("INSERT INTO lyrics(track_id, source, kind, content, status, created_at, updated_at)"
                     " VALUES (?,?,?,?,?,?,?)", (track_id, "manual", "synced", "[00:01.00]x", "written",
                                                 "2999-01-01T00:00:00+00:00", "2999-01-01T00:00:00+00:00"))


def test_notifies_once_when_queue_drained(env, fake_server):
    srv = fake_server("jellyfin")
    jid = _ai_job(env)
    _set(media_server_type="jellyfin", media_server_url="http://jf:8096", media_server_secret="clave")
    assert media_server.notify_if_queue_drained() is None  # primera vez: solo fija la marca
    tid = track_by_path("s.mp3")["id"]
    _write_lyrics(tid)
    assert media_server.notify_if_queue_drained() is None  # la cola aún tiene trabajo
    with get_conn() as conn, transaction(conn):
        conn.execute("UPDATE jobs SET status='completed' WHERE id=?", (jid,))
    assert "Jellyfin" in plain(media_server.notify_if_queue_drained())
    assert [c[:2] for c in srv.calls] == [("POST", "/Library/Refresh")]
    assert media_server.notify_if_queue_drained() is None  # nada nuevo: no repite
    assert len(srv.calls) == 1


def test_navidrome_and_plex_requests(fake_server):
    srv = fake_server("navidrome")
    media_server.trigger_rescan({"type": "navidrome", "url": "http://nd:4533", "user": "admin", "secret": "pw"})
    method, path, params, _ = srv.calls[0]
    assert path == "/rest/startScan" and params["u"] == "admin" and "pw" not in str(params) and params["t"]
    srv = fake_server("plex")
    msg = media_server.trigger_rescan({"type": "plex", "url": "http://plex:32400", "user": "", "secret": "tok"})
    assert [c[1] for c in srv.calls] == ["/library/sections", "/library/sections/3/refresh"]
    assert srv.calls[1][3]["x-plex-token"] == "tok" and "1 biblioteca" in plain(msg)


def test_secret_is_masked_and_kept(authed, env, fake_server):
    fake_server("jellyfin")
    r = authed.put("/api/settings", json={"values": {"media_server_type": "jellyfin",
                                                      "media_server_url": "http://jf:8096",
                                                      "media_server_secret": "clave"}})
    assert r.json()["values"]["media_server_secret"] == settings_store.SECRET_MASK
    vals = authed.get("/api/settings").json()["values"]
    assert vals["media_server_secret"] == settings_store.SECRET_MASK
    authed.put("/api/settings", json={"values": vals})  # reenviar la máscara no borra el secreto
    hist = authed.get("/api/history").json()
    assert "clave" not in str(hist)
    r = authed.post("/api/media-server/test", json={"type": "jellyfin", "url": "http://jf:8096", "user": "",
                                                    "secret": settings_store.SECRET_MASK})
    assert r.status_code == 200, r.text and "Jellyfin" in r.json()["message"]
    r = authed.post("/api/media-server/test", json={"type": "jellyfin", "url": "http://jf:8096", "user": "",
                                                    "secret": "mala"})
    assert r.status_code == 502 and "credenciales" in r.json()["detail"]
