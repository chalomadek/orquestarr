"""Pipeline de detección de letras (etapa sin IA) y tratamiento de resultados de IA.

Orden: .lrc externo -> incrustada sincronizada -> incrustada sin sincronizar ->
LRCLIB (synced / plain / instrumental) -> sincronización (align) -> transcripción.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any

from . import queue, settings_store
from .db import dumps, get_conn, history, loads, now_iso, transaction
from .lyrics import lrc
from .lyrics.lrclib import LrclibClient, LrclibError
from .lyrics.writer import LrcConflict, read_text_file, write_lrc
from .metadata import read_metadata
from .paths import UnsafePathError, lrc_path_for, resolve_in_music, to_relative_unresolved

log = logging.getLogger("orquestarr.pipeline")


def _add_lyrics(conn: sqlite3.Connection, track_id: int, source: str, kind: str, content: str, status: str, *,
                score: float | None = None, language: str | None = None, file_path: str | None = None,
                job_id: int | None = None, details: Any = None, parsed: lrc.ParsedLyrics | None = None) -> int:
    parsed = parsed or lrc.parse(content)
    times = [ln.time for ln in parsed.lines if ln.time is not None]
    ts = now_iso()
    cur = conn.execute(
        "INSERT INTO lyrics(track_id, source, kind, content, language, quality_score, status, file_path, line_count,"
        " first_ts, last_ts, job_id, details, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (track_id, source, kind, content, language, score, status, file_path, len(parsed.text_lines),
         min(times) if times else None, max(times) if times else None, job_id,
         dumps(details) if details is not None else None, ts, ts))
    return cur.lastrowid


def _set_track(conn: sqlite3.Connection, track_id: int, state: str, source: str | None = None) -> None:
    conn.execute("UPDATE tracks SET lyrics_state=?, lyrics_source=COALESCE(?, lyrics_source), last_checked_at=?,"
                 " updated_at=? WHERE id=?", (state, source, now_iso(), now_iso(), track_id))


def store_synced(conn: sqlite3.Connection, track: dict, content: str, source: str, *, job_id: int | None,
                 confidence: float | None = None, language: str | None = None, details: Any = None,
                 auto_save: bool = True, force_review: str | None = None) -> str:
    """Valida y guarda (o deja en revisión) una letra sincronizada.

    Devuelve el estado final del trabajo: 'completed' | 'review'.
    """
    parsed = lrc.parse(content)
    v = lrc.validate(parsed, track.get("duration"), source_confidence=confidence)
    min_score = settings_store.get(conn, "auto_save_min_score")
    det = {**(details or {}), "validation": {"errors": v.errors, "warnings": v.warnings, "stats": v.stats}}
    meta = {"ar": track.get("artist") or "", "ti": track.get("title") or "", "al": track.get("album") or "",
            "length": lrc.format_ts(track["duration"]).split(".")[0] if track.get("duration") else "",
            "by": "Orquestarr" if source in ("aligned", "transcribed") else ""}
    clean = lrc.serialize(lrc.normalize_lines(parsed.lines), meta) if parsed.synced else content
    if not v.valid or not auto_save or force_review or v.score < min_score:
        reason = force_review or ("validación fallida: " + "; ".join(v.errors) if not v.valid else
                                  f"calidad {v.score:.2f} < {min_score:.2f}" if v.score < min_score else "revisión manual")
        det["review_reason"] = reason
        lid = _add_lyrics(conn, track["id"], source, "synced", clean, "review", score=v.score, language=language,
                          job_id=job_id, details=det, parsed=parsed)
        _set_track(conn, track["id"], "review")
        history(conn, "lookup" if source.startswith("lrclib") else "ai", "needs_review",
                f"Requiere revisión ({source}): {reason}", track_id=track["id"], job_id=job_id,
                details={"lyrics_id": lid})
        return "review"
    try:
        res = write_lrc(track["path"], clean)
    except LrcConflict as exc:
        det["review_reason"] = f"conflicto: {exc.path.name} ya existe"
        lid = _add_lyrics(conn, track["id"], source, "synced", clean, "conflict", score=v.score, language=language,
                          job_id=job_id, details=det, parsed=parsed)
        _set_track(conn, track["id"], "conflict")
        history(conn, "conflict", "lrc_conflict", f"Se conservó el .lrc existente: {exc.path.name}",
                track_id=track["id"], job_id=job_id, details={"lyrics_id": lid})
        return "review"
    lid = _add_lyrics(conn, track["id"], source, "synced", clean, "written", score=v.score, language=language,
                      file_path=res.rel_path, job_id=job_id, details=det, parsed=parsed)
    conn.execute("UPDATE lyrics SET status='superseded', updated_at=? WHERE track_id=? AND id<>? AND status IN"
                 " ('review','candidate')", (now_iso(), track["id"], lid))
    conn.execute("UPDATE tracks SET has_external_lrc=1 WHERE id=?", (track["id"],))
    _set_track(conn, track["id"], "synced", source)
    history(conn, "write", "lrc_written", f"LRC guardado ({source}, calidad {v.score:.2f}): {res.rel_path}",
            track_id=track["id"], job_id=job_id, details={"lyrics_id": lid})
    return "completed"


def run_lookup(job: dict, client: LrclibClient | None = None) -> str:
    """Ejecuta la etapa de búsqueda para un trabajo 'lookup' ya reclamado."""
    with get_conn() as conn:
        track = conn.execute("SELECT * FROM tracks WHERE id=?", (job["track_id"],)).fetchone()
        cfg = settings_store.get_all(conn)
    if track is None:
        with get_conn() as conn, transaction(conn):
            queue.finish(conn, job["id"], "cancelled", error="canción inexistente")
        return "cancelled"
    track = dict(track)
    try:
        audio = resolve_in_music(track["path"], must_exist=True)
    except (FileNotFoundError, UnsafePathError) as exc:
        with get_conn() as conn, transaction(conn):
            queue.finish(conn, job["id"], "error", error=f"archivo no accesible: {type(exc).__name__}")
        return "error"

    plain_candidate: tuple[str, str] | None = None  # (source, text)
    external_blocks = False
    outcome: dict[str, Any] = {}

    # 1. .lrc externo
    lrc_file = lrc_path_for(track["path"])
    if lrc_file.is_file():
        text = read_text_file(lrc_file)
        parsed = lrc.parse(text)
        v = lrc.validate(parsed, track["duration"])
        with get_conn() as conn, transaction(conn):
            if v.valid:
                _add_lyrics(conn, track["id"], "external_lrc", "synced", text, "found", score=v.score,
                            file_path=to_relative_unresolved(lrc_file), job_id=job["id"],
                            details={"warnings": v.warnings}, parsed=parsed)
                _set_track(conn, track["id"], "synced", "external_lrc")
                queue.finish(conn, job["id"], "completed", result={"outcome": "external_lrc", "score": v.score})
                history(conn, "lookup", "found_external_lrc", f"LRC externo válido (calidad {v.score:.2f})",
                        track_id=track["id"], job_id=job["id"])
                return "completed"
            external_blocks = True
            _add_lyrics(conn, track["id"], "external_lrc", "synced" if parsed.synced else "plain", text, "invalid",
                        file_path=to_relative_unresolved(lrc_file), job_id=job["id"],
                        details={"errors": v.errors, "warnings": v.warnings}, parsed=parsed)
            history(conn, "lookup", "invalid_external_lrc", "LRC externo no válido: " + "; ".join(v.errors),
                    track_id=track["id"], job_id=job["id"])
        if not parsed.synced and parsed.text_lines:
            plain_candidate = ("external_lrc", parsed.plain_text())

    # 2-3. Letras incrustadas
    meta = read_metadata(audio)
    if meta.embedded.synced:
        parsed = lrc.parse(meta.embedded.synced)
        v = lrc.validate(parsed, track["duration"])
        if v.valid:
            with get_conn() as conn, transaction(conn):
                if cfg["export_embedded_synced"] and not external_blocks:
                    status = store_synced(conn, track, meta.embedded.synced, "embedded_synced", job_id=job["id"],
                                          details={"tag": meta.embedded.synced_tag})
                    queue.finish(conn, job["id"], status, result={"outcome": "embedded_synced_exported"})
                    return status
                _add_lyrics(conn, track["id"], "embedded_synced", "synced", meta.embedded.synced, "found",
                            score=v.score, job_id=job["id"], details={"tag": meta.embedded.synced_tag}, parsed=parsed)
                _set_track(conn, track["id"], "synced", "embedded_synced")
                queue.finish(conn, job["id"], "completed", result={"outcome": "embedded_synced", "score": v.score})
                history(conn, "lookup", "found_embedded_synced",
                        f"Letra sincronizada incrustada ({meta.embedded.synced_tag})", track_id=track["id"],
                        job_id=job["id"])
                return "completed"
    if meta.embedded.plain and plain_candidate is None:
        plain_candidate = ("embedded_plain", meta.embedded.plain)

    # 4. LRCLIB
    if cfg["lrclib_enabled"]:
        own_client = client is None
        client = client or LrclibClient(per_minute=cfg["lrclib_requests_per_minute"])
        try:
            match = client.find(track["artist"] or meta.artist, track["title"] or meta.title,
                                track["album"] or meta.album, track["duration"], cfg["lrclib_min_score"])
        except LrclibError as exc:
            with get_conn() as conn, transaction(conn):
                st = queue.fail_or_retry(conn, job, f"LRCLIB: {exc}", backoff_base=300)
            return st
        finally:
            if own_client:
                client.close()
        best = match.best
        outcome["lrclib"] = {"reason": match.reason, "ambiguous": match.ambiguous,
                             "best": None if best is None else {"id": best.id, "score": best.score,
                                                                "breakdown": best.breakdown,
                                                                "artist": best.artist, "title": best.title}}
        if best is not None and match.ambiguous:
            content = best.synced or best.plain or ""
            with get_conn() as conn, transaction(conn):
                lid = _add_lyrics(conn, track["id"], "lrclib_synced" if best.synced else "lrclib_plain",
                                  "synced" if best.synced else "plain", content, "review", score=best.score,
                                  job_id=job["id"], details={"lrclib": outcome["lrclib"],
                                                             "review_reason": f"coincidencia dudosa: {match.reason}"})
                _set_track(conn, track["id"], "review")
                queue.finish(conn, job["id"], "review", result={"outcome": "lrclib_ambiguous", **outcome})
                history(conn, "lookup", "needs_review", f"Coincidencia LRCLIB dudosa: {match.reason}",
                        track_id=track["id"], job_id=job["id"], details={"lyrics_id": lid})
            return "review"
        if best is not None:
            if best.instrumental and not best.synced and not best.plain:
                with get_conn() as conn, transaction(conn):
                    _set_track(conn, track["id"], "instrumental", "lrclib")
                    queue.finish(conn, job["id"], "completed", result={"outcome": "instrumental", **outcome})
                    history(conn, "lookup", "instrumental", "LRCLIB indica que es instrumental",
                            track_id=track["id"], job_id=job["id"])
                return "completed"
            if best.synced:
                parsed = lrc.parse(best.synced)
                v = lrc.validate(parsed, track["duration"])
                if v.valid:
                    with get_conn() as conn, transaction(conn):
                        status = store_synced(conn, track, best.synced, "lrclib_synced", job_id=job["id"],
                                              confidence=None, details={"lrclib": outcome["lrclib"]},
                                              force_review=("ya existe un .lrc (no válido)" if external_blocks else None))
                        queue.finish(conn, job["id"], status, result={"outcome": "lrclib_synced", **outcome})
                    return status
                outcome["lrclib_synced_invalid"] = v.errors
            if best.plain and plain_candidate is None:
                plain_candidate = ("lrclib_plain", best.plain)
            elif best.plain and plain_candidate and plain_candidate[0] != "lrclib_plain":
                outcome["lrclib_plain_available"] = True

    # 5-6. Encolar IA
    with get_conn() as conn, transaction(conn):
        if plain_candidate is not None:
            source, text = plain_candidate
            lid = _add_lyrics(conn, track["id"], source, "plain", text, "candidate", job_id=job["id"],
                              details={"lrclib": outcome.get("lrclib")})
            if cfg["auto_align"]:
                queue.finish(conn, job["id"], "completed", result={"outcome": "plain_found", "source": source, **outcome})
                new_id = queue.enqueue(conn, track["id"], "align", payload={"lyrics_id": lid}, reason=source)
                if new_id is None:
                    _set_track(conn, track["id"], "plain", source)
            else:
                _set_track(conn, track["id"], "plain", source)
                queue.finish(conn, job["id"], "completed", result={"outcome": "plain_found", "source": source, **outcome})
            history(conn, "lookup", "found_plain", f"Letra sin sincronizar encontrada ({source})",
                    track_id=track["id"], job_id=job["id"], details={"lyrics_id": lid})
            return "completed"
        queue.finish(conn, job["id"], "completed", result={"outcome": "not_found", **outcome})
        history(conn, "lookup", "not_found", "No se encontró letra", track_id=track["id"], job_id=job["id"])
        if cfg["auto_transcribe"]:
            if queue.enqueue(conn, track["id"], "transcribe", payload={}, reason="sin letra") is None:
                _set_track(conn, track["id"], "none")
        else:
            _set_track(conn, track["id"], "none")
        return "completed"


def handle_ai_result(job_id: int, worker_id: str, result: dict) -> str:
    """Procesa el resultado enviado por el worker."""
    with get_conn() as conn, transaction(conn):
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if job is None or job["status"] not in queue.RUNNING or job["worker_id"] != worker_id:
            raise PermissionError("el trabajo no pertenece a este worker o ya terminó")
        job = dict(job)
        track = dict(conn.execute("SELECT * FROM tracks WHERE id=?", (job["track_id"],)).fetchone())
        metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else None
        if job["cancel_requested"]:
            queue.finish(conn, job_id, "cancelled", error="cancelado", metrics=metrics)
            queue._reset_track_state_after_cancel(conn, track["id"])
            return "cancelled"
        if not result.get("ok"):
            reason = str(result.get("reason") or "sin resultado")[:500]
            if result.get("retryable"):
                return queue.fail_or_retry(conn, job, reason, metrics=metrics)
            # Fallo no recuperable: conservar letra plana (si la hay) y pedir revisión.
            payload = loads(job["payload"], {}) or {}
            if payload.get("lyrics_id"):
                conn.execute("UPDATE lyrics SET status='review', details=json_set(COALESCE(details,'{}'),"
                             " '$.review_reason', ?), updated_at=? WHERE id=?", (reason, now_iso(), payload["lyrics_id"]))
            elif result.get("transcript"):
                _add_lyrics(conn, track["id"], "transcribed", "plain", str(result["transcript"])[:100_000], "review",
                            job_id=job_id, language=result.get("language"), details={"review_reason": reason})
            _set_track(conn, track["id"], "review")
            queue.finish(conn, job_id, "review", error=reason, result={"outcome": "ai_failed", "reason": reason},
                         metrics=metrics)
            history(conn, "ai", "needs_review", f"IA sin resultado fiable: {reason}", track_id=track["id"],
                    job_id=job_id)
            return "review"
        lines_in = result.get("lines")
        if not isinstance(lines_in, list) or not lines_in:
            raise ValueError("resultado sin líneas")
        lines: list[lrc.Line] = []
        for item in lines_in[:5000]:
            if not isinstance(item, dict):
                continue
            t = item.get("time")
            text = str(item.get("text") or "").replace("\n", " ").strip()[:500]
            if not isinstance(t, (int, float)) or t != t or t < 0:
                raise ValueError("timestamp inválido en resultado")
            words = []
            for w in item.get("words") or []:
                if isinstance(w, dict) and isinstance(w.get("start"), (int, float)) and w.get("text"):
                    words.append(lrc.Word(float(w["start"]), w.get("end"), str(w["text"])[:100], w.get("score")))
            lines.append(lrc.Line(float(t), text, words, item.get("score")))
        content = lrc.serialize(lines)
        confidence = result.get("confidence")
        confidence = float(confidence) if isinstance(confidence, (int, float)) else None
        source = "aligned" if job["type"] == "align" else "transcribed"
        force = result.get("review_reason") if isinstance(result.get("review_reason"), str) else None
        # Guardar palabras para Enhanced LRC futuro (detalles), no en el .lrc.
        details = {"ai": {k: result.get(k) for k in ("language", "language_probability", "align_model",
                                                       "asr_model", "warnings") if k in result},
                   "words_available": any(ln.words for ln in lines)}
        status = store_synced(conn, track, content, source, job_id=job_id, confidence=confidence,
                              language=result.get("language"), details=details, force_review=force)
        queue.finish(conn, job_id, status, result={"outcome": source, "confidence": confidence, "status": status},
                     metrics=metrics)
        if status == "completed" and job["type"] == "align":
            payload = loads(job["payload"], {}) or {}
            if payload.get("lyrics_id"):
                conn.execute("UPDATE lyrics SET status='superseded', updated_at=? WHERE id=?",
                             (now_iso(), payload["lyrics_id"]))
        return status
