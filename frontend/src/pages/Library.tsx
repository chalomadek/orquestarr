import { useEffect, useMemo, useState } from "react";
import { api, type Job, type Lyrics, type Track } from "../api";
import { navigate } from "../App";
import { Card, Empty, ErrorBox, JobBadge, Modal, Pagination, StateBadge, toast, usePoll } from "../components/ui";
import { fmtDate, fmtDuration, fmtWork, JOB_TYPE_LABELS, SOURCE_LABELS, STATE_LABELS } from "../format";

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
type View = "tracks" | "artist" | "album";
interface Group { by: "artist" | "album"; artist: string; album: string }
interface GroupRow extends Group { tracks: number; duration: number; done: number; pending: number }
type Selection =
  | { mode: "ids"; ids: Set<number> }
  | { mode: "filter"; exclude: Set<number> }
  | { mode: "groups"; groups: Map<string, GroupRow> };
type BulkActionName = "lookup" | "align" | "transcribe" | "cancel" | "skip" | "unskip";
interface Estimate { low: number; high: number; measured: boolean; samples: number }
interface Preview { count: number; active: number; duration: number; estimate?: Estimate; replaces?: number; omitted?: number }
interface LanguageRule { type: "artist" | "folder"; value: string; language: string }

const ACTION_LABELS: Record<BulkActionName, string> = {
  lookup: "Buscar letras",
  align: "Sincronizar",
  transcribe: "Transcribir con IA",
  cancel: "Cancelar trabajos",
  skip: "Omitir (instrumental)",
  unskip: "Quitar omisión",
};
const EMPTY_SELECTION: Selection = { mode: "ids", ids: new Set() };
const EMPTY_COLS: ColumnFilters = { title: "", artist: "", album: "" };

// Filtros rápidos: combinaciones de estados de letra.
const QUICK: { label: string; state: string }[] = [
  { label: "Todas", state: "" },
  { label: "Sin letra sincronizada", state: "unchecked,plain,none,error,review,conflict" },
  { label: "Solo texto", state: "plain" },
  { label: "Sin letra", state: "none" },
  { label: "Sin letra o por transcribir", state: "none,processing" },
  { label: "En revisión", state: "review,conflict" },
  { label: "Con error", state: "error" },
  { label: "Sincronizadas", state: "synced" },
  { label: "Omitidas", state: "skipped" },
];
const LANGS = ["es", "en", "pt", "fr", "it", "de", "ca", "ja", "ko"];

const groupKey = (g: Group) => `${g.by}\u0000${g.artist}\u0000${g.album}`;
const groupLabel = (g: Group) => (g.by === "artist" ? `Artista: ${g.artist || "(sin artista)"}` : `Álbum: ${g.album || "(sin álbum)"} — ${g.artist || "(sin artista)"}`);

function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

function SortTh({ label, col, sort, dir, onSort, className }: { label: string; col: string; sort: string; dir: string; onSort: (col: string) => void; className?: string }) {
  const active = sort === col;
  return (
    <th className={`sortable ${className ?? ""}`} aria-sort={active ? (dir === "desc" ? "descending" : "ascending") : "none"}>
      <button className="th-sort" onClick={() => onSort(col)} title="Ordenar">
        {label} <span className="sort-ind">{active ? (dir === "desc" ? "▼" : "▲") : "↕"}</span>
      </button>
    </th>
  );
}

export default function Library({ query }: { query: URLSearchParams }) {
  const [view, setView] = useState<View>("tracks");
  const [q, setQ] = useState(query.get("q") ?? "");
  const [cols, setCols] = useState<ColumnFilters>(EMPTY_COLS);
  const [state, setState] = useState(query.get("state") ?? "");
  const [source, setSource] = useState("");
  const [format, setFormat] = useState("");
  const [missing, setMissing] = useState(false);
  const [sort, setSort] = useState("artist");
  const [dir, setDir] = useState<"asc" | "desc">("asc");
  const [gSort, setGSort] = useState("name");
  const [gDir, setGDir] = useState<"asc" | "desc">("asc");
  const [groupFilter, setGroupFilter] = useState<Group[]>([]);
  const [page, setPage] = useState(1);
  const [selection, setSelection] = useState<Selection>(EMPTY_SELECTION);
  const [detailId, setDetailId] = useState<number | null>(null);
  const [pending, setPending] = useState<{ action: BulkActionName; preview: Preview | null } | null>(null);
  const [busy, setBusy] = useState(false);

  const debQ = useDebounced(q);
  const debCols = useDebounced(cols);
  const filter = useMemo(
    () => ({ q: debQ, title: debCols.title, artist: debCols.artist, album: debCols.album, state, source, format, missing, groups: view === "tracks" ? groupFilter : [] }),
    [debQ, debCols, state, source, format, missing, groupFilter, view],
  );
  const filterKey = JSON.stringify(filter);
  const hasFilter = Boolean(filter.q || filter.title || filter.artist || filter.album || state || source || format || filter.groups.length);
  const colsActive = Boolean(cols.title || cols.artist || cols.album);

  useEffect(() => {
    setPage(1);
    // "Todo lo filtrado" y la selección de grupos dejan de tener sentido si cambia el filtro.
    setSelection((s) => (s.mode === "ids" ? s : EMPTY_SELECTION));
  }, [filterKey]);
  useEffect(() => setPage(1), [sort, dir, gSort, gDir]);

  const changeView = (v: View) => {
    setView(v);
    setPage(1);
    setSelection(EMPTY_SELECTION);
    if (v !== "tracks") setMissing(false);
  };

  const params = { ...filter, groups: filter.groups.length ? JSON.stringify(filter.groups) : "" };
  const facets = usePoll(() => api<Facets>("/api/tracks/facets"), 30000);
  const list = usePoll(
    () => (view === "tracks"
      ? api<{ total: number; items: Track[] }>("/api/tracks", { params: { ...params, sort, dir, page, size: 50 } })
      : Promise.resolve(null)),
    15000,
    [filterKey, sort, dir, page, view],
  );
  const groups = usePoll(
    () => (view !== "tracks"
      ? api<{ total: number; items: GroupRow[] }>("/api/tracks/groups", { params: { ...params, groups: "", missing: "", by: view, sort: gSort, dir: gDir, page, size: 50 } })
      : Promise.resolve(null)),
    30000,
    [filterKey, gSort, gDir, page, view],
  );
  const settings = usePoll(() => (view === "artist" ? api<{ values: { language_rules: LanguageRule[] } }>("/api/settings") : Promise.resolve(null)), null, [view]);

  const items = list.data?.items ?? [];
  const groupItems = groups.data?.items ?? [];
  const total = list.data?.total ?? 0; // solo vista de canciones; en grupos el total lo da la vista previa
  const isSelected = (id: number) => (selection.mode === "filter" ? !selection.exclude.has(id) : selection.mode === "ids" && selection.ids.has(id));
  const isGroupSelected = (g: Group) => selection.mode === "filter" || (selection.mode === "groups" && selection.groups.has(groupKey(g)));
  const selectedCount =
    selection.mode === "filter" ? (view === "tracks" ? Math.max(0, total - selection.exclude.size) : null)
      : selection.mode === "groups" ? [...selection.groups.values()].reduce((n, g) => n + g.tracks, 0)
        : selection.ids.size;
  const hasSelection = selection.mode === "filter" || (selection.mode === "groups" ? selection.groups.size > 0 : selection.ids.size > 0);
  const pageSelected = view === "tracks"
    ? items.length > 0 && items.every((t) => isSelected(t.id))
    : groupItems.length > 0 && groupItems.every((g) => isGroupSelected(g));

  const toggleOne = (id: number) => {
    if (selection.mode === "filter") {
      const ex = new Set(selection.exclude);
      if (ex.has(id)) ex.delete(id);
      else ex.add(id);
      setSelection({ mode: "filter", exclude: ex });
    } else {
      const ids = new Set(selection.mode === "ids" ? selection.ids : []);
      if (ids.has(id)) ids.delete(id);
      else ids.add(id);
      setSelection({ mode: "ids", ids });
    }
  };
  const toggleGroup = (g: GroupRow) => {
    const m = new Map(selection.mode === "groups" ? selection.groups : []);
    if (selection.mode === "filter") groupItems.forEach((x) => m.set(groupKey(x), x));
    if (m.has(groupKey(g))) m.delete(groupKey(g));
    else m.set(groupKey(g), g);
    setSelection({ mode: "groups", groups: m });
  };
  const togglePage = () => {
    if (view !== "tracks") {
      if (pageSelected) return setSelection(EMPTY_SELECTION);
      const m = new Map(selection.mode === "groups" ? selection.groups : []);
      groupItems.forEach((g) => m.set(groupKey(g), g));
      return setSelection({ mode: "groups", groups: m });
    }
    if (selection.mode === "filter") {
      const ex = new Set(selection.exclude);
      items.forEach((t) => (pageSelected ? ex.add(t.id) : ex.delete(t.id)));
      setSelection({ mode: "filter", exclude: ex });
    } else {
      const ids = new Set(selection.mode === "ids" ? selection.ids : []);
      items.forEach((t) => (pageSelected ? ids.delete(t.id) : ids.add(t.id)));
      setSelection({ mode: "ids", ids });
    }
  };
  const selectAllMatching = () => setSelection({ mode: "filter", exclude: new Set() });
  const clearSelection = () => setSelection(EMPTY_SELECTION);
  const clearFilters = () => { setQ(""); setCols(EMPTY_COLS); setState(""); setSource(""); setFormat(""); setGroupFilter([]); };

  const onSort = (col: string) => {
    if (sort === col) setDir(dir === "asc" ? "desc" : "asc");
    else { setSort(col); setDir(col === "updated" ? "desc" : "asc"); }
  };
  const onGSort = (col: string) => {
    if (gSort === col) setGDir(gDir === "asc" ? "desc" : "asc");
    else { setGSort(col); setGDir(col === "name" ? "asc" : "desc"); }
  };
  const openGroup = (g: Group) => {
    setGroupFilter([{ by: g.by, artist: g.artist, album: g.album }]);
    setCols(EMPTY_COLS);
    setView("tracks");
    setSort(g.by === "album" ? "path" : "album");
    setDir("asc");
    setSelection(EMPTY_SELECTION);
  };

  const bulkBody = (action: BulkActionName) => {
    const base = { ...filter, missing: false };
    if (selection.mode === "filter") return { action, filter: base, exclude_ids: [...selection.exclude] };
    if (selection.mode === "groups") return { action, filter: { ...base, groups: [...selection.groups.values()].map(({ by, artist, album }) => ({ by, artist, album })) } };
    return { action, ids: [...selection.ids] };
  };

  const run = async (action: BulkActionName) => {
    setBusy(true);
    try {
      const r = await api<{ created?: number; skipped?: number; affected?: number; replaced?: number }>("/api/tracks/actions", { method: "POST", body: bulkBody(action) });
      toast(action === "cancel" ? `${r.affected} trabajos cancelados`
        : action === "skip" ? `${songs(r.created ?? 0)} ${r.created === 1 ? "omitida" : "omitidas"}: no se volverán a buscar ni transcribir`
        : action === "unskip" ? `${songs(r.created ?? 0)} ${r.created === 1 ? "vuelve" : "vuelven"} a procesarse (se buscará su letra)${r.skipped ? `; ${r.skipped} no estaban omitidas` : ""}`
        : action === "lookup" ? `${r.created} búsquedas creadas${r.replaced ? ` (${r.replaced} transcripciones pendientes reemplazadas)` : ""}, ${r.skipped} omitidas. Resultado por fuente en Procesamiento.`
        : `${r.created} trabajos creados, ${r.skipped} omitidos (ya activos o sin datos)`);
      clearSelection();
      list.reload();
      groups.reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    } finally {
      setBusy(false);
      setPending(null);
    }
  };

  const bulk = async (action: BulkActionName) => {
    if (!hasSelection) return;
    // Las acciones pequeñas de búsqueda o cancelación se ejecutan directamente; el resto se confirma.
    if (selection.mode === "ids" && selection.ids.size <= 50 && (action === "lookup" || action === "cancel")) return run(action);
    // «Omitir» y «Quitar omisión» siempre muestran la confirmación con el recuento.
    setPending({ action, preview: null });
    try {
      const preview = await api<Preview>("/api/tracks/actions/preview", { method: "POST", body: bulkBody(action) });
      setPending({ action, preview });
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
      setPending(null);
    }
  };

  const rules = settings.data?.values.language_rules ?? [];
  const ruleFor = (artist: string) => rules.find((r) => r.type === "artist" && r.value.toLocaleLowerCase() === artist.toLocaleLowerCase())?.language ?? "";
  const setArtistLanguage = async (artist: string, lang: string) => {
    const next = rules.filter((r) => !(r.type === "artist" && r.value.toLocaleLowerCase() === artist.toLocaleLowerCase()));
    if (lang) next.push({ type: "artist", value: artist, language: lang });
    try {
      await api("/api/settings", { method: "PUT", body: { values: { language_rules: next } } });
      toast(lang ? `Idioma de ${artist}: ${lang}` : `${artist}: detección automática`);
      settings.reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  const stateOptions = useMemo(() => Object.entries(facets.data?.states ?? {}), [facets.data]);
  const scopeLabel = hasFilter ? "que coinciden con el filtro" : "de la biblioteca";
  const quickActive = QUICK.find((x) => x.state === state);
  const countLabel = selectedCount === null ? `Todas las canciones ${scopeLabel}` : `${selectedCount.toLocaleString("es-CL")} canciones seleccionadas`;

  return (
    <div className="page">
      <div className="page-header">
        <h1>Biblioteca</h1>
        <div className="tabs view-tabs" role="tablist">
          {([["tracks", "Canciones"], ["artist", "Artistas"], ["album", "Álbumes"]] as const).map(([k, label]) => (
            <button key={k} role="tab" aria-selected={view === k} className={`tab ${view === k ? "active" : ""}`} onClick={() => changeView(k)}>{label}</button>
          ))}
        </div>
      </div>
      <div className="filters">
        <input className="search" type="search" placeholder="Buscar por artista, título, álbum o ruta…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Buscar" />
        <select value={state} onChange={(e) => setState(e.target.value)} aria-label="Estado">
          <option value="">Todos los estados</option>
          <optgroup label="Estado">
            {stateOptions.map(([k, v]) => <option key={k} value={k}>{STATE_LABELS[k] ?? k} ({v})</option>)}
          </optgroup>
          <optgroup label="Agrupados">
            {QUICK.filter((x) => x.state.includes(",") || x.state === "skipped").map((x) => <option key={x.state} value={x.state}>{x.label}</option>)}
          </optgroup>
        </select>
        <select value={source} onChange={(e) => setSource(e.target.value)} aria-label="Origen">
          <option value="">Todos los orígenes</option>
          {Object.entries(facets.data?.sources ?? {}).map(([k, v]) => <option key={k} value={k}>{SOURCE_LABELS[k] ?? k} ({v})</option>)}
        </select>
        <select value={format} onChange={(e) => setFormat(e.target.value)} aria-label="Formato">
          <option value="">Todos los formatos</option>
          {Object.entries(facets.data?.formats ?? {}).map(([k, v]) => <option key={k} value={k}>{k.toUpperCase()} ({v})</option>)}
        </select>
        {view === "tracks" && (
          <select value={["path", "updated"].includes(sort) ? sort : ""} onChange={(e) => e.target.value && (setSort(e.target.value), setDir(e.target.value === "updated" ? "desc" : "asc"))} aria-label="Otros órdenes">
            <option value="">Más órdenes…</option>
            <option value="path">Ruta</option>
            <option value="updated">Última actualización</option>
          </select>
        )}
        {view === "tracks" && <label className="check"><input type="checkbox" checked={missing} onChange={(e) => setMissing(e.target.checked)} /> Eliminadas ({facets.data?.missing ?? 0})</label>}
        {!missing && (view !== "tracks" ? groupItems.length > 0 : total > 0) && selection.mode !== "filter" && (
          <button className="btn" onClick={selectAllMatching} title={`Seleccionar todas las canciones ${scopeLabel}`}>
            Seleccionar {hasFilter ? "filtradas" : "todas"}{view === "tracks" ? ` (${total.toLocaleString("es-CL")})` : ""}
          </button>
        )}
        {(hasFilter || colsActive) && <button className="btn btn-ghost" onClick={clearFilters}>Quitar filtros</button>}
      </div>
      <div className="chips" role="group" aria-label="Filtros rápidos">
        {QUICK.map((x) => (
          <button key={x.label} className={`chip ${state === x.state ? "active" : ""}`} aria-pressed={state === x.state} onClick={() => setState(x.state)}>{x.label}</button>
        ))}
        {!quickActive && state && <span className="chip active">{STATE_LABELS[state] ?? state}</span>}
        {view === "tracks" && groupFilter.map((g) => (
          <span key={groupKey(g)} className="chip chip-group">{groupLabel(g)} <button className="chip-x" aria-label="Quitar" onClick={() => setGroupFilter(groupFilter.filter((x) => groupKey(x) !== groupKey(g)))}>✕</button></span>
        ))}
      </div>
      {hasSelection && !missing && (
        <div className="bulkbar">
          <span>
            <strong>{countLabel}</strong>
            {selection.mode === "filter" && selectedCount !== null && <span className="small"> · todas las {scopeLabel}{selection.exclude.size ? ` (excepto ${selection.exclude.size})` : ""}</span>}
            {selection.mode === "groups" && <span className="small"> · {selection.groups.size} {view === "artist" ? "artista(s)" : "álbum(es)"}</span>}
          </span>
          {(Object.keys(ACTION_LABELS) as BulkActionName[]).map((a) => (
            <button key={a} className={`btn${a === "cancel" ? " btn-danger" : ""}`} disabled={busy} onClick={() => bulk(a)}>{ACTION_LABELS[a]}</button>
          ))}
          <button className="btn btn-ghost" onClick={clearSelection}>Limpiar selección</button>
        </div>
      )}
      {view === "tracks" && selection.mode === "ids" && pageSelected && total > items.length && !missing && (
        <div className="select-hint">
          Están seleccionadas las {items.length} canciones de esta página.{" "}
          <button className="btn-link" onClick={selectAllMatching}>Seleccionar las {total.toLocaleString("es-CL")} canciones {scopeLabel}</button>
        </div>
      )}
      <ErrorBox error={view === "tracks" ? list.error : groups.error} />
      {view === "tracks" ? (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th className="col-check"><input type="checkbox" checked={pageSelected} onChange={togglePage} aria-label="Seleccionar página" /></th>
                <SortTh label="Título" col="title" sort={sort} dir={dir} onSort={onSort} />
                <SortTh label="Artista" col="artist" sort={sort} dir={dir} onSort={onSort} />
                <SortTh label="Álbum" col="album" sort={sort} dir={dir} onSort={onSort} className="hide-sm" />
                <SortTh label="Duración" col="duration" sort={sort} dir={dir} onSort={onSort} className="hide-sm" />
                <SortTh label="Letra" col="state" sort={sort} dir={dir} onSort={onSort} />
                <th className="hide-md">Origen</th>
                <th className="hide-md">Trabajo</th>
              </tr>
              <tr className="filter-row">
                <th className="col-check" />
                {(["title", "artist", "album"] as const).map((k) => {
                  const name = k === "title" ? "título" : k === "artist" ? "artista" : "álbum";
                  return (
                    <th key={k} className={k === "album" ? "hide-sm" : undefined}>
                      <input type="search" className="col-filter" placeholder={`Filtrar ${name}…`} aria-label={`Filtrar por ${name}`}
                        value={cols[k]} onChange={(e) => setCols({ ...cols, [k]: e.target.value })} />
                    </th>
                  );
                })}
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
                  <td><StateBadge state={t.skipped ? "skipped" : t.lyrics_state} /></td>
                  <td className="hide-md small">{t.lyrics_source ? SOURCE_LABELS[t.lyrics_source] ?? t.lyrics_source : "—"}</td>
                  <td className="hide-md">{t.job_status ? <span className="small">{JOB_TYPE_LABELS[t.job_type ?? ""]} <JobBadge status={t.job_status} /></span> : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!list.loading && items.length === 0 && <Empty>{hasFilter ? "No hay canciones que coincidan con el filtro." : "No hay canciones. ¿Ya escaneó la biblioteca?"}</Empty>}
        </div>
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th className="col-check"><input type="checkbox" checked={pageSelected} onChange={togglePage} aria-label="Seleccionar página" /></th>
                <SortTh label={view === "artist" ? "Artista" : "Álbum"} col="name" sort={gSort} dir={gDir} onSort={onGSort} />
                <SortTh label="Canciones" col="tracks" sort={gSort} dir={gDir} onSort={onGSort} />
                <th>Con letra sincronizada</th>
                <SortTh label="Pendientes" col="pending" sort={gSort} dir={gDir} onSort={onGSort} className="hide-sm" />
                <SortTh label="Duración" col="duration" sort={gSort} dir={gDir} onSort={onGSort} className="hide-sm" />
                {view === "artist" && <th className="hide-sm" title="Idioma usado por la IA para este artista">Idioma IA</th>}
              </tr>
            </thead>
            <tbody>
              {groupItems.map((g) => {
                const pct = g.tracks ? Math.round((g.done / g.tracks) * 100) : 0;
                return (
                  <tr key={groupKey(g)} className={`clickable${isGroupSelected(g) ? " selected" : ""}`} onClick={() => openGroup(g)} title="Ver canciones">
                    <td className="col-check" onClick={(e) => e.stopPropagation()}>
                      <input type="checkbox" checked={isGroupSelected(g)} onChange={() => toggleGroup(g)} aria-label={`Seleccionar ${g.album || g.artist}`} />
                    </td>
                    <td>
                      <div className="cell-title">{(view === "artist" ? g.artist : g.album) || <span className="muted">(sin {view === "artist" ? "artista" : "álbum"})</span>}</div>
                      {view === "album" && <div className="cell-path">{g.artist || "(sin artista)"}</div>}
                    </td>
                    <td className="mono">{g.tracks}</td>
                    <td>
                      <div className="coverage"><div className="progress"><div style={{ width: `${pct}%` }} /></div><span className="small mono">{g.done}/{g.tracks}</span></div>
                    </td>
                    <td className="hide-sm mono">{g.pending}</td>
                    <td className="hide-sm mono">{fmtDuration(g.duration)}</td>
                    {view === "artist" && (
                      <td className="hide-sm" onClick={(e) => e.stopPropagation()}>
                        {g.artist ? (
                          <select className="select-sm" value={ruleFor(g.artist)} onChange={(e) => setArtistLanguage(g.artist, e.target.value)} aria-label={`Idioma de ${g.artist}`}>
                            <option value="">Automático</option>
                            {[...new Set([...LANGS, ruleFor(g.artist)].filter(Boolean))].map((l) => <option key={l} value={l}>{l}</option>)}
                          </select>
                        ) : "—"}
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
          {!groups.loading && groupItems.length === 0 && <Empty>No hay {view === "artist" ? "artistas" : "álbumes"} que coincidan con el filtro.</Empty>}
        </div>
      )}
      {view === "tracks" && list.data && <Pagination page={page} size={50} total={list.data.total} onPage={setPage} />}
      {view !== "tracks" && groups.data && <Pagination page={page} size={50} total={groups.data.total} onPage={setPage} />}
      {detailId !== null && <TrackDrawer id={detailId} onClose={() => setDetailId(null)} onChanged={list.reload} />}
      <Modal
        open={pending !== null}
        title={pending ? `${ACTION_LABELS[pending.action]}: confirmar` : ""}
        onClose={() => !busy && setPending(null)}
        footer={<>
          <button className="btn btn-ghost" disabled={busy} onClick={() => setPending(null)}>Volver</button>
          <button className={`btn ${pending?.action === "cancel" ? "btn-danger" : "btn-primary"}`} disabled={busy || !pending?.preview || (pending.action === "cancel" ? pending.preview.active === 0
            : pending.action === "skip" ? pending.preview.count === 0
            : pending.action === "unskip" ? !pending.preview.omitted
            : pending.preview.count - pending.preview.active - (pending.preview.omitted ?? 0) <= 0)} onClick={() => pending && run(pending.action)}>
            {pending?.action === "cancel" ? "Cancelar trabajos" : pending?.action === "skip" ? "Omitir" : pending?.action === "unskip" ? "Quitar omisión" : "Encolar"}
          </button>
        </>}
      >
        {!pending?.preview ? <p className="muted">Calculando…</p> : <BulkSummary action={pending.action} preview={pending.preview} />}
      </Modal>
    </div>
  );
}

const songs = (n: number) => `${n.toLocaleString("es-CL")} ${n === 1 ? "canción" : "canciones"}`;

function BulkSummary({ action, preview }: { action: BulkActionName; preview: Preview }) {
  const { count, active, duration, estimate } = preview;
  if (count === 0) return <p>No hay canciones que procesar.</p>;
  if (action === "cancel") return <p>Se cancelarán los trabajos activos de <strong>{active}</strong> de las {count} canciones seleccionadas.</p>;
  const omitted = preview.omitted ?? 0;
  if (action === "skip") return (
    <>
      <p>Se {count === 1 ? "omitirá" : "omitirán"} <strong>{songs(count)}</strong>{omitted > 0 && <> ({omitted} ya lo {omitted === 1 ? "estaba" : "estaban"})</>}.</p>
      <p className="small muted">No se volverán a buscar ni transcribir, ni siquiera si cambia el archivo o se eligen en otra acción masiva. Se cancelan sus trabajos activos y las letras en revisión. Los archivos .lrc existentes no se tocan. Se puede deshacer con «Quitar omisión».</p>
    </>
  );
  if (action === "unskip") return (
    <p>{omitted > 0 ? <>Se quitará la omisión de <strong>{songs(omitted)}</strong> y se buscará su letra de nuevo.</> : "Ninguna de las canciones elegidas está omitida."}</p>
  );
  const newOnes = count - active - omitted;
  return (
    <>
      <p>
        Se encolarán hasta <strong>{newOnes.toLocaleString("es-CL")}</strong> trabajos sobre {count.toLocaleString("es-CL")} canciones
        {active > 0 && <> ({active} ya tienen un trabajo activo y se saltarán)</>}.
      </p>
      {omitted > 0 && <p className="small">{omitted.toLocaleString("es-CL")} están marcadas como omitidas (instrumentales) y se saltarán.</p>}
      {action === "align" && <p className="small muted">Solo se sincronizan las canciones que ya tienen una letra sin sincronizar; las demás se omiten.</p>}
      {action === "lookup" && (
        <>
          {!!preview.replaces && <p className="small">Se cancelarán <strong>{preview.replaces.toLocaleString("es-CL")}</strong> transcripciones pendientes (aún sin empezar) para buscar antes la letra; si no aparece en ninguna fuente, vuelven a la cola de IA.</p>}
          <p className="small muted">Busca en los archivos locales, LRCLIB y las fuentes activadas en Configuración. No sobrescribe archivos .lrc existentes. El resultado por fuente se ve en Procesamiento.</p>
        </>
      )}
      {(action === "transcribe" || action === "align") && (
        <p className="small">
          Los trabajos de IA se ejecutan de uno en uno en la CPU del NAS. Audio total: {fmtWork(duration)}.
          {estimate && estimate.high > 0 && (estimate.measured
            ? <> Tiempo de procesamiento estimado con {estimate.samples} trabajos ya medidos en este NAS: entre {fmtWork(estimate.low)} y {fmtWork(estimate.high)}{action === "align" ? " (como máximo; las que no tienen letra se omiten)" : ""}.</>
            : <> Estimación inicial orientativa (aún sin mediciones propias): entre {fmtWork(estimate.low)} y {fmtWork(estimate.high)}. Se ajustará sola tras unos pocos trabajos.</>)}
          {" "}Respeta el horario de IA configurado. Puede pausar o cancelar la cola en cualquier momento desde Procesamiento. Nunca se sobrescribe un .lrc existente.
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

  const toggleSkip = async (skip: boolean) => {
    if (skip && !window.confirm("¿Omitir esta canción? No se volverá a buscar ni transcribir su letra. Se puede deshacer.")) return;
    try {
      await api(`/api/tracks/${id}/${skip ? "skip" : "unskip"}`, { method: "POST" });
      toast(skip ? "Canción omitida" : "Se quitó la omisión; se buscará la letra");
      reload();
      onChanged();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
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
              <dt>Estado</dt><dd><StateBadge state={t.skipped ? "skipped" : t.lyrics_state} /> {t.lyrics_source && <span className="small">({SOURCE_LABELS[t.lyrics_source] ?? t.lyrics_source})</span>}</dd>
              <dt>Letras locales</dt><dd className="small">{t.has_external_lrc ? "LRC externo · " : ""}{t.has_embedded_synced ? "incrustada sincronizada · " : ""}{t.has_embedded_plain ? "incrustada sin sincronizar" : ""}{!t.has_external_lrc && !t.has_embedded_synced && !t.has_embedded_plain ? "ninguna" : ""}</dd>
              <dt>Último escaneo</dt><dd>{fmtDate(t.last_scanned_at)}</dd>
            </dl>
            {!t.missing && (
              <div className="actions wrap">
                <button className="btn" onClick={() => reprocess("lookup")}>Buscar letra</button>
                <button className="btn" onClick={() => reprocess("align")}>Sincronizar texto</button>
                <button className="btn" onClick={() => setConfirm("transcribe")}>Transcribir con IA</button>
                {["review", "conflict"].includes(t.lyrics_state) && <button className="btn btn-primary" onClick={() => navigate("review", { track: t.id })}>Revisar</button>}
                {t.skipped
                  ? <button className="btn" onClick={() => toggleSkip(false)}>Quitar omisión</button>
                  : <button className="btn btn-ghost" onClick={() => toggleSkip(true)}>Omitir (instrumental)</button>}
              </div>
            )}
            {current && (
              <Card title={`Letra actual (${SOURCE_LABELS[current.source] ?? current.source})`}>
                <pre className="lyrics-pre">{current.content}</pre>
              </Card>
            )}
            {current && <LrclibPublishBox id={id} lyricsId={current.id} />}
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

interface Publication { id: number; status: string; message: string | null; trigger: string; updated_at: string; published_at: string | null }
interface TrackPublish { enabled: boolean; lyrics_id: number | null; eligible: boolean; reason: string | null; publication: Publication | null; last_published: Publication | null }

const PUB_LABELS: Record<string, string> = { pending: "En cola", publishing: "Publicando…", published: "Publicada", skipped: "No enviada", error: "Error" };

function LrclibPublishBox({ id, lyricsId }: { id: number; lyricsId: number }) {
  const { data, reload } = usePoll(() => api<TrackPublish>(`/api/tracks/${id}/lrclib-publish`), 5000, [id, lyricsId]);
  const [busy, setBusy] = useState(false);
  if (!data?.enabled) return null;
  const pub = data.publication;
  const publishNow = async () => {
    setBusy(true);
    try {
      await api(`/api/tracks/${id}/lrclib-publish`, { method: "POST" });
      toast("En cola para publicar en LRCLIB");
      reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    } finally {
      setBusy(false);
    }
  };
  const active = pub && ["pending", "publishing"].includes(pub.status);
  const done = pub && pub.status === "published";
  return (
    <Card title="Publicar en LRCLIB">
      {pub ? (
        <p className="small">
          <span className={`badge badge-pub-${pub.status}`}>{PUB_LABELS[pub.status] ?? pub.status}</span>{" "}
          {pub.status === "published" ? fmtDate(pub.published_at) : fmtDate(pub.updated_at)}
          {pub.message && pub.status !== "published" && <span className="muted"> · {pub.message}</span>}
        </p>
      ) : data.last_published ? (
        <p className="small muted">Una versión anterior de la letra se publicó el {fmtDate(data.last_published.published_at)}.</p>
      ) : null}
      {!data.eligible && <p className="small muted">No se puede publicar: {data.reason}.</p>}
      {data.eligible && !active && !done && (
        <div className="actions">
          <button className="btn" disabled={busy} onClick={publishNow}>{pub?.status === "skipped" ? "Volver a intentar" : pub?.status === "error" ? "Reintentar" : "Publicar en LRCLIB"}</button>
        </div>
      )}
    </Card>
  );
}
