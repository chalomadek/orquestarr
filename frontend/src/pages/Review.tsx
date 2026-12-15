import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, type Lyrics, type Track } from "../api";
import { navigate } from "../App";
import { Card, Empty, ErrorBox, Modal, Pagination, StateBadge, toast, usePoll } from "../components/ui";
import { fmtDuration, fmtTs, fmtWhen, parseTs, SOURCE_LABELS } from "../format";

interface EditLine {
  key: number;
  time: string; // mm:ss.cc editable
  text: string;
}

interface TrackDetail {
  track: Track;
  lyrics: Lyrics[];
  jobs: { id: number; status: string; error: string | null; type: string }[];
}

interface ExistingLrc {
  exists: boolean;
  name?: string;
  content?: string;
  modified_at?: string;
  synced?: boolean;
  valid?: boolean;
  score?: number;
  line_count?: number;
}

interface Validation {
  valid: boolean;
  score: number;
  errors: string[];
  warnings: string[];
}

let keySeq = 1;

function parseLrc(content: string): { lines: EditLine[]; synced: boolean } {
  const out: EditLine[] = [];
  let synced = false;
  for (const raw of content.split(/\r?\n/)) {
    const s = raw.trim();
    if (!s) continue;
    if (/^\[[a-zA-Z#]+:.*\]$/.test(s) && !/^\[\d/.test(s)) continue; // metadatos
    const re = /\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]/y;
    const times: number[] = [];
    let m: RegExpExecArray | null;
    let end = 0; // la regex «sticky» vuelve lastIndex a 0 al fallar: se guarda la posición aparte
    re.lastIndex = 0;
    while ((m = re.exec(s))) {
      const frac = m[3] ? Number(m[3]) / Math.pow(10, m[3].length) : 0;
      times.push(Number(m[1]) * 60 + Number(m[2]) + frac);
      end = re.lastIndex;
    }
    const text = s.slice(end).replace(/<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>/g, "").trim();
    if (times.length) {
      synced = true;
      for (const t of times) out.push({ key: keySeq++, time: fmtTs(t), text });
    } else {
      out.push({ key: keySeq++, time: "", text: s });
    }
  }
  if (synced) out.sort((a, b) => (parseTs(a.time) ?? 0) - (parseTs(b.time) ?? 0));
  return { lines: out, synced };
}

function toLrc(lines: EditLine[]): string {
  return lines.filter((l) => parseTs(l.time) !== null).map((l) => `[${fmtTs(parseTs(l.time)!)}]${l.text.trim()}`).join("\n") + "\n";
}

type BulkAction = "approve" | "discard" | "lookup" | "align" | "transcribe" | "skip";

const BULK_LABELS: Record<BulkAction, string> = {
  approve: "Aprobar y guardar",
  lookup: "Buscar de nuevo",
  align: "Re-sincronizar",
  transcribe: "Re-transcribir",
  skip: "Omitir (instrumental)",
  discard: "Descartar",
};

const BULK_HELP: Record<BulkAction, string> = {
  approve: "Se guarda la letra en revisión de cada canción tal como está. Las que ya tienen un archivo .lrc junto al audio se saltan y quedan en Revisión para compararlas una por una; las que no son válidas también se saltan.",
  lookup: "Se vuelve a buscar la letra en los archivos locales, LRCLIB y las fuentes activadas.",
  align: "Se vuelve a sincronizar con IA la letra sin sincronizar de cada canción; las que no tienen se saltan.",
  transcribe: "Se vuelve a transcribir con IA. Los trabajos de IA se ejecutan de uno en uno y respetan el horario configurado.",
  skip: "No se volverán a buscar ni transcribir, ni siquiera si cambia el archivo. Se puede deshacer desde Biblioteca (filtro «Omitidas»). Los archivos .lrc existentes no se tocan.",
  discard: "Se descarta el resultado en revisión. Los archivos .lrc existentes no se modifican y no se reprocesa nada automáticamente.",
};

export default function Review({ query }: { query: URLSearchParams }) {
  const [page, setPage] = useState(1);
  const list = usePoll(() => api<{ total: number; items: Track[] }>("/api/review", { params: { page, size: 50 } }), 15000, [page]);
  const initial = Number(query.get("track")) || null;
  const [trackId, setTrackId] = useState<number | null>(initial);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [pending, setPending] = useState<BulkAction | null>(null);
  const [busy, setBusy] = useState(false);
  // Canciones ya resueltas en esta visita: no se vuelven a abrir aunque la lista aún no se haya refrescado.
  const resolved = useRef<Set<number>>(new Set());
  const items = (list.data?.items ?? []).filter((t) => !resolved.current.has(t.id));

  useEffect(() => {
    if (trackId === null && items.length) setTrackId(items[0].id);
  }, [list.data, trackId]); // eslint-disable-line react-hooks/exhaustive-deps

  // La selección solo conserva canciones que siguen en la página actual.
  useEffect(() => {
    if (!list.data) return;
    const ids = new Set(list.data.items.map((t) => t.id));
    // Cuando el servidor ya no las devuelve, se olvidan (si vuelven a Revisión más tarde, se muestran).
    resolved.current.forEach((id) => { if (!ids.has(id)) resolved.current.delete(id); });
    setSelected((sel) => (([...sel].every((id) => ids.has(id))) ? sel : new Set([...sel].filter((id) => ids.has(id)))));
  }, [list.data]);
  useEffect(() => setSelected(new Set()), [page]);

  const toggle = (id: number) => setSelected((sel) => {
    const next = new Set(sel);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const allSelected = items.length > 0 && items.every((t) => selected.has(t.id));
  const conflicts = items.filter((t) => selected.has(t.id) && (t.lyrics_state === "conflict" || t.has_external_lrc)).length;

  const run = async (action: BulkAction) => {
    setBusy(true);
    try {
      const ids = [...selected];
      const r = await api<{ done: number; skipped: Record<string, number> }>("/api/review/actions", { method: "POST", body: { ids, action } });
      const why = Object.entries(r.skipped).map(([k, v]) => `${v} ${k}`).join(", ");
      toast(`${BULK_LABELS[action]}: ${r.done} ${r.done === 1 ? "lista" : "listas"}${why ? ` · saltadas: ${why}` : ""}`, r.done === 0 && why ? "error" : undefined);
      setSelected(new Set());
      ids.forEach((id) => resolved.current.add(id));
      if (trackId !== null && ids.includes(trackId)) setTrackId(null);
      list.reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    } finally {
      setBusy(false);
      setPending(null);
    }
  };

  return (
    <div className="page">
      <div className="page-header"><h1>Revisión</h1>{list.data && <span className="muted">{list.data.total} pendientes</span>}</div>
      {selected.size > 0 && (
        <div className="bulkbar review-bulkbar">
          <span><strong>{selected.size} {selected.size === 1 ? "seleccionada" : "seleccionadas"}</strong></span>
          {(Object.keys(BULK_LABELS) as BulkAction[]).map((a) => (
            <button key={a} className={`btn${a === "discard" ? " btn-danger" : ""}`} disabled={busy} onClick={() => setPending(a)}>{BULK_LABELS[a]}</button>
          ))}
          <button className="btn btn-ghost" onClick={() => setSelected(new Set())}>Limpiar selección</button>
        </div>
      )}
      <div className="review-layout">
        <aside className="review-list">
          <ErrorBox error={list.error} />
          {list.data?.items.length === 0 && <Empty>No hay canciones pendientes de revisión. 🎉</Empty>}
          {items.length > 0 && (
            <label className="review-select-all small">
              <input type="checkbox" checked={allSelected} onChange={() => setSelected(allSelected ? new Set() : new Set(items.map((t) => t.id)))} />
              Seleccionar todas{list.data && list.data.total > items.length ? " (esta página)" : ""}
            </label>
          )}
          <ul>
            {items.map((t) => (
              <li key={t.id} className={`${t.id === trackId ? "active" : ""}${selected.has(t.id) ? " selected" : ""}`} onClick={() => setTrackId(t.id)}>
                <input type="checkbox" className="review-check" checked={selected.has(t.id)} aria-label={`Seleccionar ${t.title ?? t.path}`}
                  onClick={(e) => e.stopPropagation()} onChange={() => toggle(t.id)} />
                <div className="review-item">
                  <div className="cell-title">{t.title}</div>
                  <div className="cell-path">{t.artist}</div>
                  <div className="small"><StateBadge state={t.lyrics_state} /> {t.quality_score != null && <span className="muted">calidad {t.quality_score.toFixed(2)}</span>}</div>
                  {t.review_reason && <div className="small muted clamp">{t.review_reason}</div>}
                </div>
              </li>
            ))}
          </ul>
          {list.data && list.data.total > 50 && <Pagination page={page} size={50} total={list.data.total} onPage={setPage} />}
        </aside>
        <section className="review-editor">
          {trackId === null ? <Empty>Seleccione una canción.</Empty> : (
            <Editor key={trackId} trackId={trackId} onDone={() => { resolved.current.add(trackId); list.reload(); setTrackId(null); }}
              onMove={(delta) => {
                const i = items.findIndex((x) => x.id === trackId);
                const next = items[i + delta];
                if (next) setTrackId(next.id);
              }} />
          )}
        </section>
      </div>
      <Modal open={pending !== null} title={pending ? `${BULK_LABELS[pending]}: confirmar` : ""} onClose={() => !busy && setPending(null)}
        footer={<>
          <button className="btn btn-ghost" disabled={busy} onClick={() => setPending(null)}>Volver</button>
          <button className={`btn ${pending === "discard" ? "btn-danger" : "btn-primary"}`} disabled={busy} onClick={() => pending && run(pending)}>{pending ? BULK_LABELS[pending] : ""}</button>
        </>}>
        {pending && (
          <>
            <p>Se aplicará a <strong>{selected.size}</strong> {selected.size === 1 ? "canción" : "canciones"}.</p>
            <p className="small muted">{BULK_HELP[pending]}</p>
            {pending === "approve" && conflicts > 0 && <p className="small">{conflicts} {conflicts === 1 ? "ya tiene" : "ya tienen"} un archivo .lrc y se {conflicts === 1 ? "saltará" : "saltarán"}.</p>}
          </>
        )}
      </Modal>
    </div>
  );
}

const SHORTCUTS: [string, string][] = [
  ["Espacio", "Reproducir / pausar"],
  ["← / →", "Retroceder / avanzar 5 s"],
  ["M", "Marcar la siguiente línea sin tiempo con el tiempo actual"],
  ["[ / ]", "Desplazar todas las líneas −0,1 s / +0,1 s"],
  ["Ctrl + Enter", "Aprobar y guardar (también dentro de un campo)"],
  ["J / K", "Canción siguiente / anterior de la lista"],
  ["?", "Mostrar u ocultar esta ayuda"],
];

function isTyping(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  return el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName);
}

function Editor({ trackId, onDone, onMove }: { trackId: number; onDone: () => void; onMove: (delta: number) => void }) {
  const [offset, setOffset] = useState("0,50");
  const [help, setHelp] = useState(false);
  const [detail, setDetail] = useState<TrackDetail | null>(null);
  const [lyricsId, setLyricsId] = useState<number | null>(null);
  const [lines, setLines] = useState<EditLine[]>([]);
  const [raw, setRaw] = useState<string | null>(null);
  const [isPlain, setIsPlain] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [validation, setValidation] = useState<Validation | null>(null);
  const [overwriteAsk, setOverwriteAsk] = useState<string | null>(null);
  const [now, setNow] = useState(0);
  const [transcode, setTranscode] = useState(false);
  const audioRef = useRef<HTMLAudioElement>(null);
  const [busy, setBusy] = useState(false);
  const [existing, setExisting] = useState<ExistingLrc | null>(null);
  const [pubCfg, setPubCfg] = useState<{ enabled: boolean; auto: boolean } | null>(null);
  const [publish, setPublish] = useState<boolean | null>(null);
  const linesRef = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    try {
      const d = await api<TrackDetail>(`/api/tracks/${trackId}`);
      setDetail(d);
      api<ExistingLrc>(`/api/tracks/${trackId}/lrc-file`).then(setExisting, () => setExisting(null));
      const cand = d.lyrics.find((l) => ["review", "conflict"].includes(l.status)) ?? d.lyrics.find((l) => l.kind === "plain" && l.status !== "rejected") ?? d.lyrics[0];
      if (cand) {
        setLyricsId(cand.id);
        const p = parseLrc(cand.content);
        setLines(p.lines);
        setIsPlain(!p.synced);
      } else {
        setLines([]);
      }
      setTranscode(!["mp3", "flac", "m4a", "aac", "ogg", "opus", "wav"].includes(d.track.format));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [trackId]);

  useEffect(() => {
    load();
  }, [load]);

  const content = raw ?? toLrc(lines);
  useEffect(() => {
    if (!detail) return;
    const t = setTimeout(async () => {
      try {
        setValidation(await api<Validation>("/api/review/validate", { method: "POST", body: { content, duration: detail.track.duration } }));
      } catch {
        /* sin validación */
      }
    }, 400);
    return () => clearTimeout(t);
  }, [content, detail]);

  const activeIdx = useMemo(() => {
    let idx = -1;
    lines.forEach((l, i) => {
      const t = parseTs(l.time);
      if (t !== null && t <= now + 0.05) idx = i;
    });
    return idx;
  }, [lines, now]);

  const update = (i: number, patch: Partial<EditLine>) => setLines((ls) => ls.map((l, j) => (j === i ? { ...l, ...patch } : l)));
  const nudge = (i: number, d: number) => {
    const t = parseTs(lines[i].time);
    update(i, { time: fmtTs(Math.max(0, (t ?? now) + d)) });
  };
  const stamp = (i: number) => {
    update(i, { time: fmtTs(audioRef.current?.currentTime ?? 0) });
  };
  const seek = (i: number) => {
    const t = parseTs(lines[i].time);
    if (t !== null && audioRef.current) {
      audioRef.current.currentTime = Math.max(0, t - 0.3);
      audioRef.current.play();
    }
  };
  const shiftFrom = (from: number, d: number) => setLines((ls) => ls.map((l, j) => { const t = parseTs(l.time); return j < from || t === null ? l : { ...l, time: fmtTs(Math.max(0, t + d)) }; }));
  const shiftAll = (d: number) => shiftFrom(0, d);
  const offsetValue = (): number | null => {
    const n = Number(offset.replace(",", ".").trim());
    return isFinite(n) && n !== 0 && Math.abs(n) <= 600 ? n : null;
  };
  const sortLines = () => setLines((ls) => [...ls].sort((a, b) => (parseTs(a.time) ?? 1e9) - (parseTs(b.time) ?? 1e9)));

  // Modo "tap": con la letra en texto plano, cada pulsación de la tecla asigna el tiempo actual a la siguiente línea.
  const tapNext = () => {
    const i = lines.findIndex((l) => parseTs(l.time) === null);
    if (i >= 0) stamp(i);
  };

  useEffect(() => {
    api<{ enabled: boolean; auto: boolean }>("/api/lrclib-publish").then(setPubCfg).catch(() => setPubCfg(null));
  }, []);
  useEffect(() => setPublish(null), [trackId]);
  const pubSource = detail?.lyrics.find((l) => l.id === lyricsId)?.source;
  const canPublish = Boolean(pubCfg?.enabled && pubSource && ["aligned", "transcribed"].includes(pubSource));
  const wantPublish = publish ?? Boolean(pubCfg?.auto);

  const save = async (overwrite = false) => {
    if (!detail) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ path: string; overwritten: boolean; lrclib_queued: boolean }>("/api/review/save", { method: "POST", body: { track_id: trackId, lyrics_id: lyricsId, content, overwrite, ...(canPublish ? { publish: wantPublish } : {}) } });
      toast(`Guardado ${r.path}${r.overwritten ? " (original respaldado)" : ""}${r.lrclib_queued ? " · en cola para publicar en LRCLIB" : ""}`);
      setOverwriteAsk(null);
      onDone();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setOverwriteAsk(e.message);
      else setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const discard = async () => {
    if (!lyricsId || !confirm("¿Descartar este resultado? El archivo .lrc existente (si lo hay) no se modifica.")) return;
    try {
      await api(`/api/lyrics/${lyricsId}/discard`, { method: "POST" });
      toast("Resultado descartado");
      onDone();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  const reprocess = async (mode: string) => {
    try {
      await api(`/api/tracks/${trackId}/reprocess`, { method: "POST", body: { mode } });
      toast("Reproceso encolado");
      onDone();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  const skip = async () => {
    if (!confirm("¿Omitir esta canción (instrumental)? No se volverá a buscar ni transcribir su letra, aunque cambie el archivo. Se puede deshacer desde Biblioteca.")) return;
    try {
      await api(`/api/tracks/${trackId}/skip`, { method: "POST" });
      toast("Canción omitida");
      onDone();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  const keepExisting = async () => {
    if (!confirm(`¿Quedarse con ${existing?.name ?? "el .lrc existente"} y descartar la letra nueva? El archivo no se modifica.`)) return;
    try {
      await api(`/api/tracks/${trackId}/keep-existing`, { method: "POST" });
      toast("Se conservó el .lrc existente");
      onDone();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  const playAt = (t: number | null) => {
    const a = audioRef.current;
    if (!a) return;
    if (t !== null) a.currentTime = Math.max(0, t - 0.3);
    a.play();
  };

  const keyRef = useRef<(e: KeyboardEvent) => void>(() => undefined);
  keyRef.current = (e: KeyboardEvent) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      if (!busy && validation?.valid) save(false);
      return;
    }
    if (isTyping(e.target) || e.ctrlKey || e.metaKey || e.altKey || document.querySelector(".modal")) return;
    const a = audioRef.current;
    // Espacio sobre un botón o el reproductor ya tiene su propio efecto.
    if (e.key === " " && e.target instanceof HTMLElement && ["BUTTON", "AUDIO"].includes(e.target.tagName)) return;
    switch (e.key) {
      case " ":
        if (a) (a.paused ? a.play() : a.pause());
        break;
      case "ArrowLeft":
        if (a) a.currentTime = Math.max(0, a.currentTime - 5);
        break;
      case "ArrowRight":
        if (a) a.currentTime = a.currentTime + 5;
        break;
      case "m":
      case "M":
        tapNext();
        break;
      case "[":
        shiftAll(-0.1);
        break;
      case "]":
        shiftAll(0.1);
        break;
      case "j":
      case "J":
        onMove(1);
        break;
      case "k":
      case "K":
        onMove(-1);
        break;
      case "?":
        setHelp((h) => !h);
        break;
      default:
        return;
    }
    e.preventDefault();
  };
  useEffect(() => {
    const h = (e: KeyboardEvent) => keyRef.current(e);
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);

  if (!detail) return <><ErrorBox error={error} /><p className="muted">Cargando…</p></>;
  const t = detail.track;
  const lyr = detail.lyrics.find((l) => l.id === lyricsId);
  const jobReason = detail.jobs.find((j) => j.status === "review")?.error ?? null;
  const reason = lyr?.details && typeof lyr.details.review_reason === "string" ? lyr.details.review_reason : jobReason;

  return (
    <div className="editor">
      <div className="editor-head">
        <div>
          <h2>{t.title}</h2>
          <p className="muted">{[t.artist, t.album, fmtDuration(t.duration)].filter(Boolean).join(" · ")}</p>
          <p className="small mono break">{t.path}</p>
        </div>
        <button className="btn btn-ghost" onClick={() => navigate("library", { q: t.title ?? "" })}>Ver en biblioteca</button>
      </div>
      {!lyr && reason && <div className="alert alert-warn small">Motivo de la revisión: {reason}</div>}
      {lyr && (
        <div className="alert alert-info small">
          Origen: <b>{SOURCE_LABELS[lyr.source] ?? lyr.source}</b>
          {lyr.quality_score != null && <> · calidad {lyr.quality_score.toFixed(2)}</>}
          {lyr.language && <> · idioma {lyr.language}</>}
          {reason && <> · Motivo: {reason}</>}
          {t.lyrics_state === "conflict" && <> · Ya existe un archivo .lrc junto a la canción: no se modificará sin su confirmación explícita.</>}
        </div>
      )}
      <audio ref={audioRef} controls preload="metadata" className="player" src={`/api/tracks/${trackId}/audio${transcode ? "?transcode=1" : ""}`}
        onTimeUpdate={(e) => setNow(e.currentTarget.currentTime)} onError={() => !transcode && setTranscode(true)} />
      {existing?.exists && lyr && ["review", "conflict"].includes(lyr.status) && (
        <Compare existing={existing} newContent={content} newLabel={`${SOURCE_LABELS[lyr.source] ?? lyr.source}${content !== toLrc(parseLrc(lyr.content).lines) ? " · con sus correcciones" : ""}`}
          newScore={validation?.score ?? null} now={now} onSeek={playAt}
          canUseNew={!busy && !!validation?.valid}
          onKeep={keepExisting}
          onUseNew={() => setOverwriteAsk(`Se reemplazará ${existing.name} por la letra nueva (tal como está en el editor).`)}
          onEdit={() => linesRef.current?.scrollIntoView({ behavior: "smooth", block: "start" })} />
      )}
      <div className="toolbar">
        <span className="mono">{fmtTs(now)}</span>
        <span className="shift-box">
          <label className="small" htmlFor={`off-${trackId}`}>Desplazar</label>
          <input id={`off-${trackId}`} className="mono shift-input" value={offset} onChange={(e) => setOffset(e.target.value)} aria-label="Segundos a desplazar (negativo = antes)" title="Segundos; negativo adelanta la letra" />
          <span className="small">s</span>
          <button className="btn btn-sm" disabled={offsetValue() === null} onClick={() => { const d = offsetValue(); if (d !== null) shiftAll(d); }}>a todas</button>
          <button className="btn btn-sm" disabled={offsetValue() === null || activeIdx < 0} title="Desde la línea que suena ahora hasta el final" onClick={() => { const d = offsetValue(); if (d !== null) shiftFrom(Math.max(0, activeIdx), d); }}>desde la actual</button>
        </span>
        <button className="btn btn-sm" onClick={() => shiftAll(-0.1)} title="Tecla [">−0,1 s</button>
        <button className="btn btn-sm" onClick={() => shiftAll(0.1)} title="Tecla ]">+0,1 s</button>
        <button className="btn btn-sm" onClick={sortLines}>Ordenar</button>
        {isPlain && <button className="btn btn-sm btn-primary" onClick={tapNext} title="Asigna el tiempo actual a la siguiente línea sin tiempo">⏱ Marcar siguiente línea</button>}
        <button className="btn btn-sm btn-ghost" onClick={() => setRaw(raw === null ? toLrc(lines) : null)}>{raw === null ? "Editar como texto LRC" : "Volver al editor de líneas"}</button>
        <button className="btn btn-sm btn-ghost" onClick={() => setHelp(!help)} aria-expanded={help} title="Atajos de teclado (?)">⌨ Atajos</button>
      </div>
      {help && (
        <div className="alert alert-info small shortcuts">
          <dl className="kv">{SHORTCUTS.map(([k, d]) => <span key={k} style={{ display: "contents" }}><dt><kbd>{k}</kbd></dt><dd>{d}</dd></span>)}</dl>
        </div>
      )}
      {raw !== null ? (
        <textarea className="lrc-raw" value={raw} onChange={(e) => setRaw(e.target.value)} onBlur={() => { const p = parseLrc(raw); setLines(p.lines); }} spellCheck={false} />
      ) : (
        <div className="lines" ref={linesRef}>
          {lines.map((l, i) => {
            const bad = l.time !== "" && parseTs(l.time) === null;
            return (
              <div key={l.key} className={`line ${i === activeIdx ? "active" : ""}`}>
                <input className={`ts mono ${bad ? "invalid" : ""}`} value={l.time} placeholder="mm:ss.cc" onChange={(e) => update(i, { time: e.target.value })} aria-label="Tiempo" />
                <button className="btn btn-icon" title="Usar tiempo actual" onClick={() => stamp(i)}>⏱</button>
                <button className="btn btn-icon" title="−0,1 s" onClick={() => nudge(i, -0.1)}>−</button>
                <button className="btn btn-icon" title="+0,1 s" onClick={() => nudge(i, 0.1)}>+</button>
                <button className="btn btn-icon" title="Reproducir desde aquí" onClick={() => seek(i)}>▶</button>
                <button className="btn btn-icon" title="Desplazar esta línea y las siguientes según el valor de «Desplazar»" disabled={offsetValue() === null} onClick={() => { const d = offsetValue(); if (d !== null) shiftFrom(i, d); }}>⇣</button>
                <input className="txt" value={l.text} onChange={(e) => update(i, { text: e.target.value })} aria-label="Texto" />
                <button className="btn btn-icon" title="Insertar línea debajo" onClick={() => setLines((ls) => [...ls.slice(0, i + 1), { key: keySeq++, time: "", text: "" }, ...ls.slice(i + 1)])}>＋</button>
                <button className="btn btn-icon" title="Eliminar línea" onClick={() => setLines((ls) => ls.filter((_, j) => j !== i))}>✕</button>
              </div>
            );
          })}
          {lines.length === 0 && <Empty>No hay letra. Puede escribirla en modo texto LRC o reprocesar la canción.</Empty>}
          <button className="btn btn-ghost" onClick={() => setLines((ls) => [...ls, { key: keySeq++, time: fmtTs(now), text: "" }])}>＋ Añadir línea</button>
        </div>
      )}
      {validation && (
        <div className={`alert ${validation.valid ? (validation.warnings.length ? "alert-warn" : "alert-ok") : "alert-error"} small`}>
          {validation.valid ? `LRC válido · calidad estimada ${validation.score.toFixed(2)}` : `No válido: ${validation.errors.join("; ")}`}
          {validation.warnings.length > 0 && <> · {validation.warnings.join("; ")}</>}
        </div>
      )}
      <ErrorBox error={error} />
      {canPublish && (
        <label className="small publish-check">
          <input type="checkbox" checked={wantPublish} onChange={(e) => setPublish(e.target.checked)} />
          <span>Publicar en LRCLIB al guardar <span className="muted">(letra generada por Orquestarr; no se envía si LRCLIB ya tiene una sincronizada)</span></span>
        </label>
      )}
      <div className="actions wrap">
        <button className="btn btn-primary" disabled={busy || !validation?.valid} onClick={() => save(false)}>{lyr && raw === null && toLrc(parseLrc(lyr.content).lines) === content ? "Aprobar y guardar" : "Guardar correcciones"}</button>
        {lyricsId && <button className="btn btn-danger" onClick={discard}>Descartar</button>}
        <button className="btn" onClick={() => reprocess("lookup")}>Buscar de nuevo</button>
        <button className="btn" onClick={() => reprocess("align")}>Re-sincronizar</button>
        <button className="btn" onClick={() => reprocess("transcribe")}>Re-transcribir</button>
        <button className="btn btn-ghost" onClick={skip} title="No volver a buscar ni transcribir esta canción">Omitir (instrumental)</button>
      </div>
      <Modal open={overwriteAsk !== null} title="Ya existe un archivo .lrc" onClose={() => setOverwriteAsk(null)}
        footer={<><button className="btn btn-ghost" onClick={() => setOverwriteAsk(null)}>No, conservar el original</button><button className="btn btn-danger" onClick={() => save(true)}>Sí, reemplazar</button></>}>
        <p>{overwriteAsk}</p>
        <p>Si confirma, el archivo actual se copiará a <code>/data/backups/lrc/</code> antes de reemplazarlo. El audio nunca se modifica.</p>
      </Modal>
      <Card title="Otras versiones">
        <ul className="list small">
          {detail.lyrics.map((l) => (
            <li key={l.id}>
              <button className="btn btn-ghost btn-sm" onClick={() => { setLyricsId(l.id); const p = parseLrc(l.content); setLines(p.lines); setIsPlain(!p.synced); setRaw(null); }}>Cargar</button>
              #{l.id} {SOURCE_LABELS[l.source] ?? l.source} · {l.kind} · {l.status}{l.quality_score != null ? ` · ${l.quality_score.toFixed(2)}` : ""}
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}

interface Row { kind: "same" | "del" | "add"; old?: EditLine; neu?: EditLine; shifted?: boolean }

const norm = (t: string) => t.toLocaleLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^\p{L}\p{N}]+/gu, " ").trim();

/** Alinea dos letras línea a línea (subsecuencia común más larga sobre el texto normalizado). */
function diffLines(a: EditLine[], b: EditLine[]): Row[] {
  const A = a.map((l) => norm(l.text)), B = b.map((l) => norm(l.text));
  const n = A.length, m = B.length;
  const dp: Uint16Array[] = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) dp[i][j] = A[i] === B[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  const rows: Row[] = [];
  let i = 0, j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && A[i] === B[j]) {
      const ta = parseTs(a[i].time), tb = parseTs(b[j].time);
      rows.push({ kind: "same", old: a[i], neu: b[j], shifted: ta !== null && tb !== null && Math.abs(ta - tb) >= 0.3 });
      i++; j++;
    } else if (j < m && (i >= n || dp[i][j + 1] >= dp[i + 1][j])) {
      rows.push({ kind: "add", neu: b[j++] });
    } else {
      rows.push({ kind: "del", old: a[i++] });
    }
  }
  return rows;
}

function Compare({ existing, newContent, newLabel, newScore, now, onSeek, canUseNew, onKeep, onUseNew, onEdit }: {
  existing: ExistingLrc; newContent: string; newLabel: string; newScore: number | null; now: number;
  onSeek: (t: number | null) => void; canUseNew: boolean; onKeep: () => void; onUseNew: () => void; onEdit: () => void;
}) {
  const [open, setOpen] = useState(true);
  const oldLines = useMemo(() => parseLrc(existing.content ?? "").lines, [existing.content]);
  const newLines = useMemo(() => parseLrc(newContent).lines, [newContent]);
  const rows = useMemo(() => diffLines(oldLines, newLines), [oldLines, newLines]);
  const changed = rows.filter((r) => r.kind !== "same").length;
  const shifted = rows.filter((r) => r.shifted).length;
  const current = (ls: EditLine[]) => {
    let k: number | null = null;
    ls.forEach((l) => { const t = parseTs(l.time); if (t !== null && t <= now + 0.05) k = l.key; });
    return k;
  };
  const curOld = current(oldLines), curNew = current(newLines);
  const cell = (l: EditLine | undefined, cur: number | null, cls: string) => l
    ? <div className={`cmp-cell ${cls}${l.key === cur ? " playing" : ""}`} onClick={() => onSeek(parseTs(l.time))} title="Reproducir desde aquí">
        <span className="mono cmp-ts">{l.time || "—"}</span><span>{l.text || "\u00a0"}</span>
      </div>
    : <div className="cmp-cell cmp-empty" />;
  return (
    <div className="card compare">
      <div className="compare-head">
        <strong>Comparar con el .lrc existente</strong>
        <span className="small muted">
          {changed === 0 && shifted === 0 ? "Mismo texto y tiempos" : <>
            {changed > 0 && <span className="badge badge-conflict">{changed} {changed === 1 ? "línea distinta" : "líneas distintas"}</span>}{" "}
            {shifted > 0 && <span className="badge badge-plain">{shifted} con otro tiempo (≥ 0,3 s)</span>}
          </>}
        </span>
        <button className="btn btn-ghost btn-sm" onClick={() => setOpen(!open)} aria-expanded={open}>{open ? "Ocultar" : "Mostrar"}</button>
      </div>
      {open && (
        <>
          <div className="cmp-grid cmp-titles small">
            <div><b>Existente</b> · {existing.name}{existing.modified_at ? ` · ${fmtWhen(existing.modified_at)}` : ""} · {existing.line_count} líneas
              {existing.valid === false ? " · no válido" : existing.score != null ? ` · calidad ${existing.score.toFixed(2)}` : ""}{existing.synced === false ? " · sin tiempos" : ""}</div>
            <div><b>Nueva</b> · {newLabel} · {newLines.length} líneas{newScore != null ? ` · calidad ${newScore.toFixed(2)}` : ""}</div>
          </div>
          <div className="cmp-body">
            {rows.map((r, idx) => (
              <div key={idx} className="cmp-grid">
                {cell(r.old, curOld, r.kind === "del" ? "cmp-del" : r.shifted ? "cmp-shift" : "")}
                {cell(r.neu, curNew, r.kind === "add" ? "cmp-add" : r.shifted ? "cmp-shift" : "")}
              </div>
            ))}
          </div>
          <p className="small muted">Haga clic en una línea para escucharla; la línea que suena se resalta en ambas columnas.</p>
          <div className="actions wrap">
            <button className="btn" onClick={() => onSeek(null)}>▶ Reproducir</button>
            <button className="btn" onClick={onKeep}>Quedarme con la existente</button>
            <button className="btn" onClick={onEdit}>Editar la nueva</button>
            <button className="btn btn-primary" disabled={!canUseNew} onClick={onUseNew}>Usar la nueva</button>
          </div>
        </>
      )}
    </div>
  );
}
