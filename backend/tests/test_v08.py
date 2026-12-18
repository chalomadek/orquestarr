"""0.8.0: avisos de importación (Lidarr u otras herramientas)."""
from __future__ import annotations

import base64
import shutil

import pytest

from .conftest import jobs_for, make_tone, track_by_path

LIDARR_ROOT = "/data/media/music"


@pytest.fixture()
def hook(authed, env):
    from app import import_hook
    from app.api import hooks
    hooks.reset_limits()
    import_hook.reset()
    key = authed.get("/api/hooks/import/key").json()["key"]
    r = authed.put("/api/settings", json={"values": {"import_hook_enabled": True, "import_path_prefixes": [LIDARR_ROOT + "/"]}})
    assert r.status_code == 200, r.text
    yield {"key": key, "client": authed}
    hooks.reset_limits()
    import_hook.reset()


def post(client, payload, key=None, how="basic", **kw):
    headers = {}
    params = {}
    if key is not None:
        if how == "basic":
            headers["authorization"] = "Basic " + base64.b64encode(f"lidarr:{key}".encode()).decode()
        elif how == "header":
            headers["x-api-key"] = key
        elif how == "query":
            params["apikey"] = key
    # El aviso no usa la sesión ni el token CSRF (llega desde otra aplicación).
    return client.post("/api/hooks/import", json=payload, headers=headers, params=params, **kw)


def lidarr_download(*rel_paths, upgrade=False):
    return {"eventType": "Download", "instanceName": "Lidarr", "artist": {"path": LIDARR_ROOT + "/Artista"},
            "trackFiles": [{"id": i, "path": f"{LIDARR_ROOT}/{p}"} for i, p in enumerate(rel_paths, 1)],
            "isUpgrade": upgrade}


def flush():
    from app import import_hook
    return import_hook.flush()


def full_scan():
    from app import scanner
    return scanner.run_scan("manual")


def test_key_required_and_settings(api, authed, env):
    from app.api import hooks
    hooks.reset_limits()
    # Desactivado por defecto
    from app.db import get_conn
    from app import settings_store
    with get_conn() as conn:
        assert settings_store.get(conn, "import_hook_enabled") is False
    key = authed.get("/api/hooks/import/key").json()["key"]
    assert len(key) >= 32 and authed.get("/api/hooks/import/key").json()["key"] == key
    assert post(authed, {"path": "/x"}).status_code == 401
    assert post(authed, {"path": "/x"}, key="mala").status_code == 401
    assert post(authed, {"path": "/x"}, key=key).status_code == 403  # desactivado
    # La clave no se puede fijar desde el formulario ni aparece en los ajustes
    r = authed.put("/api/settings", json={"values": {"import_hook_key": "x" * 40}})
    assert r.status_code == 422
    assert "import_hook_key" not in authed.get("/api/settings").json()["values"]
    # Validación de rutas
    r = authed.put("/api/settings", json={"values": {"import_path_prefixes": ["relativa/musica"]}})
    assert r.status_code == 422
    r = authed.put("/api/settings", json={"values": {"import_path_prefixes": ["/a/../b"]}})
    assert r.status_code == 422
    r = authed.put("/api/settings", json={"values": {"import_path_prefixes": ["/data/music/", " /data/music", ""]}})
    assert r.status_code == 200
    with get_conn() as conn:
        assert settings_store.get(conn, "import_path_prefixes") == ["/data/music"]
    hooks.reset_limits()


def test_key_endpoints_need_session(api, env):
    assert api.get("/api/hooks/import/key").status_code == 401
    assert api.post("/api/hooks/import/key").status_code == 401


def test_lockout_after_bad_keys(hook):
    c = hook["client"]
    for _ in range(10):
        assert post(c, {"path": "/x"}, key="incorrecta").status_code == 401
    assert post(c, {"path": "/x"}, key=hook["key"]).status_code == 429


def test_regenerate_invalidates_old_key(hook):
    c = hook["client"]
    new = c.post("/api/hooks/import/key").json()["key"]
    assert new != hook["key"]
    assert post(c, {"eventType": "Test"}, key=hook["key"]).status_code == 401
    assert post(c, {"eventType": "Test"}, key=new).status_code == 202


def test_lidarr_test_event(hook):
    r = post(hook["client"], {"eventType": "Test", "instanceName": "Lidarr"}, key=hook["key"])
    assert r.status_code == 202 and r.json()["folders"] == []
    hist = hook["client"].get("/api/history").json()["items"]
    assert any(h["event"] == "import_hook_test" for h in hist)


def test_lidarr_import_scans_only_that_folder(hook, env):
    music = env["music"]
    make_tone(music / "Otro" / "Viejo" / "01 - Queda.mp3")
    make_tone(music / "Otro" / "Viejo" / "02 - Se borra.mp3", freq=550)
    full_scan()
    (music / "Otro" / "Viejo" / "02 - Se borra.mp3").unlink()  # borrada fuera del aviso

    make_tone(music / "Artista" / "Disco" / "01 - Nueva.flac", freq=660)
    make_tone(music / "Artista" / "Disco" / "02 - Otra.flac", freq=770)
    r = post(hook["client"], lidarr_download("Artista/Disco/01 - Nueva.flac", "Artista/Disco/02 - Otra.flac"),
             key=hook["key"])
    assert r.status_code == 202, r.text
    assert r.json()["folders"] == ["Artista/Disco"]
    res = flush()
    assert res["new"] == 2 and res["missing"] == 0 and res["queued"] == 2
    t = track_by_path("Artista/Disco/01 - Nueva.flac")
    assert t is not None and [j["type"] for j in jobs_for(t["id"])] == ["lookup"]
    # La borrada fuera de la carpeta del aviso sigue sin marcarse (eso lo hace el escaneo completo)
    assert track_by_path("Otro/Viejo/02 - Se borra.mp3")["missing"] == 0
    # El aviso no cuenta como escaneo completo (horario y «Último escaneo» intactos)
    from app.db import get_conn
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM scan_history").fetchone()[0] == 1
    hist = hook["client"].get("/api/history").json()["items"]
    assert any(h["event"] == "import_scan" for h in hist)


def test_upgrade_requeues_track(hook, env):
    music = env["music"]
    f = make_tone(music / "Artista" / "Disco" / "01 - Tema.mp3")
    full_scan()
    t = track_by_path("Artista/Disco/01 - Tema.mp3")
    from app.db import get_conn
    with get_conn() as conn:
        conn.execute("UPDATE jobs SET status='completed' WHERE track_id=?", (t["id"],))
        conn.execute("UPDATE tracks SET lyrics_state='none' WHERE id=?", (t["id"],))
    make_tone(f, seconds=13.0, freq=880)  # mejor versión, mismo nombre
    r = post(hook["client"], lidarr_download("Artista/Disco/01 - Tema.mp3", upgrade=True), key=hook["key"],
             how="header")
    assert r.status_code == 202
    res = flush()
    assert res["modified"] == 1 and res["queued"] == 1
    assert track_by_path("Artista/Disco/01 - Tema.mp3")["id"] == t["id"]


def test_rename_keeps_track(hook, env):
    music = env["music"]
    make_tone(music / "Artista" / "Disco" / "1 tema.mp3")
    full_scan()
    t = track_by_path("Artista/Disco/1 tema.mp3")
    (music / "Artista" / "Disco (2001)").mkdir()
    shutil.move(music / "Artista" / "Disco" / "1 tema.mp3", music / "Artista" / "Disco (2001)" / "01 - Tema.mp3")
    payload = {"eventType": "Rename", "artist": {"path": LIDARR_ROOT + "/Artista"},
               "renamedTrackFiles": [{"path": f"{LIDARR_ROOT}/Artista/Disco (2001)/01 - Tema.mp3",
                                      "previousPath": f"{LIDARR_ROOT}/Artista/Disco/1 tema.mp3"}]}
    r = post(hook["client"], payload, key=hook["key"], how="query")
    assert r.status_code == 202
    assert r.json()["folders"] == ["Artista/Disco", "Artista/Disco (2001)"]
    res = flush()
    assert res["moved"] == 1 and res["new"] == 0 and res["missing"] == 0
    moved = track_by_path("Artista/Disco (2001)/01 - Tema.mp3")
    assert moved["id"] == t["id"]


def test_generic_paths_and_outside(hook, env):
    music = env["music"]
    make_tone(music / "Suelto" / "a.ogg")
    r = post(hook["client"], {"paths": [str(music / "Suelto"), "/otra/ruta/x.mp3", "/data/media/music/../../etc"]},
             key=hook["key"])
    assert r.status_code == 202
    body = r.json()
    assert body["folders"] == ["Suelto"]
    assert "/otra/ruta/x.mp3" in body["ignored"] and len(body["ignored"]) == 2
    assert flush()["new"] == 1
    hist = hook["client"].get("/api/history").json()["items"]
    assert any(h["event"] == "import_hook_ignored" for h in hist)


def test_bad_payloads(hook):
    c, key = hook["client"], hook["key"]
    headers = {"authorization": "Basic " + base64.b64encode(f"x:{key}".encode()).decode(),
               "content-type": "application/json"}
    assert c.post("/api/hooks/import", content=b"{no es json", headers=headers).status_code == 400
    assert c.post("/api/hooks/import", content=b"[1,2]", headers=headers).status_code == 400
    r = post(c, {"eventType": "Grab"}, key=key)  # sin rutas: no hace nada
    assert r.status_code == 202 and r.json()["folders"] == []
    assert flush() is None


def test_map_path_unit(env):
    from app import import_hook
    music = str(env["music"])
    assert import_hook.map_path(music + "/A/b.mp3", []) == "A/b.mp3"
    assert import_hook.map_path("/data/music/A/b.mp3", ["/data/music"]) == "A/b.mp3"
    assert import_hook.map_path("/data/musicx/A/b.mp3", ["/data/music"]) is None
    assert import_hook.map_path("/data/music", ["/data/music"]) == ""
    assert import_hook.map_path("/data/music/../x", ["/data/music"]) is None
    assert import_hook.map_path("", ["/data/music"]) is None


# ---------------------------------------------------------------- instrumentales

def tag(path, **kw):
    import mutagen
    f = mutagen.File(str(path), easy=True)
    if f.tags is None:
        f.add_tags()
    for k, v in kw.items():
        f[k] = v
    f.save()
    return path


def test_metadata_reason_unit():
    from app import instrumental
    from app.i18n import plain
    words = ["instrumental", "karaoke", "inst.", "off vocal"]
    genres = ["Instrumental", "Classical", "Ambient"]
    r = instrumental.metadata_reason

    def check(title, g=()):
        return r(title, list(g), words, genres)

    assert "instrumental" in plain(check("Sal y cobre (Instrumental)"))
    assert check("Song - Karaoke Version")
    assert check("Tema (Inst.)")
    assert check("Off Vocal Mix")
    assert check("Instrumentality") is None
    assert check("Mi canción") is None
    assert "Classical" in plain(check("Adagio", ["Classical"]))
    assert check("Adagio", ["classical"])
    assert check("Rock", ["Rock", "Pop"]) is None
    assert r("Tema (Instrumental)", [], [], []) is None  # listas vacías: desactivado


def _lookup_only(env, name, **tags):
    from app import scanner, settings_store
    from app.db import get_conn, transaction
    from .conftest import run_pending_lookups
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, {"lrclib_enabled": False})
    f = make_tone(env["music"] / name, freq=330)
    tag(f, **tags)
    scanner.run_scan()
    run_pending_lookups()
    return track_by_path(name)


def test_instrumental_by_title_goes_to_review(authed, env):
    t = _lookup_only(env, "Banda/01 - Puerto (Instrumental).mp3", title="Puerto (Instrumental)", artist="Banda")
    assert t["lyrics_state"] == "review"
    jobs = jobs_for(t["id"])
    assert [j["type"] for j in jobs] == ["lookup"] and jobs[0]["status"] == "review"
    items = authed.get("/api/review").json()["items"]
    item = next(i for i in items if i["id"] == t["id"])
    assert "instrumental" in item["review_reason"]
    # Re-transcribir desde Revisión salta la comprobación en el worker
    r = authed.post(f"/api/tracks/{t['id']}/reprocess", json={"mode": "transcribe"})
    assert r.status_code == 200, r.text
    from app.db import get_conn
    with get_conn() as conn:
        payload = conn.execute("SELECT payload FROM jobs WHERE id=?", (r.json()["job_id"],)).fetchone()[0]
    import json
    assert json.loads(payload) == {"force_voice": True}


def test_instrumental_by_genre(env):
    t = _lookup_only(env, "Orquesta/01 - Adagio.flac", title="Adagio", genre="Classical")
    assert t["lyrics_state"] == "review"


def test_instrumental_detection_off_transcribes(env):
    from app import settings_store
    from app.db import get_conn, transaction
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, {"instrumental_detection": False})
    t = _lookup_only(env, "Banda/02 - Faro (Instrumental).mp3", title="Faro (Instrumental)")
    assert [j["type"] for j in jobs_for(t["id"])] == ["lookup", "transcribe"]


def test_claim_passes_force_voice_and_setting(env, internal):
    from app import queue
    from app.db import get_conn, transaction
    t = _lookup_only(env, "Banda/03 - Ola (Karaoke).mp3", title="Ola (Karaoke)")
    with get_conn() as conn, transaction(conn):
        jid = queue.enqueue(conn, t["id"], "transcribe", payload={"force_voice": True})
    assert jid
    job = internal.post("/internal/jobs/claim", json={"worker_id": "w1"}).json()["job"]
    assert job["id"] == jid and job["force_voice"] is True
    assert job["settings"]["instrumental_detection"] is True


def test_genres_are_read(env):
    from app.metadata import read_metadata
    f = tag(make_tone(env["music"] / "g.mp3"), genre="Rock/Pop")
    assert read_metadata(f).genres == ["Rock", "Pop"]
    f = tag(make_tone(env["music"] / "g.ogg"), genre=["Ambient"])
    assert read_metadata(f).genres == ["Ambient"]


# ---------------------------------------------------------------- letras dentro del archivo

LRC_TEXT = "\n".join(f"[00:{s:02d}.00]línea número {i} con ñandú" for i, s in enumerate(range(1, 11), 1)) + "\n"


def audio_md5(path):
    """Huella del audio decodificado: demuestra que solo cambiaron las etiquetas."""
    import subprocess
    out = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a", "-f", "md5", "-"],
                         capture_output=True, text=True, check=True).stdout
    return out.strip()


def _embed_on():
    from app import settings_store
    from app.db import get_conn, transaction
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, {"embed_lyrics_enabled": True, "lrclib_enabled": False,
                                       "auto_transcribe": False})


def _track_with_lrc(env, rel, freq=440):
    from app import scanner
    from .conftest import run_pending_lookups
    f = make_tone(env["music"] / rel, freq=freq)
    f.with_suffix(".lrc").write_text(LRC_TEXT, encoding="utf-8")
    scanner.run_scan()
    run_pending_lookups()
    t = track_by_path(rel)
    assert t["lyrics_state"] == "synced" and t["has_external_lrc"] == 1
    return f, t


def run_embed():
    from app import embed
    from app.db import get_conn
    with get_conn() as conn:
        return embed.run_pending(conn)


def embed_row(track_id):
    from app.db import get_conn
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM embedded_lyrics WHERE track_id=?", (track_id,)).fetchone()
        return dict(r) if r else None


def set_lyrics_tag(path, text):
    """Simula una letra puesta por otra aplicación (escribe la etiqueta directamente)."""
    import mutagen
    from app import embed
    f = mutagen.File(str(path))
    embed._write_tag(f, embed.kind_for(str(path)), text)
    f.save()


def read_lyrics_tag(path):
    import mutagen
    from app import embed
    return embed.read_tag(mutagen.File(str(path)), embed.kind_for(str(path)))


@pytest.mark.parametrize("ext", ["mp3", "flac", "ogg", "opus", "m4a", "wav", "wma"])
def test_embed_each_format(authed, env, ext):
    from app import scanner
    from app.metadata import read_metadata
    _embed_on()
    f, t = _track_with_lrc(env, f"Banda/Disco/01 - Tema.{ext}")
    before_audio = audio_md5(f)
    lrc_before = f.with_suffix(".lrc").read_bytes()
    r = authed.post("/api/tracks/actions", json={"ids": [t["id"]], "action": "embed"})
    assert r.status_code == 200 and r.json()["created"] == 1, r.text
    assert run_embed() == 1
    row = embed_row(t["id"])
    assert row["status"] == "written", row
    assert read_lyrics_tag(f).strip() == LRC_TEXT.strip()
    assert read_metadata(f).embedded.synced  # el lector de Orquestarr la reconoce
    assert audio_md5(f) == before_audio  # el audio no cambió
    assert f.with_suffix(".lrc").read_bytes() == lrc_before  # el .lrc se mantiene
    assert not [p for p in f.parent.iterdir() if ".orqtmp-" in p.name]  # sin temporales
    # El escaneo no la toma como modificada
    res = scanner.run_scan()
    assert res["modified"] == 0 and res["unchanged"] == 1
    # Volver a encolar no reescribe (ya tiene esa letra)
    mtime = f.stat().st_mtime_ns
    authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "write"})
    run_embed()
    assert f.stat().st_mtime_ns == mtime and embed_row(t["id"])["status"] == "written"


def test_embed_aac_unsupported(authed, env):
    _embed_on()
    f, t = _track_with_lrc(env, "Banda/raw.aac")
    r = authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "write"})
    assert r.status_code == 409
    r = authed.post("/api/tracks/actions/preview", json={"ids": [t["id"]], "action": "embed"})
    assert r.json()["eligible"] == 0


def test_embed_disabled_by_default(authed, env):
    from app import settings_store
    from app.db import get_conn, transaction
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, {"lrclib_enabled": False, "auto_transcribe": False})
    f, t = _track_with_lrc(env, "Banda/a.mp3")
    with get_conn() as conn:
        assert settings_store.get(conn, "embed_lyrics_enabled") is False
    assert authed.post("/api/tracks/actions", json={"ids": [t["id"]], "action": "embed"}).status_code == 409
    assert authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "write"}).status_code == 409
    assert authed.post("/api/embedded-lyrics/queue-existing").status_code == 409
    assert embed_row(t["id"]) is None and read_lyrics_tag(f) is None


def test_embed_auto_after_saving_lrc(authed, env, fake_lrclib):
    from app import scanner, settings_store
    from app.db import get_conn, transaction
    from .conftest import run_pending_lookups
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, {"embed_lyrics_enabled": True, "auto_transcribe": False})
    f = make_tone(env["music"] / "Banda" / "Disco" / "02 - Faro.flac", freq=520)
    tag(f, title="Faro", artist="Banda", album="Disco")
    fake_lrclib.add(title="Faro", artist="Banda", album="Disco", duration=12.0, synced=LRC_TEXT)
    scanner.run_scan()
    run_pending_lookups(fake_lrclib)
    t = track_by_path("Banda/Disco/02 - Faro.flac")
    assert t["lyrics_state"] == "synced"
    assert embed_row(t["id"])["status"] == "pending" and embed_row(t["id"])["trigger"] == "auto"
    run_embed()
    assert embed_row(t["id"])["status"] == "written"
    assert "línea número 1" in read_lyrics_tag(f)


def test_embed_foreign_needs_confirm_backup_and_restore(authed, env):
    import json
    from app import embed
    from app.config import get_config
    from .conftest import sha256
    _embed_on()
    f, t = _track_with_lrc(env, "Banda/Disco/03 - Ola.mp3")
    set_lyrics_tag(f, "Letra que puso otra persona")
    original = sha256(f)
    authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "write"})
    run_embed()
    row = embed_row(t["id"])
    assert row["status"] == "needs_confirm"
    assert sha256(f) == original  # sin confirmación no se toca
    ov = authed.get("/api/embedded-lyrics").json()
    assert ov["counts"]["needs_confirm"] == 1 and ov["items"][0]["track_id"] == t["id"]
    # Confirmar (reemplazar)
    assert authed.post("/api/embedded-lyrics/confirm-all").json()["queued"] == 1
    run_embed()
    row = embed_row(t["id"])
    assert row["status"] == "written" and row["backup_file"]
    assert read_lyrics_tag(f).strip() == LRC_TEXT.strip()
    backup = json.loads((get_config().backups_dir / row["backup_file"]).read_text())
    assert backup["value"] == "Letra que puso otra persona" and backup["tag"] == "ID3:USLT"
    # Una nueva versión del .lrc reemplaza la letra de Orquestarr sin pedir confirmación
    f.with_suffix(".lrc").write_text(LRC_TEXT.replace("ñandú", "cóndor"), encoding="utf-8")
    authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "write"})
    run_embed()
    assert embed_row(t["id"])["status"] == "written" and "cóndor" in read_lyrics_tag(f)
    assert embed_row(t["id"])["backup_file"] == row["backup_file"]  # se conserva el respaldo del original
    # Restaurar la letra anterior
    r = authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "restore"})
    assert r.status_code == 200
    run_embed()
    assert embed_row(t["id"])["status"] == "restored"
    assert read_lyrics_tag(f) == "Letra que puso otra persona"
    assert authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "restore"}).status_code == 409
    hist = [h["event"] for h in authed.get("/api/history").json()["items"]]
    assert {"embed_needs_confirm", "embed_written", "embed_restored"} <= set(hist)
    assert embed.kind_for("x.aac") is None


def test_embed_restore_without_previous_removes_tag(authed, env):
    _embed_on()
    f, t = _track_with_lrc(env, "Banda/04.flac")
    authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "write"})
    run_embed()
    assert read_lyrics_tag(f)
    authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "restore"})
    # La restauración funciona aunque la opción se haya desactivado después
    from app import settings_store
    from app.db import get_conn, transaction
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, {"embed_lyrics_enabled": False})
    run_embed()
    assert embed_row(t["id"])["status"] == "restored" and read_lyrics_tag(f) is None


def test_embed_restore_refuses_if_changed_later(authed, env):
    _embed_on()
    f, t = _track_with_lrc(env, "Banda/05.mp3")
    authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "write"})
    run_embed()
    set_lyrics_tag(f, "La edité yo después")
    authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "restore"})
    run_embed()
    assert embed_row(t["id"])["status"] == "error"
    assert read_lyrics_tag(f) == "La edité yo después"


def test_embed_verify_failure_keeps_original(authed, env, monkeypatch):
    from app import embed
    from .conftest import sha256
    _embed_on()
    f, t = _track_with_lrc(env, "Banda/06.ogg")
    original = sha256(f)
    real = embed.read_tag
    calls = {"n": 0}

    def flaky(fobj, kind):
        calls["n"] += 1
        return "otra cosa" if calls["n"] >= 2 else real(fobj, kind)  # falla la comprobación de la copia

    monkeypatch.setattr(embed, "read_tag", flaky)
    authed.post(f"/api/tracks/{t['id']}/embedded-lyrics", json={"action": "write"})
    run_embed()
    row = embed_row(t["id"])
    assert row["status"] == "error" and row["message"]
    assert sha256(f) == original
    assert not [p for p in f.parent.iterdir() if ".orqtmp-" in p.name]


def test_embed_queue_existing(authed, env):
    _embed_on()
    _track_with_lrc(env, "A/1.mp3", freq=300)
    _track_with_lrc(env, "A/2.flac", freq=310)
    _track_with_lrc(env, "A/3.aac", freq=320)
    r = authed.post("/api/embedded-lyrics/queue-existing")
    assert r.status_code == 200 and r.json()["queued"] == 2
    assert run_embed() == 2
    assert authed.get("/api/embedded-lyrics").json()["counts"]["written"] == 2
    assert authed.post("/api/embedded-lyrics/queue-existing").json()["queued"] == 0
