"""0.4.0: más fuentes de letras, variantes de búsqueda, .txt junto a la canción y búsqueda de nuevo."""
import json

import httpx
import pytest

from app import pipeline, queue, scanner, settings_store
from app.db import get_conn, transaction
from app.lyrics import lrclib, sources
from app.lyrics.sources import base as sources_base
from app.lyrics.sources.netease import clean_netease
from app.i18n import plain

from .conftest import jobs_for, make_tone, track_by_path
from .test_pipeline import SYNCED, tag_mp3

SYNCED_12 = "[00:01.00]Uno\n[00:03.00]Dos\n[00:05.00]Tres\n[00:08.00]Cuatro\n"


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(sources_base.limiter, "wait", lambda key, per_minute: None)


def _set(**kw):
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, kw)


def _enable(*ids):
    _set(lyrics_sources=[{"id": i, "enabled": True} for i in ids])


def _lookups(fake_lrclib=None, extra=None):
    out = []
    while True:
        with get_conn() as conn:
            job = queue.claim_lookup(conn)
        if job is None:
            return out
        out.append(pipeline.run_lookup(job, fake_lrclib.client() if fake_lrclib else None, extra))


class FakeHTTP:
    """Transporte httpx con respuestas por ruta; registra las peticiones."""

    def __init__(self, routes):
        self.routes = routes
        self.calls: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        for path, resp in self.routes.items():
            if request.url.path.endswith(path):
                r = resp(request) if callable(resp) else resp
                return r if isinstance(r, httpx.Response) else httpx.Response(200, json=r)
        return httpx.Response(404)

    def transport(self):
        return httpx.MockTransport(self)


def megalobiz(routes):
    fake = FakeHTTP(routes)
    return fake, sources.Megalobiz(transport=fake.transport())


def mega_routes(title="Song", artist="Artist", duration=12.0, lrc=SYNCED_12):
    return {"/search": {"count": 1, "results": [{"id": 7, "title": title, "artist": artist, "duration": duration,
                                                 "url": "https://megalobiz.com/lrc/7/song"}]},
            "/lrc/7": {"id": 7, "lrc": lrc}}


# --- Variantes de búsqueda ---------------------------------------------------------------

def test_query_variants():
    assert lrclib.clean_title("Yellow (Remastered 2011)") == "Yellow"
    assert lrclib.clean_title("Song - Live") == "Song"
    assert lrclib.clean_title("Tema (feat. Otro)") == "Tema"
    assert lrclib.clean_title("Bailando con lobos") == "Bailando con lobos"
    assert lrclib.main_artist("Artista & Otro") == "Artista"
    assert lrclib.main_artist("Artista feat. Otro") == "Artista"
    assert lrclib.main_artist("Simon y Garfunkel") == "Simon y Garfunkel"
    v = lrclib.query_variants("A & B", "Song (Remastered)")
    assert v == [("A & B", "Song (Remastered)"), ("A & B", "Song"), ("A", "Song")]
    assert lrclib.query_variants("A", "Song") == [("A", "Song")]


def test_lrclib_finds_with_cleaned_title(env, fake_lrclib):
    p = make_tone(env["music"] / "r.mp3")
    tag_mp3(p, "Song (Remastered 2011)", "Artist feat. Guest")
    fake_lrclib.add(title="Song", artist="Artist", duration=12.0, synced=SYNCED)
    scanner.run_scan()
    assert _lookups(fake_lrclib) == ["completed"]
    t = track_by_path("r.mp3")
    assert t["lyrics_state"] == "synced" and t["lyrics_source"] == "lrclib_synced"


# --- Archivos locales ---------------------------------------------------------------------

def test_sidecar_txt_used_as_plain(env, fake_lrclib):
    p = make_tone(env["music"] / "Banda" / "tema.mp3")
    tag_mp3(p, "Tema", "Banda")
    (env["music"] / "Banda" / "tema.txt").write_text("primera línea\nsegunda línea\n", encoding="utf-8")
    scanner.run_scan()
    _lookups(fake_lrclib)
    t = track_by_path("Banda/tema.mp3")
    assert jobs_for(t["id"])[-1]["type"] == "align"
    with get_conn() as conn:
        lyr = conn.execute("SELECT source, content FROM lyrics WHERE track_id=?", (t["id"],)).fetchone()
    assert lyr["source"] == "sidecar_txt" and "segunda línea" in lyr["content"]


def test_sidecar_txt_can_be_disabled(env, fake_lrclib):
    p = make_tone(env["music"] / "t2.mp3")
    tag_mp3(p, "T2", "B")
    (env["music"] / "t2.txt").write_text("una\ndos\n", encoding="utf-8")
    _set(read_txt_sidecar=False)
    scanner.run_scan()
    _lookups(fake_lrclib)
    assert jobs_for(track_by_path("t2.mp3")["id"])[-1]["type"] == "transcribe"


# --- Fuentes adicionales -------------------------------------------------------------------

def test_sources_disabled_by_default(env):
    with get_conn() as conn:
        cfg = settings_store.get_all(conn)
    assert [s["id"] for s in cfg["lyrics_sources"]] == ["megalobiz", "netease", "musixmatch"]
    assert not any(s["enabled"] for s in cfg["lyrics_sources"])


def test_sources_setting_validation(env):
    with pytest.raises(settings_store.SettingsError):
        _set(lyrics_sources=[{"id": "genius", "enabled": True}])
    _set(lyrics_sources=[{"id": "netease", "enabled": True}])
    with get_conn() as conn:
        order = settings_store.get(conn, "lyrics_sources")
    assert [s["id"] for s in order] == ["netease", "megalobiz", "musixmatch"]  # faltantes al final, desactivadas
    assert order[0]["enabled"] and not order[1]["enabled"]


def test_megalobiz_synced_written(env, fake_lrclib):
    p = make_tone(env["music"] / "m.mp3")
    tag_mp3(p, "Song", "Artist")
    _enable("megalobiz")
    fake, src = megalobiz(mega_routes())
    scanner.run_scan()
    assert _lookups(fake_lrclib, {"megalobiz": src}) == ["completed"]
    t = track_by_path("m.mp3")
    assert t["lyrics_state"] == "synced" and t["lyrics_source"] == "megalobiz_synced"
    assert (env["music"] / "m.lrc").exists()
    with get_conn() as conn:
        det = json.loads(conn.execute("SELECT details FROM lyrics WHERE track_id=?", (t["id"],)).fetchone()[0])
    assert det["source_url"] == "https://megalobiz.com/lrc/7/song"
    assert fake.calls[0].headers["user-agent"].startswith("Orquestarr/")
    assert "x-api-key" not in fake.calls[0].headers


def test_megalobiz_sends_key(env):
    fake = FakeHTTP(mega_routes())
    src = sources.Megalobiz(api_key="mbz_x", transport=fake.transport())
    sources.find_in(src, "Artist", "Song", None, 12.0, 0.8)
    assert fake.calls and all(c.headers["x-api-key"] == "mbz_x" for c in fake.calls)


def test_wrong_song_from_source_not_accepted(env, fake_lrclib):
    p = make_tone(env["music"] / "w.mp3")
    tag_mp3(p, "Song", "Artist")
    _enable("megalobiz")
    _, src = megalobiz(mega_routes(title="Otra Cosa", artist="Nadie", duration=200.0))
    scanner.run_scan()
    _lookups(fake_lrclib, {"megalobiz": src})
    t = track_by_path("w.mp3")
    assert t["lyrics_state"] != "synced"
    assert jobs_for(t["id"])[-1]["type"] == "transcribe"


def test_synced_from_later_source_beats_plain(env, fake_lrclib):
    """LRCLIB solo tiene letra plana; la sincronizada de NetEase gana (sin gastar IA)."""
    p = make_tone(env["music"] / "n.mp3")
    tag_mp3(p, "Song", "Artist")
    fake_lrclib.add(title="Song", artist="Artist", duration=12.0, plain="uno\ndos")
    _enable("netease")
    fake = FakeHTTP({
        "/cloudsearch/pc": {"code": 200, "result": {"songs": [
            {"id": 99, "name": "Song", "ar": [{"name": "Artist"}], "al": {"name": "Album"}, "dt": 12000}]}},
        "/song/lyric": {"code": 200, "lrc": {"lyric": "[00:00.00] 作词 : Alguien\n" + SYNCED_12}},
    })
    scanner.run_scan()
    assert _lookups(fake_lrclib, {"netease": sources.NetEase(transport=fake.transport())}) == ["completed"]
    t = track_by_path("n.mp3")
    assert t["lyrics_source"] == "netease_synced"
    assert [j["type"] for j in jobs_for(t["id"])] == ["lookup"]
    content = (env["music"] / "n.lrc").read_text()
    assert "作词" not in content and "[00:03.00]Dos" in content


def test_netease_cleaning():
    raw = "[00:00.000] 作词 : A\n[00:01.000] 作曲 : B\n[00:02.000]Hola，mundo，\n[00:04.000]Adiós！"
    assert clean_netease(raw) == "[00:02.000]Hola, mundo\n[00:04.000]Adiós!"
    assert clean_netease("[00:00.00]纯音乐，请欣赏") is None


def test_blocked_source_is_paused_and_skipped(env, fake_lrclib):
    p = make_tone(env["music"] / "b.mp3")
    tag_mp3(p, "B", "C")
    _enable("megalobiz")
    fake = FakeHTTP({"/search": httpx.Response(429, headers={"Retry-After": "120"})})
    scanner.run_scan()
    _lookups(fake_lrclib, {"megalobiz": sources.Megalobiz(transport=fake.transport())})
    with get_conn() as conn:
        state = sources.load_state(conn)
    assert sources.is_paused(state, "megalobiz") and "429" in state["megalobiz"]["reason"]
    assert jobs_for(track_by_path("b.mp3")["id"])[-1]["type"] == "transcribe"  # la pausa no retiene la canción
    # Mientras dura la pausa no se vuelve a consultar
    calls = len(fake.calls)
    p2 = make_tone(env["music"] / "b2.mp3")
    tag_mp3(p2, "B2", "C")
    scanner.run_scan()
    _lookups(fake_lrclib, {"megalobiz": sources.Megalobiz(transport=fake.transport())})
    assert len(fake.calls) == calls
    with get_conn() as conn:
        sources.resume(conn, "megalobiz")
        assert sources.is_paused(sources.load_state(conn), "megalobiz") is None


def test_transient_source_error_retries_then_continues(env, fake_lrclib):
    p = make_tone(env["music"] / "e.mp3")
    tag_mp3(p, "E", "F")
    _enable("netease")
    _set(job_max_attempts=2)
    fake = FakeHTTP({"/cloudsearch/pc": httpx.Response(503)})
    scanner.run_scan()
    assert _lookups(fake_lrclib, {"netease": sources.NetEase(transport=fake.transport())}) == ["pending"]
    t = track_by_path("e.mp3")
    job = jobs_for(t["id"])[0]
    assert job["status"] == "pending" and "NetEase" in job["error"]
    with get_conn() as conn, transaction(conn):
        conn.execute("UPDATE jobs SET not_before=NULL WHERE id=?", (job["id"],))
    # Último intento: se sigue adelante sin la fuente caída
    assert _lookups(fake_lrclib, {"netease": sources.NetEase(transport=fake.transport())}) == ["completed"]
    assert jobs_for(t["id"])[-1]["type"] == "transcribe"


def test_repeated_failures_pause_source(env):
    with get_conn() as conn:
        for _ in range(sources.FAILURES_BEFORE_PAUSE):
            sources.record_failure(conn, "netease", "NetEase respondió 503")
        assert "errores seguidos" in plain(sources.is_paused(sources.load_state(conn), "netease"))


# --- Musixmatch (API oficial) -------------------------------------------------------------

def mxm(body_by_method):
    def handler(request):
        method = request.url.path.rsplit("/", 1)[-1]
        code, body = body_by_method.get(method, (404, {}))
        return httpx.Response(200, json={"message": {"header": {"status_code": code}, "body": body}})
    return FakeHTTP({"": handler})


TRACK = {"track": {"track_id": 5, "track_name": "Song", "artist_name": "Artist", "album_name": "",
                   "track_length": 12, "has_subtitles": 1, "has_lyrics": 1, "instrumental": 0}}


def test_musixmatch_requires_key(env):
    assert not sources.Musixmatch().usable


def test_musixmatch_subtitles(env):
    fake = mxm({"matcher.track.get": (200, TRACK),
                "track.subtitle.get": (200, {"subtitle": {"subtitle_body": SYNCED_12}})})
    src = sources.Musixmatch(api_key="k", transport=fake.transport())
    res = sources.find_in(src, "Artist", "Song", None, 12.0, 0.8)
    assert res.best.synced and res.best.synced.startswith("[00:01.00]")
    assert all(c.url.params["apikey"] == "k" for c in fake.calls)


def test_musixmatch_plan_without_subtitles_and_truncated_lyrics(env):
    fake = mxm({"matcher.track.get": (200, TRACK), "track.subtitle.get": (403, {}),
                "track.lyrics.get": (200, {"lyrics": {"lyrics_body":
                                                      "uno\ndos\n...\n******* This Lyrics is NOT for Commercial use *******"}})})
    src = sources.Musixmatch(api_key="k", transport=fake.transport())
    res = sources.find_in(src, "Artist", "Song", None, 12.0, 0.8)
    assert res.best is None
    assert "no_subtitles" in src.flags_to_set


def test_musixmatch_bad_key_blocks(env):
    src = sources.Musixmatch(api_key="k", transport=mxm({"matcher.track.get": (401, {})}).transport())
    with pytest.raises(sources.SourceBlocked):
        sources.find_in(src, "Artist", "Song", None, 12.0, 0.8)


# --- API ---------------------------------------------------------------------------------

def test_sources_api_and_masked_keys(authed):
    r = authed.put("/api/settings", json={"values": {"megalobiz_api_key": "mbz_secreto",
                                                     "lyrics_sources": [{"id": "megalobiz", "enabled": True}]}})
    assert r.status_code == 200, r.text
    assert r.json()["values"]["megalobiz_api_key"] == settings_store.SECRET_MASK
    data = authed.get("/api/lyrics-sources").json()
    mb = data["sources"][0]
    assert mb["id"] == "megalobiz" and mb["enabled"] and mb["has_key"] and mb["paused"] is None
    assert "mbz_secreto" not in json.dumps(authed.get("/api/history").json())
    assert authed.post("/api/lyrics-sources/netease/resume").status_code == 200
    assert authed.post("/api/lyrics-sources/genius/resume").status_code == 404


def test_source_test_endpoint(authed, monkeypatch):
    fake = FakeHTTP(mega_routes(title="Yellow", artist="Coldplay", duration=266.8))
    real = sources.build
    monkeypatch.setattr(sources, "build", lambda sid, cfg, transport=None: real(sid, cfg, fake.transport()))
    r = authed.post("/api/lyrics-sources/megalobiz/test", json={"key": "mbz_nueva"})
    assert r.status_code == 200 and "sincronizada" in r.json()["message"], r.text
    assert fake.calls[0].headers["x-api-key"] == "mbz_nueva"
    assert authed.post("/api/lyrics-sources/musixmatch/test", json={}).status_code == 422


def test_bulk_lookup_replaces_pending_transcription_and_summary(authed, env, fake_lrclib):
    for name in ("a", "b"):
        p = make_tone(env["music"] / f"{name}.mp3")
        tag_mp3(p, name.upper() + " tema", "Zeta")
    scanner.run_scan()
    _lookups(fake_lrclib)  # nada encontrado -> transcripciones pendientes
    ids = [track_by_path(f"{n}.mp3")["id"] for n in ("a", "b")]
    assert all(jobs_for(i)[-1]["type"] == "transcribe" for i in ids)
    prev = authed.post("/api/tracks/actions/preview", json={"ids": ids, "action": "lookup"}).json()
    assert prev["replaces"] == 2 and prev["active"] == 0
    fake_lrclib.add(title="A tema", artist="Zeta", duration=12.0, synced=SYNCED)
    r = authed.post("/api/tracks/actions", json={"ids": ids, "action": "lookup"})
    assert r.json()["created"] == 2 and r.json()["replaced"] == 2
    summary = authed.get("/api/lookup-batch").json()
    assert summary["total"] == 2 and summary["in_progress"] == 2
    _lookups(fake_lrclib)
    summary = authed.get("/api/lookup-batch").json()
    assert summary["synced"] == {"lrclib": 1} and summary["not_found"] == 1 and summary["in_progress"] == 0
    assert jobs_for(ids[1])[-1]["type"] == "transcribe"  # sigue sin letra: vuelve a la cola de IA
