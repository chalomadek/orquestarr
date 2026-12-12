import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, type Lyrics, type Track } from "../api";
import { navigate } from "../App";
import { Card, Empty, ErrorBox, Modal, Pagination, StateBadge, toast, usePoll } from "../components/ui";
import { fmtDuration, fmtTs, parseTs, SOURCE_LABELS } from "../format";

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
    re.lastIndex = 0;
    while ((m = re.exec(s))) {
      const frac = m[3] ? Number(m[3]) / Math.pow(10, m[3].length) : 0;
      times.push(Number(m[1]) * 60 + Number(m[2]) + frac);
    }
    const text = s.slice(re.lastIndex || 0).replace(/<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>/g, "").trim();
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

export default function Review({ query }: { query: URLSearchParams }) {
  const [page, setPage] = useState(1);
  const list = usePoll(() => api<{ total: number; items: Track[] }>("/api/review", { params: { page, size: 50 } }), 15000, [page]);
  const initial = Number(query.get("track")) || null;
  const [trackId, setTrackId] = useState<number | null>(initial);

  useEffect(() => {
    if (trackId === null && list.data?.items.length) setTrackId(list.data.items[0].id);
  }, [list.data, trackId]);

  return (
    <div className="page">
      <div className="page-header"><h1>Revisión</h1></div>
      <div className="review-layout">
        <aside className="review-list">
          <ErrorBox error={list.error} />
          {list.data?.items.length === 0 && <Empty>No hay canciones pendientes de revisión. 🎉</Empty>}
          <ul>
            {list.data?.items.map((t) => (
              <li key={t.id} className={t.id === trackId ? "active" : ""} onClick={() => setTrackId(t.id)}>
                <div className="cell-title">{t.title}</div>
                <div className="cell-path">{t.artist}</div>
                <div className="small"><StateBadge state={t.lyrics_state} /> {t.quality_score != null && <span className="muted">calidad {t.quality_score.toFixed(2)}</span>}</div>
                {t.review_reason && <div className="small muted clamp">{t.review_reason}</div>}
              </li>
            ))}
          </ul>
          {list.data && list.data.total > 50 && <Pagination page={page} size={50} total={list.data.total} onPage={setPage} />}
        </aside>
        <section className="review-editor">
          {trackId === null ? <Empty>Seleccione una canción.</Empty> : (
            <Editor key={trackId} trackId={trackId} onDone={() => { list.reload(); setTrackId(null); }}
              onMove={(delta) => {
                const items = list.data?.items ?? [];
                const i = items.findIndex((x) => x.id === trackId);
                const next = items[i + delta];
                if (next) setTrackId(next.id);
              }} />
          )}
        </section>
      </div>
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

  const load = useCallback(async () => {
    try {
      const d = await api<TrackDetail>(`/api/tracks/${trackId}`);
      setDetail(d);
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

  const save = async (overwrite = false) => {
    if (!detail) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ path: string; overwritten: boolean }>("/api/review/save", { method: "POST", body: { track_id: trackId, lyrics_id: lyricsId, content, overwrite } });
      toast(`Guardado ${r.path}${r.overwritten ? " (original respaldado)" : ""}`);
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

  const instrumental = async () => {
    try {
      await api(`/api/tracks/${trackId}/instrumental`, { method: "POST" });
      toast("Marcada como instrumental");
      onDone();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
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
        <div className="lines">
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
      <div className="actions wrap">
        <button className="btn btn-primary" disabled={busy || !validation?.valid} onClick={() => save(false)}>{lyr && raw === null && toLrc(parseLrc(lyr.content).lines) === content ? "Aprobar y guardar" : "Guardar correcciones"}</button>
        {lyricsId && <button className="btn btn-danger" onClick={discard}>Descartar</button>}
        <button className="btn" onClick={() => reprocess("lookup")}>Buscar de nuevo</button>
        <button className="btn" onClick={() => reprocess("align")}>Re-sincronizar</button>
        <button className="btn" onClick={() => reprocess("transcribe")}>Re-transcribir</button>
        <button className="btn btn-ghost" onClick={instrumental}>Es instrumental</button>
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
