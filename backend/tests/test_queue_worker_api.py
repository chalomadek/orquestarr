"""Cola, API interna del worker, recuperación tras reinicios y resultados de IA."""
from app import queue, scanner, settings_store
from app.db import get_conn, iso_in, transaction

from .conftest import jobs_for, make_tone, run_pending_lookups, track_by_path

GOOD_LINES = [{"time": t, "text": f"línea {i}"} for i, t in enumerate([0.5, 2.5, 4.5, 6.5, 8.5, 10.5])]


def prepare_transcribe(env, name="t.mp3"):
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, {"lrclib_enabled": False})
    make_tone(env["music"] / name)
    scanner.run_scan()
    run_pending_lookups()
    return track_by_path(name)


def test_internal_requires_token(internal):
    r = internal.post("/internal/jobs/claim", json={"worker_id": "w"}, headers={"authorization": "Bearer nope"})
    assert r.status_code == 401


def test_claim_progress_result_completed(env, internal):
    t = prepare_transcribe(env)
    job = internal.post("/internal/jobs/claim", json={"worker_id": "w1"}).json()["job"]
    assert job and job["type"] == "transcribe" and job["track"]["path"] == "t.mp3"
    # Solo un trabajo de IA simultáneo
    make_tone(env["music"] / "t2.mp3", freq=500)
    scanner.run_scan()
    run_pending_lookups()
    assert internal.post("/internal/jobs/claim", json={"worker_id": "w1"}).json()["job"] is None
    r = internal.post(f"/internal/jobs/{job['id']}/progress",
                      json={"worker_id": "w1", "status": "transcribing", "progress": 0.4, "detail": "40%"})
    assert r.json() == {"cancel": False, "active": True}
    r = internal.post(f"/internal/jobs/{job['id']}/result", json={"worker_id": "w1", "result": {
        "ok": True, "lines": GOOD_LINES, "confidence": 0.95, "language": "es"}})
    assert r.json()["status"] == "completed", r.text
    t = track_by_path("t.mp3")
    assert t["lyrics_state"] == "synced" and t["lyrics_source"] == "transcribed"
    assert "[00:02.50]línea 1" in (env["music"] / "t.lrc").read_text()


def test_06_doubtful_transcription_goes_to_review(env, internal):
    prepare_transcribe(env)
    job = internal.post("/internal/jobs/claim", json={"worker_id": "w1"}).json()["job"]
    r = internal.post(f"/internal/jobs/{job['id']}/result", json={"worker_id": "w1", "result": {
        "ok": True, "lines": GOOD_LINES, "confidence": 0.2, "language": "en"}})
    assert r.json()["status"] == "review"
    assert track_by_path("t.mp3")["lyrics_state"] == "review"
    assert not (env["music"] / "t.lrc").exists()


def test_align_failure_keeps_plain_and_reviews(env, internal, fake_lrclib):
    from mutagen.id3 import ID3, TIT2, TPE1, Encoding
    p = make_tone(env["music"] / "al.mp3")
    tags = ID3()
    tags.add(TIT2(encoding=Encoding.UTF8, text="Al"))
    tags.add(TPE1(encoding=Encoding.UTF8, text="Ar"))
    tags.save(str(p))
    fake_lrclib.add(title="Al", artist="Ar", duration=12.0, plain="hola\nmundo")
    scanner.run_scan()
    run_pending_lookups(fake_lrclib)
    job = internal.post("/internal/jobs/claim", json={"worker_id": "w"}).json()["job"]
    assert job["type"] == "align" and "hola" in job["lyrics"]
    r = internal.post(f"/internal/jobs/{job['id']}/result", json={"worker_id": "w", "result": {
        "ok": False, "reason": "sin modelo de alineamiento para 'xx'", "retryable": False}})
    assert r.json()["status"] == "review"
    with get_conn() as conn:
        lyr = conn.execute("SELECT * FROM lyrics WHERE track_id=? AND kind='plain'", (job["track"]["id"],)).fetchone()
    assert lyr["status"] == "review"  # la letra plana se conserva


def test_invalid_timestamps_from_worker_rejected(env, internal):
    prepare_transcribe(env)
    job = internal.post("/internal/jobs/claim", json={"worker_id": "w"}).json()["job"]
    r = internal.post(f"/internal/jobs/{job['id']}/result", json={"worker_id": "w", "result": {
        "ok": True, "lines": [{"time": -5, "text": "x"}]}})
    assert r.status_code == 422


def test_07_worker_restart_recovers_job(env, internal):
    t = prepare_transcribe(env)
    job = internal.post("/internal/jobs/claim", json={"worker_id": "w-old"}).json()["job"]
    r = internal.post("/internal/worker/hello", json={"worker_id": "w-new"})
    assert r.json()["recovered"] == 1
    assert jobs_for(t["id"])[-1]["status"] == "pending"
    # El worker viejo ya no puede publicar resultados
    r = internal.post(f"/internal/jobs/{job['id']}/result", json={"worker_id": "w-old", "result": {
        "ok": True, "lines": GOOD_LINES}})
    assert r.status_code == 409
    job2 = internal.post("/internal/jobs/claim", json={"worker_id": "w-new"}).json()["job"]
    assert job2["id"] == job["id"] and job2["attempt"] == 2


def test_08_backend_restart_and_stale_recovery(env, internal):
    t = prepare_transcribe(env)
    internal.post("/internal/jobs/claim", json={"worker_id": "w"})
    with get_conn() as conn:
        conn.execute("UPDATE jobs SET heartbeat_at=? WHERE track_id=?", (iso_in(-3600), t["id"]))
        assert queue.recover_stale(conn) == 1
    assert jobs_for(t["id"])[-1]["status"] == "pending"
    # lookup en curso al reiniciar el backend
    make_tone(env["music"] / "l.mp3", freq=700)
    scanner.run_scan()
    with get_conn() as conn:
        job = queue.claim_lookup(conn)
        assert job["status"] == "searching"
        assert queue.recover_on_startup(conn) == 1
        assert conn.execute("SELECT status FROM jobs WHERE id=?", (job["id"],)).fetchone()[0] == "pending"


def test_max_attempts_then_error(env, internal):
    t = prepare_transcribe(env)
    with get_conn() as conn:
        conn.execute("UPDATE jobs SET max_attempts=1 WHERE track_id=?", (t["id"],))
    job = internal.post("/internal/jobs/claim", json={"worker_id": "w"}).json()["job"]
    r = internal.post(f"/internal/jobs/{job['id']}/fail", json={"worker_id": "w", "error": "boom"})
    assert r.json()["status"] == "error"
    assert track_by_path("t.mp3")["lyrics_state"] == "error"


def test_cancel_running_and_pending(env, internal):
    t = prepare_transcribe(env)
    job = internal.post("/internal/jobs/claim", json={"worker_id": "w"}).json()["job"]
    with get_conn() as conn:
        assert queue.cancel(conn, job["id"]) == "cancel_requested"
    r = internal.post(f"/internal/jobs/{job['id']}/progress", json={"worker_id": "w", "progress": 0.1})
    assert r.json()["cancel"] is True
    internal.post(f"/internal/jobs/{job['id']}/cancelled", json={"worker_id": "w"})
    assert jobs_for(t["id"])[-1]["status"] == "cancelled"


def test_pause_blocks_claim(env, internal):
    prepare_transcribe(env)
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, {"queue_paused": True})
    assert internal.post("/internal/jobs/claim", json={"worker_id": "w"}).json()["job"] is None
    with get_conn() as conn, transaction(conn):
        settings_store.set_many(conn, {"queue_paused": False})
    assert internal.post("/internal/jobs/claim", json={"worker_id": "w"}).json()["job"] is not None


def test_postpone_under_memory_pressure(env, internal):
    t = prepare_transcribe(env)
    job = internal.post("/internal/jobs/claim", json={"worker_id": "w"}).json()["job"]
    internal.post(f"/internal/jobs/{job['id']}/postpone", json={"worker_id": "w", "seconds": 60,
                                                               "reason": "memoria insuficiente"})
    j = jobs_for(t["id"])[-1]
    assert j["status"] == "pending" and j["not_before"] and j["attempts"] == 0
    assert internal.post("/internal/jobs/claim", json={"worker_id": "w"}).json()["job"] is None


def test_10_languages_recorded(env, internal):
    for name, lang in (("es.mp3", "es"), ("en.mp3", "en")):
        prepare_transcribe(env, name)
        job = internal.post("/internal/jobs/claim", json={"worker_id": "w"}).json()["job"]
        internal.post(f"/internal/jobs/{job['id']}/result", json={"worker_id": "w", "result": {
            "ok": True, "lines": GOOD_LINES, "confidence": 0.9, "language": lang}})
        with get_conn() as conn:
            row = conn.execute("SELECT language FROM lyrics WHERE track_id=? ORDER BY id DESC",
                               (job["track"]["id"],)).fetchone()
        assert row["language"] == lang
