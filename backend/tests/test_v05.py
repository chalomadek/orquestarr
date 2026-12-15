"""0.5.0: Revisión con selección múltiple, omitir canciones y comparar con el .lrc existente."""
from app import pipeline, queue, scanner, settings_store
from app.db import get_conn, transaction

from .conftest import jobs_for, make_tone, track_by_path
from .test_pipeline import SYNCED, tag_mp3

def _set(**kw):
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, kw)


def _review_track(env, fake, name, *, existing_lrc=None):
    p = make_tone(env["music"] / f"{name}.mp3")
    tag_mp3(p, name.capitalize(), "Art")
    if existing_lrc is not None:
        (env["music"] / f"{name}.lrc").write_text(existing_lrc)
    return p


def _scan_and_lookup(fake):
    """Escanea y deja cada canción con una letra sincronizada nueva en Revisión."""
    _set(lrclib_enabled=False)
    scanner.run_scan()
    with get_conn() as conn, transaction(conn):
        conn.execute("UPDATE jobs SET status='cancelled' WHERE status='pending'")
    with get_conn() as conn:
        for t in conn.execute("SELECT * FROM tracks").fetchall():
            pipeline.store_synced(conn, dict(t), SYNCED, "lrclib_synced", job_id=None, force_review="prueba")


def test_bulk_approve_skips_tracks_with_existing_lrc(env, authed, fake_lrclib):
    original = "archivo del usuario, no es LRC\n"
    _review_track(env, fake_lrclib, "uno")
    _review_track(env, fake_lrclib, "dos")
    _review_track(env, fake_lrclib, "tres", existing_lrc=original)
    _scan_and_lookup(fake_lrclib)
    ids = [track_by_path(f"{n}.mp3")["id"] for n in ("uno", "dos", "tres")]
    assert {track_by_path(f"{n}.mp3")["lyrics_state"] for n in ("uno", "dos")} == {"review"}
    assert track_by_path("tres.mp3")["lyrics_state"] in ("review", "conflict")

    r = authed.post("/api/review/actions", json={"ids": ids, "action": "approve"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["done"] == 2
    assert sum(body["skipped"].values()) == 1
    assert (env["music"] / "uno.lrc").exists() and (env["music"] / "dos.lrc").exists()
    assert (env["music"] / "tres.lrc").read_text() == original  # nunca se sobrescribe en lote
    assert track_by_path("uno.mp3")["lyrics_state"] == "synced"
    assert track_by_path("tres.mp3")["lyrics_state"] in ("review", "conflict")
    assert len(authed.get("/api/review").json()["items"]) == 1


def test_existing_lrc_compare_and_keep(env, authed, fake_lrclib):
    original = "[00:01.00]Uno viejo\n[00:03.00]Dos viejo\n"
    _review_track(env, fake_lrclib, "cmp", existing_lrc=original)
    _scan_and_lookup(fake_lrclib)
    tid = track_by_path("cmp.mp3")["id"]

    r = authed.get(f"/api/tracks/{tid}/lrc-file").json()
    assert r["exists"] and r["content"] == original and r["name"] == "cmp.lrc" and r["synced"]

    assert authed.post(f"/api/tracks/{tid}/keep-existing").status_code == 200
    t = track_by_path("cmp.mp3")
    assert t["lyrics_state"] == "synced"
    assert (env["music"] / "cmp.lrc").read_text() == original
    assert authed.get("/api/review").json()["total"] == 0


def test_lrc_file_absent(env, authed, fake_lrclib):
    _review_track(env, fake_lrclib, "sin")
    _scan_and_lookup(fake_lrclib)
    tid = track_by_path("sin.mp3")["id"]
    assert authed.get(f"/api/tracks/{tid}/lrc-file").json() == {"exists": False}
    assert authed.post(f"/api/tracks/{tid}/keep-existing").status_code == 409


def test_bulk_discard_and_reprocess(env, authed, fake_lrclib):
    for n in ("a", "b"):
        _review_track(env, fake_lrclib, n)
    _scan_and_lookup(fake_lrclib)
    a, b = (track_by_path(f"{n}.mp3")["id"] for n in ("a", "b"))
    r = authed.post("/api/review/actions", json={"ids": [a], "action": "discard"}).json()
    assert r["done"] == 1
    assert track_by_path("a.mp3")["lyrics_state"] == "none"
    r = authed.post("/api/review/actions", json={"ids": [b, b], "action": "transcribe"}).json()
    assert r["done"] == 1
    assert [j["type"] for j in jobs_for(b) if j["status"] == "pending"] == ["transcribe"]
    r = authed.post("/api/review/actions", json={"ids": [b], "action": "lookup"}).json()
    assert r["done"] == 0 and r["skipped"] == {"ya tiene un trabajo activo": 1}


def test_skip_survives_file_changes_and_blocks_jobs(env, authed, fake_lrclib):
    p = _review_track(env, fake_lrclib, "inst")
    _scan_and_lookup(fake_lrclib)
    tid = track_by_path("inst.mp3")["id"]
    r = authed.post("/api/review/actions", json={"ids": [tid], "action": "skip"}).json()
    assert r["done"] == 1
    t = track_by_path("inst.mp3")
    assert t["skipped"] == 1 and t["lyrics_state"] == "instrumental"
    assert authed.get("/api/review").json()["total"] == 0

    # Cambiar las etiquetas del archivo no lo vuelve a poner en la cola.
    tag_mp3(p, "Inst nuevo título", "Art")
    scanner.run_scan()
    t = track_by_path("inst.mp3")
    assert t["lyrics_state"] == "instrumental" and t["skipped"] == 1
    assert not [j for j in jobs_for(tid) if j["status"] in queue.ACTIVE]

    # Ni las acciones masivas de Biblioteca ni el reproceso individual lo encolan.
    r = authed.post("/api/tracks/actions", json={"ids": [tid], "action": "transcribe"}).json()
    assert r["created"] == 0
    assert authed.post(f"/api/tracks/{tid}/reprocess", json={"mode": "lookup"}).status_code == 409
    prev = authed.post("/api/tracks/actions/preview", json={"ids": [tid], "action": "lookup"}).json()
    assert prev["omitted"] == 1

    # Filtro «Omitidas» y quitar la omisión.
    lst = authed.get("/api/tracks", params={"state": "skipped"}).json()
    assert [x["id"] for x in lst["items"]] == [tid]
    r = authed.post("/api/tracks/actions", json={"ids": [tid], "action": "unskip"}).json()
    assert r["created"] == 1
    t = track_by_path("inst.mp3")
    assert t["skipped"] == 0 and t["lyrics_state"] == "unchecked"
    assert [j["type"] for j in jobs_for(tid) if j["status"] == "pending"] == ["lookup"]


def test_skip_cancels_pending_jobs(env, authed):
    _set(lrclib_enabled=False)
    make_tone(env["music"] / "p.mp3")
    scanner.run_scan()
    tid = track_by_path("p.mp3")["id"]
    assert [j["status"] for j in jobs_for(tid)] == ["pending"]
    assert authed.post(f"/api/tracks/{tid}/skip").status_code == 200
    assert [j["status"] for j in jobs_for(tid)] == ["cancelled"]
    assert track_by_path("p.mp3")["lyrics_state"] == "instrumental"


def test_old_instrumental_endpoint_still_works(env, authed):
    _set(lrclib_enabled=False)
    make_tone(env["music"] / "old.mp3")
    scanner.run_scan()
    tid = track_by_path("old.mp3")["id"]
    assert authed.post(f"/api/tracks/{tid}/instrumental").status_code == 200
    assert track_by_path("old.mp3")["skipped"] == 1


def test_migration_marks_manual_instrumentals_as_skipped(env):
    with get_conn() as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tracks)")}
        assert "skipped" in cols
        assert conn.execute("SELECT version FROM schema_migrations WHERE version='002_skipped'").fetchone()


def test_normalize_drops_exact_duplicates_only():
    from app.lyrics import lrc
    p = lrc.parse("[00:01.00][00:01.00]Uno\n[00:03.00]Coro\n[00:09.00]Coro\n[00:03.00]Coro\n")
    out = lrc.normalize_lines(p.lines)
    assert [(ln.time, ln.text) for ln in out] == [(1.0, "Uno"), (3.0, "Coro"), (9.0, "Coro")]


def test_review_save_with_repeated_timestamps_writes_each_line_once(env, authed):
    _set(lrclib_enabled=False)
    make_tone(env["music"] / "dup.mp3")
    scanner.run_scan()
    tid = track_by_path("dup.mp3")["id"]
    body = {"track_id": tid, "content": "[00:01.00][00:01.00]Uno\n[00:03.00][00:03.00]Dos\n[00:05.00]Tres\n"}
    assert authed.post("/api/review/save", json=body).status_code == 200
    lines = [x for x in (env["music"] / "dup.lrc").read_text().splitlines() if x.startswith("[00:0")]
    assert lines == ["[00:01.00]Uno", "[00:03.00]Dos", "[00:05.00]Tres"]


def test_dedupe_lrc_keeps_everything_but_exact_repeats():
    from app.api.maintenance import dedupe_lrc
    text = ("[ar:Art]\n[ti:Tema]\n\n[00:01.00]Uno\n[00:01.00]Uno\n[00:03.00]Coro\n[00:03.00]Coro\n"
            "[00:09.00]Coro\n[00:10.00][00:20.00]Doble\n[00:10.00][00:20.00]Doble\n")
    new, removed, timed = dedupe_lrc(text)
    assert removed == 3 and timed == 7
    assert new == "[ar:Art]\n[ti:Tema]\n\n[00:01.00]Uno\n[00:03.00]Coro\n[00:09.00]Coro\n[00:10.00][00:20.00]Doble\n"
    assert dedupe_lrc(new) == (new, 0, 4)


def test_repair_duplicate_lrc_only_when_asked_and_with_backup(env, authed):
    _set(lrclib_enabled=False)
    dup = "[ar:Art]\n[00:01.00]Uno\n[00:01.00]Uno\n[00:03.00]Dos\n[00:03.00]Dos\n[00:05.00]Tres\n[00:05.00]Tres\n"
    ok = "[00:01.00]Uno\n[00:03.00]Dos\n[00:05.00]Tres\n"
    for n, content in (("d1", dup), ("d2", dup), ("ok", ok)):
        make_tone(env["music"] / f"{n}.mp3")
        (env["music"] / f"{n}.lrc").write_text(content)
    scanner.run_scan()
    found = authed.get("/api/maintenance/duplicate-lrc").json()
    assert found["checked"] == 3
    assert sorted(x["lrc_path"] for x in found["items"]) == ["d1.lrc", "d2.lrc"]
    assert all(x["duplicates"] == 3 and x["lines"] == 6 for x in found["items"])
    # Buscar no modifica nada.
    assert (env["music"] / "d1.lrc").read_text() == dup

    d1 = track_by_path("d1.mp3")["id"]
    r = authed.post("/api/maintenance/duplicate-lrc/repair", json={"track_ids": [d1]}).json()
    assert r["repaired"] == 1 and r["removed_lines"] == 3
    assert (env["music"] / "d1.lrc").read_text() == "[ar:Art]\n" + ok
    assert (env["music"] / "d2.lrc").read_text() == dup  # no se pidió
    backups = list((env["data"] / "backups" / "lrc").rglob("d1.lrc"))
    assert len(backups) == 1 and backups[0].read_text() == dup
    # Repetir la reparación no vuelve a escribir.
    r = authed.post("/api/maintenance/duplicate-lrc/repair", json={"track_ids": [d1]}).json()
    assert r["repaired"] == 0 and r["unchanged"] == 1
    assert [x["lrc_path"] for x in authed.get("/api/maintenance/duplicate-lrc").json()["items"]] == ["d2.lrc"]
