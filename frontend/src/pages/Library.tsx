import { useEffect, useMemo, useState } from "react";
import { api, type Job, type Lyrics, type Track } from "../api";
import { navigate } from "../App";
import { Card, Empty, ErrorBox, JobBadge, Modal, Pagination, StateBadge, toast, usePoll } from "../components/ui";
import { fmtDate, fmtDuration, JOB_TYPE_LABELS, SOURCE_LABELS, STATE_LABELS } from "../format";

interface Facets {
  states: Record<string, number>;
  sources: Record<string, number>;
  formats: Record<string, number>;
  missing: number;
}

interface TrackDetail {
  track: Track;
  lyrics: Lyrics[];
  jobs: Job[];
  history: { id: number; event: string; message: string; created_at: string; username: string | null }[];
}

export default function Library({ query }: { query: URLSearchParams }) {
  const [q, setQ] = useState(query.get("q") ?? "");
  const [debounced, setDebounced] = useState(q);
  const [state, setState] = useState(query.get("state") ?? "");
  const [source, setSource] = useState("");
  const [format, setFormat] = useState("");
  const [missing, setMissing] = useState(false);
  const [sort, setSort] = useState("artist");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [detailId, setDetailId] = useState<number | null>(null);

  useEffect(() => {
    const t = setTimeout(() => setDebounced(q), 300);
    return () => clearTimeout(t);
  }, [q]);
  useEffect(() => setPage(1), [debounced, state, source, format, missing, sort]);

  const facets = usePoll(() => api<Facets>("/api/tracks/facets"), 30000);
  const list = usePoll(
    () => api<{ total: number; items: Track[] }>("/api/tracks", { params: { q: debounced, state, source, format, missing, sort, page, size: 50 } }),
    15000,
    [debounced, state, source, format, missing, sort, page],
  );

  const items = list.data?.items ?? [];
  const allSelected = items.length > 0 && items.every((t) => selected.has(t.id));
  const toggleAll = () => {
    const next = new Set(selected);
    if (allSelected) items.forEach((t) => next.delete(t.id));
    else items.forEach((t) => next.add(t.id));
    setSelected(next);
  };

  const bulk = async (action: string) => {
    if (!selected.size) return;
    try {
      const r = await api<{ created?: number; skipped?: number; affected?: number }>("/api/tracks/actions", { method: "POST", body: { ids: [...selected], action } });
      toast(action === "cancel" ? `${r.affected} trabajos cancelados` : `${r.created} trabajos creados, ${r.skipped} omitidos (ya activos o sin datos)`);
      setSelected(new Set());
      list.reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  const stateOptions = useMemo(() => Object.entries(facets.data?.states ?? {}), [facets.data]);

  return (
    <div className="page">
      <div className="page-header">
        <h1>Biblioteca</h1>
      </div>
      <div className="filters">
        <input className="search" type="search" placeholder="Buscar por artista, título, álbum o ruta…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Buscar" />
        <select value={state} onChange={(e) => setState(e.target.value)} aria-label="Estado">
          <option value="">Todos los estados</option>
          {stateOptions.map(([k, v]) => <option key={k} value={k}>{STATE_LABELS[k] ?? k} ({v})</option>)}
        </select>
        <select value={source} onChange={(e) => setSource(e.target.value)} aria-label="Origen">
          <option value="">Todos los orígenes</option>
          {Object.entries(facets.data?.sources ?? {}).map(([k, v]) => <option key={k} value={k}>{SOURCE_LABELS[k] ?? k} ({v})</option>)}
        </select>
        <select value={format} onChange={(e) => setFormat(e.target.value)} aria-label="Formato">
          <option value="">Todos los formatos</option>
          {Object.entries(facets.data?.formats ?? {}).map(([k, v]) => <option key={k} value={k}>{k.toUpperCase()} ({v})</option>)}
        </select>
        <select value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Ordenar">
          <option value="artist">Artista</option>
          <option value="title">Título</option>
          <option value="album">Álbum</option>
          <option value="path">Ruta</option>
          <option value="duration">Duración</option>
          <option value="state">Estado</option>
          <option value="updated">Actualización</option>
        </select>
        <label className="check"><input type="checkbox" checked={missing} onChange={(e) => setMissing(e.target.checked)} /> Eliminadas ({facets.data?.missing ?? 0})</label>
      </div>
      {selected.size > 0 && (
        <div className="bulkbar">
          <span>{selected.size} seleccionadas</span>
          <button className="btn" onClick={() => bulk("lookup")}>Buscar letras</button>
          <button className="btn" onClick={() => bulk("align")}>Sincronizar</button>
          <button className="btn" onClick={() => bulk("transcribe")}>Transcribir</button>
          <button className="btn btn-danger" onClick={() => bulk("cancel")}>Cancelar trabajos</button>
          <button className="btn btn-ghost" onClick={() => setSelected(new Set())}>Limpiar selección</button>
        </div>
      )}
      <ErrorBox error={list.error} />
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th className="col-check"><input type="checkbox" checked={allSelected} onChange={toggleAll} aria-label="Seleccionar página" /></th>
              <th>Título</th>
              <th>Artista</th>
              <th className="hide-sm">Álbum</th>
              <th className="hide-sm">Duración</th>
              <th>Letra</th>
              <th className="hide-md">Origen</th>
              <th className="hide-md">Trabajo</th>
            </tr>
          </thead>
          <tbody>
            {items.map((t) => (
              <tr key={t.id} onClick={() => setDetailId(t.id)} className="clickable">
                <td className="col-check" onClick={(e) => e.stopPropagation()}>
                  <input type="checkbox" checked={selected.has(t.id)} onChange={() => {
                    const n = new Set(selected);
                    if (n.has(t.id)) n.delete(t.id);
                    else n.add(t.id);
                    setSelected(n);
                  }} aria-label={`Seleccionar ${t.title}`} />
                </td>
                <td>
                  <div className="cell-title">{t.title || "—"}</div>
                  <div className="cell-path" title={t.path}>{t.path}</div>
                </td>
                <td>{t.artist || "—"}</td>
                <td className="hide-sm">{t.album || "—"}</td>
                <td className="hide-sm mono">{fmtDuration(t.duration)}</td>
                <td><StateBadge state={t.lyrics_state} /></td>
                <td className="hide-md small">{t.lyrics_source ? SOURCE_LABELS[t.lyrics_source] ?? t.lyrics_source : "—"}</td>
                <td className="hide-md">{t.job_status ? <span className="small">{JOB_TYPE_LABELS[t.job_type ?? ""]} <JobBadge status={t.job_status} /></span> : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {!list.loading && items.length === 0 && <Empty>No hay canciones que coincidan. ¿Ya escaneó la biblioteca?</Empty>}
      </div>
      {list.data && <Pagination page={page} size={50} total={list.data.total} onPage={setPage} />}
      {detailId !== null && <TrackDrawer id={detailId} onClose={() => setDetailId(null)} onChanged={list.reload} />}
    </div>
  );
}

function TrackDrawer({ id, onClose, onChanged }: { id: number; onClose: () => void; onChanged: () => void }) {
  const { data, error, reload } = usePoll(() => api<TrackDetail>(`/api/tracks/${id}`), 5000, [id]);
  const [confirm, setConfirm] = useState<string | null>(null);

  const reprocess = async (mode: string) => {
    try {
      await api(`/api/tracks/${id}/reprocess`, { method: "POST", body: { mode } });
      toast("Trabajo encolado");
      reload();
      onChanged();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
    setConfirm(null);
  };

  const t = data?.track;
  const current = data?.lyrics.find((l) => ["written", "found"].includes(l.status));
  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside className="drawer" onClick={(e) => e.stopPropagation()} aria-label="Detalle de canción">
        <button className="btn btn-ghost drawer-close" onClick={onClose} aria-label="Cerrar">✕</button>
        <ErrorBox error={error} />
        {t && (
          <>
            <h2>{t.title}</h2>
            <p className="muted">{t.artist} · {t.album}</p>
            <dl className="kv">
              <dt>Ruta</dt><dd className="mono small break">{t.path}</dd>
              <dt>Duración</dt><dd>{fmtDuration(t.duration)} · {t.format.toUpperCase()}</dd>
              <dt>Estado</dt><dd><StateBadge state={t.lyrics_state} /> {t.lyrics_source && <span className="small">({SOURCE_LABELS[t.lyrics_source] ?? t.lyrics_source})</span>}</dd>
              <dt>Letras locales</dt><dd className="small">{t.has_external_lrc ? "LRC externo · " : ""}{t.has_embedded_synced ? "incrustada sincronizada · " : ""}{t.has_embedded_plain ? "incrustada sin sincronizar" : ""}{!t.has_external_lrc && !t.has_embedded_synced && !t.has_embedded_plain ? "ninguna" : ""}</dd>
              <dt>Último escaneo</dt><dd>{fmtDate(t.last_scanned_at)}</dd>
            </dl>
            {!t.missing && (
              <div className="actions wrap">
                <button className="btn" onClick={() => reprocess("lookup")}>Buscar letra</button>
                <button className="btn" onClick={() => reprocess("align")}>Sincronizar texto</button>
                <button className="btn" onClick={() => setConfirm("transcribe")}>Transcribir con IA</button>
                {["review", "conflict"].includes(t.lyrics_state) && <button className="btn btn-primary" onClick={() => navigate("review", { track: t.id })}>Revisar</button>}
              </div>
            )}
            {current && (
              <Card title={`Letra actual (${SOURCE_LABELS[current.source] ?? current.source})`}>
                <pre className="lyrics-pre">{current.content}</pre>
              </Card>
            )}
            <Card title="Trabajos">
              {data!.jobs.length === 0 ? <p className="muted">Sin trabajos.</p> : (
                <ul className="list">
                  {data!.jobs.map((j) => (
                    <li key={j.id}>
                      <span>{JOB_TYPE_LABELS[j.type]} #{j.id}</span> <JobBadge status={j.status} />
                      <span className="muted small"> {fmtDate(j.created_at)}</span>
                      {j.error && <div className="small text-bad">{j.error}</div>}
                    </li>
                  ))}
                </ul>
              )}
            </Card>
            <Card title="Historial">
              <ul className="list small">
                {data!.history.map((h) => <li key={h.id}><span className="muted">{fmtDate(h.created_at)}</span> {h.message}{h.username ? ` (${h.username})` : ""}</li>)}
              </ul>
            </Card>
          </>
        )}
        <Modal open={confirm === "transcribe"} title="Transcribir con IA" onClose={() => setConfirm(null)}
          footer={<><button className="btn btn-ghost" onClick={() => setConfirm(null)}>Cancelar</button><button className="btn btn-primary" onClick={() => reprocess("transcribe")}>Encolar</button></>}>
          <p>La transcripción se ejecuta en la CPU del NAS (Demucs + Faster-Whisper + alineamiento) y puede tardar varios minutos por canción. El resultado se guarda automáticamente solo si supera los controles de calidad; si no, quedará en revisión.</p>
        </Modal>
      </aside>
    </div>
  );
}
