"""0.6.0: publicación opcional en LRCLIB de las letras que genera Orquestarr."""
import httpx

from app import lrclib_publish, pipeline, scanner, settings_store
from app.db import get_conn, transaction
from app.lyrics import pow
from app.i18n import plain

from .conftest import make_tone, track_by_path
from .test_pipeline import SYNCED, tag_mp3

EASY = "0F" + "F" * 62  # ~1 de cada 16 intentos


def _set(**kw):
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, kw)


class Publisher:
    """Añade al LRCLIB simulado los endpoints de desafío y publicación."""

    def __init__(self, fake, *, publish_status=201, challenge_status=200, retry_after=None):
        self.fake = fake
        self.published: list[dict] = []
        self.tokens: list[str] = []
        self.publish_status = publish_status
        self.challenge_status = challenge_status
        self.retry_after = retry_after
        self.n = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/request-challenge":
            self.fake.calls.append("challenge")
            if self.challenge_status != 200:
                return httpx.Response(self.challenge_status, headers={"Retry-After": str(self.retry_after or 5)})
            self.n += 1
            return httpx.Response(200, json={"prefix": f"pfx{self.n}", "target": EASY})
        if request.method == "POST" and request.url.path == "/api/publish":
            token = request.headers.get("X-Publish-Token", "")
            prefix, _, nonce = token.partition(":")
            if not pow.valid(prefix, EASY, nonce) or token in self.tokens:
                return httpx.Response(400, json={"name": "IncorrectPublishTokenError", "message": "bad", "statusCode": 400})
            self.tokens.append(token)
            if self.publish_status != 201:
                return httpx.Response(self.publish_status, json={"name": "X", "message": "nope"},
                                      headers={"Retry-After": str(self.retry_after or 5)})
            body = __import__("json").loads(request.content)
            self.published.append(body)
            return httpx.Response(201)
        return self.fake.handler(request)

    def client(self):
        from app.lyrics.lrclib import LrclibClient
        return LrclibClient(base_url="http://lrclib.test", transport=httpx.MockTransport(self.handler))


def _solver(prefix, target):
    return pow.solve(prefix, target)


def _make(env, name, *, album="Disco", source="transcribed", review=False, score_ok=True):
    """Canción con letra sincronizada generada por la IA, guardada (o en Revisión)."""
    _set(lrclib_enabled=False, auto_process_new=False)
    p = make_tone(env["music"] / f"{name}.mp3")
    tag_mp3(p, name.capitalize(), "Art")
    scanner.run_scan()
    with get_conn() as conn, transaction(conn):
        conn.execute("UPDATE tracks SET album=? WHERE path=?", (album, f"{name}.mp3"))
    t = track_by_path(f"{name}.mp3")
    with get_conn() as conn:
        kw = {"force_review": "prueba"} if review else {}
        status = pipeline.store_synced(conn, t, SYNCED, source, job_id=None, **kw)
        if not score_ok:
            conn.execute("UPDATE lyrics SET quality_score=0.5 WHERE track_id=?", (t["id"],))
    return t["id"], status


def _run(pub):
    with get_conn() as conn:
        return lrclib_publish.run_pending(conn, pub.client(), solver=_solver)


def _pubs():
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM lrclib_publications ORDER BY id")]


def test_pow_solver_matches_reference_rule():
    nonce = pow.solve("abc", EASY)
    assert pow.valid("abc", EASY, nonce)
    # La regla es comparación byte a byte: un objetivo imposible nunca se cumple a tiempo.
    import time
    assert pow.solve("abc", "00" * 32, deadline=time.monotonic() + 0.2) is None


def test_subprocess_solver_runs():
    nonce = lrclib_publish.solve_challenge("abc123", EASY, seconds=20)
    assert nonce is not None and pow.valid("abc123", EASY, nonce)


def test_disabled_by_default_nothing_queued(env, fake_lrclib):
    tid, status = _make(env, "uno")
    assert status == "completed"
    assert _pubs() == []
    with get_conn() as conn:
        assert settings_store.get(conn, "lrclib_publish_enabled") is False
        try:
            lrclib_publish.enqueue(conn, lrclib_publish.current_lyrics_id(conn, tid), trigger="manual")
            raise AssertionError("debió rechazarse")
        except lrclib_publish.NotEligible as exc:
            assert "desactivada" in plain(str(exc))


def test_auto_publish_end_to_end(env, fake_lrclib):
    _set(lrclib_publish_enabled=True, lrclib_publish_auto=True)
    tid, _ = _make(env, "dos")
    pubs = _pubs()
    assert len(pubs) == 1 and pubs[0]["status"] == "pending" and pubs[0]["trigger"] == "auto"
    pub = Publisher(fake_lrclib)
    assert _run(pub) == 1
    assert _pubs()[0]["status"] == "published"
    body = pub.published[0]
    assert body["trackName"] == "Dos" and body["artistName"] == "Art" and body["albumName"] == "Disco"
    assert body["duration"] == 12
    assert body["syncedLyrics"].startswith("[00:01.00]Uno") and "[by:" not in body["syncedLyrics"]
    assert body["plainLyrics"] == "Uno\nDos\nTres\nCuatro"
    # No se vuelve a enviar.
    with get_conn() as conn, transaction(conn):
        lrclib_publish.enqueue(conn, lrclib_publish.current_lyrics_id(conn, tid), trigger="manual")
    assert _run(pub) == 0 and len(pub.published) == 1


def test_skips_when_lrclib_already_has_synced(env, fake_lrclib):
    _set(lrclib_publish_enabled=True, lrclib_publish_auto=True)
    fake_lrclib.add(title="Tres", artist="Art", album="Disco", duration=12.0, synced="[00:01.00]x\n")
    _make(env, "tres")
    pub = Publisher(fake_lrclib)
    _run(pub)
    p = _pubs()[0]
    assert p["status"] == "skipped" and "ya tiene" in plain(p["message"])
    assert pub.published == [] and "challenge" not in fake_lrclib.calls


def test_publishes_when_lrclib_has_only_plain(env, fake_lrclib):
    _set(lrclib_publish_enabled=True, lrclib_publish_auto=True)
    fake_lrclib.add(title="Cuatro", artist="Art", album="Disco", duration=12.0, plain="solo texto")
    _make(env, "cuatro")
    pub = Publisher(fake_lrclib)
    _run(pub)
    assert _pubs()[0]["status"] == "published"


def test_only_app_generated_lyrics(env, fake_lrclib):
    _set(lrclib_publish_enabled=True, lrclib_publish_auto=True)
    tid, _ = _make(env, "ext", source="lrclib_synced")
    assert _pubs() == []
    with get_conn() as conn:
        info = lrclib_publish.for_track(conn, tid)
    assert not info["eligible"] and "no la generó Orquestarr" in plain(info["reason"])


def test_requires_album_and_min_score(env, fake_lrclib, authed):
    _set(lrclib_publish_enabled=True, lrclib_publish_auto=False)
    t1, _ = _make(env, "sinalbum", album="")
    t2, _ = _make(env, "baja", score_ok=False)
    r = authed.post(f"/api/tracks/{t1}/lrclib-publish")
    assert r.status_code == 409 and "álbum" in r.json()["detail"]
    r = authed.post(f"/api/tracks/{t2}/lrclib-publish")
    assert r.status_code == 409 and "calidad" in r.json()["detail"]


def test_review_approval_publishes_even_with_low_score(env, fake_lrclib, authed):
    _set(lrclib_publish_enabled=True, lrclib_publish_auto=False, lrclib_publish_min_score=1.0)
    tid, status = _make(env, "rev", review=True)
    assert status == "review"
    assert authed.get("/api/review").json()["total"] == 1
    lyr = authed.get(f"/api/tracks/{tid}").json()
    review_lyrics = next(x for x in lyr["lyrics"] if x["status"] == "review")
    edited = review_lyrics["content"].replace("Cuatro", "Cuatro bis")
    r = authed.post("/api/review/save", json={"track_id": tid, "content": edited,
                                               "lyrics_id": review_lyrics["id"], "publish": True})
    assert r.status_code == 200, r.text
    assert r.json()["lrclib_queued"] is True
    pub = Publisher(fake_lrclib)
    _run(pub)
    assert _pubs()[0]["status"] == "published"
    assert "Cuatro bis" in pub.published[0]["syncedLyrics"]


def test_review_save_without_publish_flag_respects_auto_off(env, fake_lrclib, authed):
    _set(lrclib_publish_enabled=True, lrclib_publish_auto=False)
    tid, _ = _make(env, "noauto", review=True)
    lyr = authed.get(f"/api/tracks/{tid}").json()
    review_lyrics = next(x for x in lyr["lyrics"] if x["status"] == "review")
    r = authed.post("/api/review/save", json={"track_id": tid, "content": review_lyrics["content"],
                                               "lyrics_id": review_lyrics["id"]})
    assert r.status_code == 200 and r.json()["lrclib_queued"] is False
    assert _pubs() == []


def test_rate_limit_retries_later(env, fake_lrclib):
    _set(lrclib_publish_enabled=True, lrclib_publish_auto=True)
    _make(env, "lim")
    pub = Publisher(fake_lrclib, challenge_status=429, retry_after=120)
    _run(pub)
    p = _pubs()[0]
    assert p["status"] == "pending" and p["not_before"] and "esperar" in plain(p["message"])
    assert _run(pub) == 0  # todavía no toca


def test_client_error_is_final_and_manual_retry(env, fake_lrclib, authed):
    _set(lrclib_publish_enabled=True, lrclib_publish_auto=True)
    tid, _ = _make(env, "err")
    _run(Publisher(fake_lrclib, publish_status=422))
    assert _pubs()[0]["status"] == "error"
    assert authed.post(f"/api/tracks/{tid}/lrclib-publish").status_code == 200
    assert _pubs()[0]["status"] == "pending"
    _run(Publisher(fake_lrclib))
    assert _pubs()[0]["status"] == "published"


def test_superseded_lyrics_are_not_sent(env, fake_lrclib):
    _set(lrclib_publish_enabled=True, lrclib_publish_auto=True)
    tid, _ = _make(env, "sup")
    with get_conn() as conn, transaction(conn):
        conn.execute("UPDATE lyrics SET status='superseded' WHERE track_id=?", (tid,))
    pub = Publisher(fake_lrclib)
    _run(pub)
    assert _pubs()[0]["status"] == "skipped" and pub.published == []


def test_queue_existing_and_overview(env, fake_lrclib, authed):
    _make(env, "e1")
    _make(env, "e2")
    _make(env, "e3", source="lrclib_synced")
    assert authed.post("/api/lrclib-publish/queue-existing").status_code == 409  # desactivado
    _set(lrclib_publish_enabled=True)
    r = authed.post("/api/lrclib-publish/queue-existing").json()
    assert r["queued"] == 2 and r["not_eligible"] == {}  # la de LRCLIB ni se considera
    ov = authed.get("/api/lrclib-publish").json()
    assert ov["enabled"] and ov["counts"] == {"pending": 2}
    pid = ov["items"][0]["id"]
    assert authed.delete(f"/api/lrclib-publish/{pid}").status_code == 200
    assert authed.get("/api/lrclib-publish").json()["counts"] == {"pending": 1}


def test_skipped_track_not_published(env, fake_lrclib, authed):
    _set(lrclib_publish_enabled=True, lrclib_publish_auto=True)
    tid, _ = _make(env, "omit")
    assert authed.post(f"/api/tracks/{tid}/skip").status_code == 200
    pub = Publisher(fake_lrclib)
    _run(pub)
    assert pub.published == []
