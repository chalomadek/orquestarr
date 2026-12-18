"""Pipeline de detección de letras (etapa sin IA) y tratamiento de resultados de IA.

Orden: .lrc externo -> incrustada sincronizada -> incrustada sin sincronizar -> .txt junto
a la canción -> LRCLIB -> fuentes adicionales activadas (en el orden configurado) ->
sincronización (align) de la mejor letra sin tiempos -> transcripción.

Una letra sincronizada válida de cualquier fuente se usa en cuanto aparece; una letra sin
sincronizar solo se guarda como respaldo mientras se sigue buscando una sincronizada.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any

from . import instrumental, queue, settings_store
from .db import dumps, get_conn, history, loads, now_iso, transaction
from .lyrics import lrc
from .lyrics import sources
from .lyrics.lrclib import LrclibClient, LrclibError, MatchResult
from .lyrics.writer import LrcConflict, read_text_file, write_lrc
from .metadata import read_metadata
from .paths import UnsafePathError, lrc_path_for, resolve_in_music, to_relative_unresolved, txt_path_for
from .i18n import T, clip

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


_LABELS = {"lrclib": "LRCLIB", "megalobiz": "Megalobiz", "netease": "NetEase", "musixmatch": "Musixmatch"}


def _label(sid: str) -> str:
    return _LABELS.get(sid, sid)


def _set_track(conn: sqlite3.Connection, track_id: int, state: str, source: str | None = None) -> None:
    conn.execute("UPDATE tracks SET lyrics_state=?, lyrics_source=COALESCE(?, lyrics_source), last_checked_at=?,"
                 " updated_at=? WHERE id=? AND skipped=0", (state, source, now_iso(), now_iso(), track_id))


def store_synced(conn: sqlite3.Connection, track: dict, content: str, source: str, *, job_id: int | None,
                 confidence: float | None = None, language: str | None = None, details: Any = None,
                 auto_save: bool = True, force_review: str | None = None) -> str:
    """Valida y guarda (o deja en revisión) una letra sincronizada.

    Devuelve el estado final del trabajo: 'completed' | 'review'.
    """
    if queue.is_skipped(conn, track["id"]):
        # Se omitió mientras el trabajo corría: no se escribe nada ni vuelve a Revisión.
        return "completed"
    parsed = lrc.parse(content)
    v = lrc.validate(parsed, track.get("duration"), source_confidence=confidence)
    min_score = settings_store.get(conn, "auto_save_min_score")
    det = {**(details or {}), "validation": {"errors": v.errors, "warnings": v.warnings, "stats": v.stats}}
    meta = {"ar": track.get("artist") or "", "ti": track.get("title") or "", "al": track.get("album") or "",
            "length": lrc.format_ts(track["duration"]).split(".")[0] if track.get("duration") else "",
            "by": "Orquestarr" if source in ("aligned", "transcribed") else ""}
    clean = lrc.serialize(lrc.normalize_lines(parsed.lines), meta) if parsed.synced else content
    if not v.valid or not auto_save or force_review or v.score < min_score:
        reason = force_review or (T("reason.validation_failed", errors=v.errors) if not v.valid else
                                  T("reason.low_quality", score=float(v.score), min=float(min_score)) if v.score < min_score
                                  else T("reason.manual_review"))
        det["review_reason"] = reason
        lid = _add_lyrics(conn, track["id"], source, "synced", clean, "review", score=v.score, language=language,
                          job_id=job_id, details=det, parsed=parsed)
        _set_track(conn, track["id"], "review")
        history(conn, "ai" if source in ("aligned", "transcribed") else "lookup", "needs_review",
                T("hist.needs_review", source=T("src." + source), reason=reason), track_id=track["id"], job_id=job_id,
                details={"lyrics_id": lid})
        return "review"
    try:
        res = write_lrc(track["path"], clean)
    except LrcConflict as exc:
        det["review_reason"] = T("reason.conflict", file=exc.path.name)
        lid = _add_lyrics(conn, track["id"], source, "synced", clean, "conflict", score=v.score, language=language,
                          job_id=job_id, details=det, parsed=parsed)
        _set_track(conn, track["id"], "conflict")
        history(conn, "conflict", "lrc_conflict", T("hist.lrc_conflict", file=exc.path.name),
                track_id=track["id"], job_id=job_id, details={"lyrics_id": lid})
        return "review"
    lid = _add_lyrics(conn, track["id"], source, "synced", clean, "written", score=v.score, language=language,
                      file_path=res.rel_path, job_id=job_id, details=det, parsed=parsed)
    conn.execute("UPDATE lyrics SET status='superseded', updated_at=? WHERE track_id=? AND id<>? AND status IN"
                 " ('review','candidate')", (now_iso(), track["id"], lid))
    conn.execute("UPDATE tracks SET has_external_lrc=1 WHERE id=?", (track["id"],))
    _set_track(conn, track["id"], "synced", source)
    history(conn, "write", "lrc_written", T("hist.lrc_written", source=T("src." + source), score=float(v.score), path=res.rel_path),
            track_id=track["id"], job_id=job_id, details={"lyrics_id": lid})
    if source in ("aligned", "transcribed"):
        from . import lrclib_publish
        lrclib_publish.auto_enqueue(conn, lid)
    from . import embed
    embed.auto_enqueue(conn, track["id"])
    return "completed"


def _query_source(sid: str, track: dict, meta, cfg: dict, client: LrclibClient | None,
                  injected: dict | None, state: dict) -> MatchResult:
    """Consulta una fuente en línea. Lanza sources.SourceError / SourceBlocked."""
    artist, title = track["artist"] or meta.artist, track["title"] or meta.title
    album, duration, min_score = track["album"] or meta.album, track["duration"], cfg["lrclib_min_score"]
    if sid == "lrclib":
        own = client is None
        client = client or LrclibClient(per_minute=cfg["lrclib_requests_per_minute"])
        try:
            return client.find(artist, title, album, duration, min_score)
        except LrclibError as exc:
            raise sources.SourceError(T("source.error", source="LRCLIB", error=str(exc))) from exc
        finally:
            if own:
                client.close()
    src = (injected or {}).get(sid) or sources.build(sid, cfg)
    try:
        if not src.usable:
            return MatchResult(None, False, [], T("source.missing_key"))
        res = sources.find_in(src, artist, title, album, duration, min_score,
                              flags=sources.active_flags(state, sid))
        for flag, reason in getattr(src, "flags_to_set", {}).items():
            with get_conn() as conn:
                sources.set_flag(conn, sid, flag, 24 * 3600, reason)
        return res
    finally:
        if not (injected or {}).get(sid):
            src.close()


def _summary(match: MatchResult) -> dict:
    best = match.best
    return {"reason": match.reason, "ambiguous": match.ambiguous,
            "best": None if best is None else {"id": best.id, "score": best.score, "breakdown": best.breakdown,
                                               "artist": best.artist, "title": best.title, "url": best.url}}


def run_lookup(job: dict, client: LrclibClient | None = None, extra_sources: dict | None = None) -> str:
    """Ejecuta la etapa de búsqueda para un trabajo 'lookup' ya reclamado.

    client / extra_sources permiten inyectar clientes simulados en las pruebas.
    """
    with get_conn() as conn:
        track = conn.execute("SELECT * FROM tracks WHERE id=?", (job["track_id"],)).fetchone()
        cfg = settings_store.get_all(conn)
    if track is None:
        with get_conn() as conn, transaction(conn):
            queue.finish(conn, job["id"], "cancelled", error=T("track.not_found"))
        return "cancelled"
    track = dict(track)
    try:
        audio = resolve_in_music(track["path"], must_exist=True)
    except (FileNotFoundError, UnsafePathError) as exc:
        with get_conn() as conn, transaction(conn):
            queue.finish(conn, job["id"], "error", error=T("track.file_inaccessible", error=type(exc).__name__))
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
                queue.finish(conn, job["id"], "completed", result={"outcome": "external_lrc", "source": "external_lrc",
                                                                   "score": v.score})
                history(conn, "lookup", "found_external_lrc", T("hist.external_lrc_valid", score=float(v.score)),
                        track_id=track["id"], job_id=job["id"])
                return "completed"
            external_blocks = True
            _add_lyrics(conn, track["id"], "external_lrc", "synced" if parsed.synced else "plain", text, "invalid",
                        file_path=to_relative_unresolved(lrc_file), job_id=job["id"],
                        details={"errors": v.errors, "warnings": v.warnings}, parsed=parsed)
            history(conn, "lookup", "invalid_external_lrc", T("hist.external_lrc_invalid", errors=v.errors),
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
                    queue.finish(conn, job["id"], status, result={"outcome": "embedded_synced_exported",
                                                                  "source": "embedded_synced"})
                    return status
                _add_lyrics(conn, track["id"], "embedded_synced", "synced", meta.embedded.synced, "found",
                            score=v.score, job_id=job["id"], details={"tag": meta.embedded.synced_tag}, parsed=parsed)
                _set_track(conn, track["id"], "synced", "embedded_synced")
                queue.finish(conn, job["id"], "completed", result={"outcome": "embedded_synced",
                                                                   "source": "embedded_synced", "score": v.score})
                history(conn, "lookup", "found_embedded_synced",
                        T("hist.embedded_synced", tag=meta.embedded.synced_tag), track_id=track["id"],
                        job_id=job["id"])
                return "completed"
    if meta.embedded.plain and plain_candidate is None:
        plain_candidate = ("embedded_plain", meta.embedded.plain)

    # 3b. .txt con el mismo nombre que la canción (solo lectura)
    if cfg["read_txt_sidecar"] and plain_candidate is None:
        try:
            txt = txt_path_for(track["path"])
        except UnsafePathError:
            txt = None
        if txt is not None and txt.is_file() and txt.stat().st_size <= 512_000:
            parsed = lrc.parse(read_text_file(txt))
            if len(parsed.text_lines) >= 2:
                plain_candidate = ("sidecar_txt", parsed.plain_text())

    # 4. Fuentes en línea: LRCLIB y las adicionales activadas, en orden.
    online = (["lrclib"] if cfg["lrclib_enabled"] else []) + \
        [e["id"] for e in cfg["lyrics_sources"] if e["enabled"]]
    with get_conn() as conn:
        state = sources.load_state(conn)
    errors: list[str] = []
    ambiguous: tuple[str, Any, str] | None = None
    online_plain: tuple[str, str, str | None] | None = None
    for sid in online:
        if sid != "lrclib" and (paused := sources.is_paused(state, sid)):
            outcome[sid] = {"skipped": T("source.paused", reason=paused)}
            continue
        try:
            match = _query_source(sid, track, meta, cfg, client, extra_sources, state)
        except sources.SourceBlocked as exc:
            with get_conn() as conn:
                sources.record_blocked(conn, sid, exc)
            outcome[sid] = {"skipped": str(exc)}
            continue
        except sources.SourceError as exc:
            if sid != "lrclib":
                with get_conn() as conn:
                    sources.record_failure(conn, sid, str(exc))
            errors.append(str(exc))
            outcome[sid] = {"error": str(exc)}
            continue
        if sid != "lrclib":
            with get_conn() as conn:
                sources.record_ok(conn, sid)
        outcome[sid] = _summary(match)
        best = match.best
        if best is None:
            continue
        if match.ambiguous:
            if ambiguous is None:
                ambiguous = (sid, best, match.reason)
            continue
        if best.instrumental and not best.synced and not best.plain:
            with get_conn() as conn, transaction(conn):
                _set_track(conn, track["id"], "instrumental", sid)
                queue.finish(conn, job["id"], "completed", result={"outcome": "instrumental", "source": sid, **outcome})
                history(conn, "lookup", "instrumental", T("hist.instrumental", source=_label(sid)),
                        track_id=track["id"], job_id=job["id"])
            return "completed"
        if best.synced:
            parsed = lrc.parse(best.synced)
            v = lrc.validate(parsed, track["duration"])
            if v.valid:
                with get_conn() as conn, transaction(conn):
                    status = store_synced(conn, track, best.synced, f"{sid}_synced", job_id=job["id"],
                                          confidence=None, details={sid: outcome[sid], "source_url": best.url},
                                          force_review=(T("reason.invalid_lrc_exists") if external_blocks else None))
                    queue.finish(conn, job["id"], status, result={"outcome": f"{sid}_synced", "source": sid, **outcome})
                return status
            outcome[f"{sid}_synced_invalid"] = v.errors
        if best.plain and online_plain is None:
            online_plain = (f"{sid}_plain", best.plain, best.url)

    # Una fuente falló de forma transitoria y no hubo letra sincronizada: mejor reintentar
    # más tarde que gastar IA. Al agotar los reintentos se sigue con lo que haya.
    if errors:
        attempts = int(job.get("attempts") or 1)
        if attempts < int(job.get("max_attempts") or 1):
            with get_conn() as conn, transaction(conn):
                return queue.fail_or_retry(conn, job, T("list", items=errors), backoff_base=300)

    if ambiguous is not None:
        sid, best, reason = ambiguous
        content = best.synced or best.plain or ""
        with get_conn() as conn, transaction(conn):
            lid = _add_lyrics(conn, track["id"], f"{sid}_synced" if best.synced else f"{sid}_plain",
                              "synced" if best.synced else "plain", content, "review", score=best.score,
                              job_id=job["id"], details={sid: outcome.get(sid), "source_url": best.url,
                                                         "review_reason": T("reason.ambiguous", reason=reason)})
            _set_track(conn, track["id"], "review")
            queue.finish(conn, job["id"], "review", result={"outcome": f"{sid}_ambiguous", "source": sid, **outcome})
            history(conn, "lookup", "needs_review", T("hist.ambiguous", source=_label(sid), reason=reason),
                    track_id=track["id"], job_id=job["id"], details={"lyrics_id": lid})
        return "review"
    if plain_candidate is None and online_plain is not None:
        plain_candidate = online_plain[:2]
        outcome["source_url"] = online_plain[2]

    # 5-6. Encolar IA
    with get_conn() as conn, transaction(conn):
        if plain_candidate is not None:
            source, text = plain_candidate
            lid = _add_lyrics(conn, track["id"], source, "plain", text, "candidate", job_id=job["id"],
                              details={k: outcome[k] for k in (*online, "source_url") if k in outcome})
            if cfg["auto_align"]:
                queue.finish(conn, job["id"], "completed", result={"outcome": "plain_found", **outcome, "source": source})
                new_id = queue.enqueue(conn, track["id"], "align", payload={"lyrics_id": lid}, reason=T("reason.plain_from", source=T("src." + source)))
                if new_id is None:
                    _set_track(conn, track["id"], "plain", source)
            else:
                _set_track(conn, track["id"], "plain", source)
                queue.finish(conn, job["id"], "completed", result={"outcome": "plain_found", **outcome, "source": source})
            history(conn, "lookup", "found_plain", T("hist.found_plain", source=T("src." + source)),
                    track_id=track["id"], job_id=job["id"], details={"lyrics_id": lid})
            return "completed"
        why = None
        if cfg["auto_transcribe"] and cfg["instrumental_detection"]:
            why = instrumental.metadata_reason(meta.title or track["title"], meta.genres,
                                               cfg["instrumental_title_words"], cfg["instrumental_genres"])
        if why:
            # Parece instrumental: no se gasta IA; se pide confirmación en Revisión.
            queue.finish(conn, job["id"], "review", error=why,
                         result={"outcome": "not_found", "source": None, "instrumental_suspect": True, **outcome})
            _set_track(conn, track["id"], "review")
            history(conn, "lookup", "instrumental_suspect", T("hist.instrumental_suspect", reason=why),
                    track_id=track["id"], job_id=job["id"])
            return "review"
        queue.finish(conn, job["id"], "completed", result={"outcome": "not_found", "source": None, **outcome})
        history(conn, "lookup", "not_found", T("hist.not_found"), track_id=track["id"], job_id=job["id"])
        if cfg["auto_transcribe"]:
            if queue.enqueue(conn, track["id"], "transcribe", payload={}, reason=T("reason.no_lyrics")) is None:
                _set_track(conn, track["id"], "none")
        else:
            _set_track(conn, track["id"], "none")
        return "completed"


def handle_ai_result(job_id: int, worker_id: str, result: dict) -> str:
    """Procesa el resultado enviado por el worker."""
    with get_conn() as conn, transaction(conn):
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if job is None or job["status"] not in queue.RUNNING or job["worker_id"] != worker_id:
            raise PermissionError(T("ai.not_owner_or_done"))
        job = dict(job)
        track = dict(conn.execute("SELECT * FROM tracks WHERE id=?", (job["track_id"],)).fetchone())
        metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else None
        if job["cancel_requested"]:
            queue.finish(conn, job_id, "cancelled", error=T("job.cancelled"), metrics=metrics)
            queue._reset_track_state_after_cancel(conn, track["id"])
            return "cancelled"
        if not result.get("ok"):
            reason = clip(str(result.get("reason") or T("reason.no_result")), 500)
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
            history(conn, "ai", "needs_review", T("hist.ai_unreliable", reason=reason), track_id=track["id"],
                    job_id=job_id)
            return "review"
        lines_in = result.get("lines")
        if not isinstance(lines_in, list) or not lines_in:
            raise ValueError(T("ai.no_lines"))
        lines: list[lrc.Line] = []
        for item in lines_in[:5000]:
            if not isinstance(item, dict):
                continue
            t = item.get("time")
            text = str(item.get("text") or "").replace("\n", " ").strip()[:500]
            if not isinstance(t, (int, float)) or t != t or t < 0:
                raise ValueError(T("ai.bad_timestamp"))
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
