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

type ColumnFilters = { title: string; artist: string; album: string };
type Selection = { mode: "ids"; ids: Set<number> } | { mode: "filter"; exclude: Set<number> };
type BulkActionName = "lookup" | "align" | "transcribe" | "cancel";
interface Preview { count: number; active: number; duration: number }

const ACTION_LABELS: Record<BulkActionName, string> = {
  lookup: "Buscar letras",
  align: "Sincronizar",
  transcribe: "Transcribir con IA",
  cancel: "Cancelar trabajos",
};
const EMPTY_SELECTION: Selection = { mode: "ids", ids: new Set() };

function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

function fmtHours(seconds: number): string {
  const h = seconds / 3600;
  if (h < 1) return `${Math.max(1, Math.round(seconds / 60))} min`;
  return `${h < 10 ? h.toFixed(1).replace(".", ",") : Math.round(h)} h`;
}

export default function Library({ query }: { query: URLSearchParams }) {
  const [q, setQ] = useState(query.get("q") ?? "");
  const [cols, setCols] = useState<ColumnFilters>({ title: "", artist: "", album: "" });
  const [state, setState] = useState(query.get("state") ?? "");
  const [source, setSource] = useState("");
  const [format, setFormat] = useState("");
  const [missing, setMissing] = useState(false);
  const [sort, setSort] = useState("artist");
  const [page, setPage] = useState(1);
  const [selection, setSelection] = useState<Selection>(EMPTY_SELECTION);
  const [detailId, setDetailId] = useState<number | null>(null);
  const [pending, setPending] = useState<{ action: BulkActionName; preview: Preview | null } | null>(null);
  const [busy, setBusy] = useState(false);

  const debQ = useDebounced(q);
  const debCols = useDebounced(cols);
  const filter = useMemo(
    () => ({ q: debQ, title: debCols.title, artist: debCols.artist, album: debCols.album, state, source, format, missing }),
    [debQ, debCols, state, source, format, missing],
  );
  const filterKey = JSON.stringify(filter);
  const hasFilter = Boolean(filter.q || filter.title || filter.artist || filter.album || state || source || format);
  const colsActive = Boolean(cols.title || cols.artist || cols.album);

  useEffect(() => {
    setPage(1);
    // "Todo lo filtrado" deja de tener sentido si cambia el filtro.
    setSelection((s) => (s.mode === "filter" ? EMPTY_SELECTION : s));
  }, [filterKey]);
  useEffect(() => setPage(1), [sort]);

  const facets = usePoll(() => api<Facets>("/api/tracks/facets"), 30000);
  const list = usePoll(
    () => api<{ total: number; items: Track[] }>("/api/tracks", { params: { ...filter, sort, page, size: 50 } }),
    15000,
    [filterKey, sort, page],
  );

  const items = list.data?.items ?? [];
  const total = list.data?.total ?? 0;
  const isSelected = (id: number) => (selection.mode === "filter" ? !selection.exclude.has(id) : selection.ids.has(id));
  const selectedCount = selection.mode === "filter" ? Math.max(0, total - selection.exclude.size) : selection.ids.size;
  const pageSelected = items.length > 0 && items.every((t) => isSelected(t.id));

  const toggleOne = (id: number) => {
    if (selection.mode === "filter") {
      const ex = new Set(selection.exclude);
      if (ex.has(id)) ex.delete(id);
      else ex.add(id);
      setSelection({ mode: "filter", exclude: ex });
    } else {
      const ids = new Set(selection.ids);
      if (ids.has(id)) ids.delete(id);
      else ids.add(id);
      setSelection({ mode: "ids", ids });
    }
  };
  const togglePage = () => {
    if (selection.mode === "filter") {
      const ex = new Set(selection.exclude);
      items.forEach((t) => (pageSelected ? ex.add(t.id) : ex.delete(t.id)));
      setSelection({ mode: "filter", exclude: ex });
    } else {
      const ids = new Set(selection.ids);
      items.forEach((t) => (pageSelected ? ids.delete(t.id) : ids.add(t.id)));
      setSelection({ mode: "ids", ids });
    }
  };
  const selectAllMatching = () => setSelection({ mode: "filter", exclude: new Set() });
  const clearSelection = () => setSelection(EMPTY_SELECTION);

  const bulkBody = (action: BulkActionName) =>
    selection.mode === "filter"
      ? { action, filter: { ...filter, missing: false }, exclude_ids: [...selection.exclude] }
      : { action, ids: [...selection.ids] };

  const run = async (action: BulkActionName) => {
    setBusy(true);
    try {
      const r = await api<{ created?: number; skipped?: number; affected?: number }>("/api/tracks/actions", { method: "POST", body: bulkBody(action) });
      toast(action === "cancel" ? `${r.affected} trabajos cancelados` : `${r.created} trabajos creados, ${r.skipped} omitidos (ya activos o sin datos)`);
      clearSelection();
      list.reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    } finally {
      setBusy(false);
      setPending(null);
    }
  };

  const bulk = async (action: BulkActionName) => {
    if (!selectedCount) return;
    // Las acciones pequeñas de búsqueda o cancelación se ejecutan directamente; el resto se confirma.
    if (selection.mode === "ids" && selectedCount <= 50 && (action === "lookup" || action === "cancel")) return run(action);
    setPending({ action, preview: null });
    try {
      const preview = await api<Preview>("/api/tracks/actions/preview", { method: "POST", body: bulkBody(action) });
      setPending({ action, preview });
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
      setPending(null);
    }
  };

  const stateOptions = useMemo(() => Object.entries(facets.data?.states ?? {}), [facets.data]);
  const scopeLabel = hasFilter ? "que coinciden con el filtro" : "de la biblioteca";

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
        {!missing && total > 0 && !(selection.mode === "filter" && selection.exclude.size === 0) && (
          <button className="btn" onClick={selectAllMatching} title={`Seleccionar las ${total} canciones ${scopeLabel}`}>
            Seleccionar {hasFilter ? "filtradas" : "todas"} ({total})
          </button>
        )}
        {(hasFilter || colsActive) && (
          <button className="btn btn-ghost" onClick={() => { setQ(""); setCols({ title: "", artist: "", album: "" }); setState(""); setSource(""); setFormat(""); }}>
            Quitar filtros
          </button>
        )}
      </div>
      {selectedCount > 0 && !missing && (
        <div className="bulkbar">
          <span>
            <strong>{selectedCount}</strong> seleccionadas
            {selection.mode === "filter" && <span className="small"> · todas las {scopeLabel}{selection.exclude.size ? ` (excepto ${selection.exclude.size})` : ""}</span>}
          </span>
          {(Object.keys(ACTION_LABELS) as BulkActionName[]).map((a) => (
            <button key={a} className={`btn${a === "cancel" ? " btn-danger" : ""}`} disabled={busy} onClick={() => bulk(a)}>{ACTION_LABELS[a]}</button>
          ))}
          <button className="btn btn-ghost" onClick={clearSelection}>Limpiar selección</button>
        </div>
      )}
      {selection.mode === "ids" && pageSelected && total > items.length && !missing && (
        <div className="select-hint">
          Están seleccionadas las {items.length} canciones de esta página.{" "}
          <button className="btn-link" onClick={selectAllMatching}>Seleccionar las {total} canciones {scopeLabel}</button>
        </div>
      )}
      <ErrorBox error={list.error} />
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th className="col-check"><input type="checkbox" checked={pageSelected} onChange={togglePage} aria-label="Seleccionar página" /></th>
              <th>Título</th>
              <th>Artista</th>
              <th className="hide-sm">Álbum</th>
              <th className="hide-sm">Duración</th>
              <th>Letra</th>
              <th className="hide-md">Origen</th>
              <th className="hide-md">Trabajo</th>
            </tr>
            <tr className="filter-row">
              <th className="col-check" />
              {(["title", "artist", "album"] as const).map((k) => (
                <th key={k} className={k === "album" ? "hide-sm" : undefined}>
                  <input
                    type="search"
                    className="col-filter"
                    placeholder={`Filtrar ${k === "title" ? "título" : k === "artist" ? "artista" : "álbum"}…`}
                    aria-label={`Filtrar por ${k === "title" ? "título" : k === "artist" ? "artista" : "álbum"}`}
                    value={cols[k]}
                    onChange={(e) => setCols({ ...cols, [k]: e.target.value })}
                  />
                </th>
              ))}
              <th className="hide-sm" />
              <th />
              <th className="hide-md" />
              <th className="hide-md" />
            </tr>
          </thead>
          <tbody>
            {items.map((t) => (
              <tr key={t.id} onClick={() => setDetailId(t.id)} className={`clickable${isSelected(t.id) ? " selected" : ""}`}>
                <td className="col-check" onClick={(e) => e.stopPropagation()}>
                  <input type="checkbox" checked={isSelected(t.id)} onChange={() => toggleOne(t.id)} aria-label={`Seleccionar ${t.title}`} />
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
        {!list.loading && items.length === 0 && <Empty>{hasFilter ? "No hay canciones que coincidan con el filtro." : "No hay canciones. ¿Ya escaneó la biblioteca?"}</Empty>}
      </div>
      {list.data && <Pagination page={page} size={50} total={list.data.total} onPage={setPage} />}
      {detailId !== null && <TrackDrawer id={detailId} onClose={() => setDetailId(null)} onChanged={list.reload} />}
      <Modal
        open={pending !== null}
        title={pending ? `${ACTION_LABELS[pending.action]}: confirmar` : ""}
        onClose={() => !busy && setPending(null)}
        footer={<>
          <button className="btn btn-ghost" disabled={busy} onClick={() => setPending(null)}>Volver</button>
          <button className={`btn ${pending?.action === "cancel" ? "btn-danger" : "btn-primary"}`} disabled={busy || !pending?.preview || (pending.action === "cancel" ? pending.preview.active === 0 : pending.preview.count - pending.preview.active <= 0)} onClick={() => pending && run(pending.action)}>
            {pending?.action === "cancel" ? "Cancelar trabajos" : "Encolar"}
          </button>
        </>}
      >
        {!pending?.preview ? <p className="muted">Calculando…</p> : <BulkSummary action={pending.action} preview={pending.preview} />}
      </Modal>
    </div>
  );
}

function BulkSummary({ action, preview }: { action: BulkActionName; preview: Preview }) {
  const { count, active, duration } = preview;
  if (count === 0) return <p>No hay canciones que procesar.</p>;
  if (action === "cancel") return <p>Se cancelarán los trabajos activos de <strong>{active}</strong> de las {count} canciones seleccionadas.</p>;
  const newOnes = count - active;
  return (
    <>
      <p>
        Se encolarán hasta <strong>{newOnes}</strong> trabajos sobre {count} canciones
        {active > 0 && <> ({active} ya tienen un trabajo activo y se omitirán)</>}.
      </p>
      {action === "align" && <p className="small muted">Solo se sincronizan las canciones que ya tienen una letra sin sincronizar; las demás se omiten.</p>}
      {action === "lookup" && <p className="small muted">La búsqueda no sobrescribe archivos .lrc existentes.</p>}
      {(action === "transcribe" || action === "align") && (
        <p className="small">
          Los trabajos de IA se ejecutan de uno en uno en la CPU del NAS. Audio total: {fmtHours(duration)}.
          {action === "transcribe" && <> Estimación orientativa (no medida en el N100): entre {fmtHours(duration * 2.5)} y {fmtHours(duration * 3.75)} de procesamiento.</>}
          {" "}Puede pausar o cancelar la cola en cualquier momento desde Procesamiento. Nunca se sobrescribe un .lrc existente.
        </p>
      )}
    </>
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
