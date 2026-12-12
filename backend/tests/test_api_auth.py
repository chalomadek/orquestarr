from .conftest import make_tone, setup_admin


def test_setup_requires_token(api, env):
    r = api.get("/api/auth/status").json()
    assert r["setup_required"] and not r["authenticated"]
    r = api.post("/api/auth/setup", json={"setup_token": "wrongtoken123", "username": "admin",
                                          "password": "contraseña-segura-1"})
    assert r.status_code == 403


def test_setup_weak_password_rejected(api, env):
    from app.config import get_config
    token = get_config().setup_token_path.read_text().strip()
    r = api.post("/api/auth/setup", json={"setup_token": token, "username": "admin", "password": "123"})
    assert r.status_code == 422


def test_setup_once_then_login(api, env):
    setup_admin(api, env)
    from app.config import get_config
    assert not get_config().setup_token_path.exists()
    r = api.post("/api/auth/setup", json={"setup_token": "x" * 24, "username": "otro",
                                          "password": "contraseña-segura-2"})
    assert r.status_code == 409
    api.cookies.clear()
    assert api.get("/api/dashboard").status_code == 401
    r = api.post("/api/auth/login", json={"username": "admin", "password": "contraseña-segura-1"})
    assert r.status_code == 200
    assert "httponly" in r.headers["set-cookie"].lower()
    api.headers["x-csrf-token"] = r.json()["csrf_token"]
    assert api.get("/api/dashboard").status_code == 200


def test_csrf_required_for_mutations(authed):
    token = authed.headers.pop("x-csrf-token")
    assert authed.post("/api/queue/pause").status_code == 403
    authed.headers["x-csrf-token"] = "malo"
    assert authed.post("/api/queue/pause").status_code == 403
    authed.headers["x-csrf-token"] = token
    assert authed.post("/api/queue/pause").status_code == 200


def test_bruteforce_lockout(api, env):
    setup_admin(api, env)
    api.cookies.clear()
    for _ in range(5):
        assert api.post("/api/auth/login", json={"username": "admin", "password": "mala"}).status_code == 401
    r = api.post("/api/auth/login", json={"username": "admin", "password": "contraseña-segura-1"})
    assert r.status_code == 429


def test_dashboard_real_data(authed, env):
    make_tone(env["music"] / "a.mp3")
    from app import scanner
    scanner.run_scan()
    d = authed.get("/api/dashboard").json()
    assert d["tracks_total"] == 1 and d["last_scan"]["new_count"] == 1
    assert d["worker"]["online"] is False


def test_library_search_and_audio_range(authed, env):
    make_tone(env["music"] / "Grupo" / "tema.flac")
    from app import scanner
    scanner.run_scan()
    r = authed.get("/api/tracks", params={"q": "tema"}).json()
    assert r["total"] == 1
    tid = r["items"][0]["id"]
    a = authed.get(f"/api/tracks/{tid}/audio", headers={"Range": "bytes=0-99"})
    assert a.status_code == 206 and len(a.content) == 100


def test_settings_validation(authed):
    r = authed.put("/api/settings", json={"values": {"scan_interval_hours": 0}})
    assert r.status_code == 422
    r = authed.put("/api/settings", json={"values": {"scan_interval_hours": 12, "preferred_language": "es"}})
    assert r.status_code == 200 and r.json()["values"]["scan_interval_hours"] == 12


def test_review_save_conflict_requires_explicit_overwrite(authed, env):
    make_tone(env["music"] / "r.mp3")
    (env["music"] / "r.lrc").write_text("original del usuario")
    from app import scanner
    scanner.run_scan()
    tid = authed.get("/api/tracks").json()["items"][0]["id"]
    content = "[00:01.00]a\n[00:03.00]b\n[00:05.00]c\n"
    r = authed.post("/api/review/save", json={"track_id": tid, "content": content})
    assert r.status_code == 409
    assert (env["music"] / "r.lrc").read_text() == "original del usuario"
    r = authed.post("/api/review/save", json={"track_id": tid, "content": content, "overwrite": True})
    assert r.status_code == 200 and r.json()["overwritten"]
    assert "[00:03.00]b" in (env["music"] / "r.lrc").read_text()


def test_security_headers(api):
    r = api.get("/api/health")
    assert r.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in r.headers["content-security-policy"]
