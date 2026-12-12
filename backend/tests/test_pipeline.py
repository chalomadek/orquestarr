"""Escenarios obligatorios del pipeline (1-14) a nivel de backend."""
from mutagen.flac import FLAC
from mutagen.id3 import ID3, SYLT, TIT2, TPE1, USLT, Encoding

from app import queue, scanner
from app.db import get_conn, transaction
from app import settings_store

from .conftest import jobs_for, make_tone, run_pending_lookups, sha256, track_by_path

SYNCED = "[00:01.00]Uno\n[00:03.00]Dos\n[00:05.00]Tres\n[00:08.00]Cuatro\n"


def set_settings(**kw):
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, kw)


def tag_mp3(path, title, artist, uslt=None, sylt=None):
    tags = ID3()
    tags.add(TIT2(encoding=Encoding.UTF8, text=title))
    tags.add(TPE1(encoding=Encoding.UTF8, text=artist))
    if uslt:
        tags.add(USLT(encoding=Encoding.UTF8, lang="spa", desc="", text=uslt))
    if sylt:
        tags.add(SYLT(encoding=Encoding.UTF8, lang="spa", format=2, type=1, desc="", text=sylt))
    tags.save(str(path))


def test_01_embedded_synced(env):
    set_settings(lrclib_enabled=False)
    p = make_tone(env["music"] / "A" / "emb.mp3")
    tag_mp3(p, "Emb", "Art", sylt=[("Uno", 1000), ("Dos", 3000), ("Tres", 5000), ("Cuatro", 8000)])
    scanner.run_scan()
    run_pending_lookups()
    t = track_by_path("A/emb.mp3")
    assert t["lyrics_state"] == "synced" and t["lyrics_source"] == "embedded_synced"
    assert not (env["music"] / "A" / "emb.lrc").exists()  # no se exporta por defecto


def test_01b_embedded_plain_goes_to_align(env):
    set_settings(lrclib_enabled=False)
    p = make_tone(env["music"] / "emb_plain.flac")
    f = FLAC(str(p))
    f["title"], f["artist"], f["lyrics"] = "Plana", "Art", "línea uno\nlínea dos"
    f.save()
    scanner.run_scan()
    run_pending_lookups()
    t = track_by_path("emb_plain.flac")
    jobs = jobs_for(t["id"])
    assert [j["type"] for j in jobs] == ["lookup", "align"]
    assert jobs[-1]["status"] == "pending" and t["lyrics_state"] == "processing"


def test_02_external_lrc(env):
    set_settings(lrclib_enabled=False)
    make_tone(env["music"] / "ext.ogg")
    (env["music"] / "ext.lrc").write_text(SYNCED)
    scanner.run_scan()
    run_pending_lookups()
    t = track_by_path("ext.ogg")
    assert t["lyrics_state"] == "synced" and t["lyrics_source"] == "external_lrc"


def test_02b_invalid_external_lrc_not_accepted(env, fake_lrclib):
    make_tone(env["music"] / "bad.mp3")
    tag_mp3(env["music"] / "bad.mp3", "Bad", "Art")
    (env["music"] / "bad.lrc").write_text("[00:01.00]a\n[09:00.00]b\n")  # excede duración
    fake_lrclib.add(title="Bad", artist="Art", duration=12.0, synced=SYNCED, plain="Uno")
    scanner.run_scan()
    run_pending_lookups(fake_lrclib)
    t = track_by_path("bad.mp3")
    # Nunca se sobrescribe: queda en revisión y el archivo original intacto.
    assert t["lyrics_state"] == "review"
    assert (env["music"] / "bad.lrc").read_text() == "[00:01.00]a\n[09:00.00]b\n"


def test_03_lrclib_synced_written(env, fake_lrclib):
    p = make_tone(env["music"] / "Artist" / "song.mp3")
    tag_mp3(p, "Song", "Artist")
    before = sha256(p)
    fake_lrclib.add(title="Song", artist="Artist", duration=12.0, synced=SYNCED, plain="Uno\nDos")
    scanner.run_scan()
    assert run_pending_lookups(fake_lrclib) == ["completed"]
    t = track_by_path("Artist/song.mp3")
    assert t["lyrics_state"] == "synced" and t["lyrics_source"] == "lrclib_synced"
    lrc_file = env["music"] / "Artist" / "song.lrc"
    assert lrc_file.exists() and "[00:03.00]Dos" in lrc_file.read_text()
    assert sha256(p) == before  # 12. audio intacto


def test_04_lrclib_plain_enqueues_align(env, fake_lrclib):
    p = make_tone(env["music"] / "plain.m4a")
    from mutagen.mp4 import MP4
    m = MP4(str(p))
    m["\xa9nam"], m["\xa9ART"] = "Plain Song", "Someone"
    m.save()
    fake_lrclib.add(title="Plain Song", artist="Someone", duration=12.0, plain="hola\nmundo")
    scanner.run_scan()
    run_pending_lookups(fake_lrclib)
    t = track_by_path("plain.m4a")
    jobs = jobs_for(t["id"])
    assert jobs[-1]["type"] == "align" and jobs[-1]["status"] == "pending"


def test_05_no_lyrics_enqueues_transcribe(env, fake_lrclib):
    p = make_tone(env["music"] / "nada.wav")
    scanner.run_scan()
    run_pending_lookups(fake_lrclib)
    t = track_by_path("nada.wav")
    assert jobs_for(t["id"])[-1]["type"] == "transcribe"


def test_05b_instrumental_from_lrclib(env, fake_lrclib):
    p = make_tone(env["music"] / "inst.mp3")
    tag_mp3(p, "Inst", "Band")
    fake_lrclib.add(title="Inst", artist="Band", duration=12.0, instrumental=True)
    scanner.run_scan()
    run_pending_lookups(fake_lrclib)
    t = track_by_path("inst.mp3")
    assert t["lyrics_state"] == "instrumental"
    assert [j["type"] for j in jobs_for(t["id"])] == ["lookup"]


def test_lrclib_down_retries_later(env, fake_lrclib):
    p = make_tone(env["music"] / "x.mp3")
    tag_mp3(p, "X", "Y")
    fake_lrclib.fail = True
    scanner.run_scan()
    assert run_pending_lookups(fake_lrclib) == ["pending"]
    job = jobs_for(track_by_path("x.mp3")["id"])[0]
    assert job["status"] == "pending" and job["not_before"] and "LRCLIB" in job["error"]


def test_09_moved_and_deleted(env):
    set_settings(lrclib_enabled=False, auto_transcribe=False)
    p = make_tone(env["music"] / "old" / "m.mp3")
    tag_mp3(p, "Moved", "Art")
    (env["music"] / "old" / "m.lrc").write_text(SYNCED)
    d = make_tone(env["music"] / "del.mp3", freq=880)
    scanner.run_scan()
    run_pending_lookups()
    tid = track_by_path("old/m.mp3")["id"]
    (env["music"] / "new").mkdir()
    p.rename(env["music"] / "new" / "m.mp3")
    (env["music"] / "old" / "m.lrc").rename(env["music"] / "new" / "m.lrc")
    d.unlink()
    res = scanner.run_scan()
    assert res["moved"] == 1 and res["missing"] == 1
    moved = track_by_path("new/m.mp3")
    assert moved["id"] == tid and moved["lyrics_state"] == "synced"
    assert track_by_path("old/m.mp3") is None
    assert track_by_path("del.mp3")["missing"] == 1


def test_incremental_scan_skips_unchanged(env):
    set_settings(lrclib_enabled=False)
    make_tone(env["music"] / "a.mp3")
    r1 = scanner.run_scan()
    r2 = scanner.run_scan()
    assert r1["new"] == 1 and r2["unchanged"] == 1 and r2["new"] == 0 and r2["modified"] == 0


def test_11_13_conflict_never_overwrites(env, fake_lrclib):
    p = make_tone(env["music"] / "c.mp3")
    tag_mp3(p, "Conf", "Art")
    original = "este archivo lo creó el usuario y no es LRC\n"
    (env["music"] / "c.lrc").write_text(original)
    fake_lrclib.add(title="Conf", artist="Art", duration=12.0, synced=SYNCED)
    scanner.run_scan()
    run_pending_lookups(fake_lrclib)
    assert (env["music"] / "c.lrc").read_text() == original
    t = track_by_path("c.mp3")
    assert t["lyrics_state"] in ("review", "conflict")


def test_14_no_duplicate_jobs(env):
    set_settings(lrclib_enabled=False)
    make_tone(env["music"] / "dup.mp3")
    scanner.run_scan()
    tid = track_by_path("dup.mp3")["id"]
    r = queue.enqueue_lookups([tid, tid, tid])
    assert r["created"] == 0  # el escaneo ya encoló uno
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs WHERE track_id=?", (tid,)).fetchone()[0] == 1
        with transaction(conn):
            assert queue.enqueue(conn, tid, "transcribe") is None


def test_12_audio_untouched_whole_flow(env, fake_lrclib):
    files = [make_tone(env["music"] / f"f{i}{ext}", freq=300 + i * 50)
             for i, ext in enumerate([".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav", ".wma", ".aac"])]
    hashes = {p: sha256(p) for p in files}
    scanner.run_scan()
    run_pending_lookups(fake_lrclib)
    scanner.run_scan()
    for p, h in hashes.items():
        assert sha256(p) == h, p
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 8
        durations = [r[0] for r in conn.execute("SELECT duration FROM tracks")]
    assert all(d and 11 < d < 13.5 for d in durations), durations
