import { useEffect, useMemo, useState } from "react";
import { api, type Job, type Lyrics, type Track } from "../api";
import { navigate } from "../App";
import { Card, Empty, ErrorBox, JobBadge, Modal, Pagination, StateBadge, toast, usePoll } from "../components/ui";
import { fmtDate, fmtDuration, fmtWork, jobTypeLabel, sourceLabel, stateLabel } from "../format";
import { fmtNum, t, tDyn, tn, type Key } from "../i18n";
import { tj } from "../i18n/rich";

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
type BulkActionName = "lookup" | "align" | "transcribe" | "cancel" | "skip" | "unskip" | "embed";
interface Estimate { low: number; high: number; measured: boolean; samples: number }
interface Preview { count: number; active: number; duration: number; estimate?: Estimate; replaces?: number; omitted?: number; eligible?: number }
interface LanguageRule { type: "artist" | "folder"; value: string; language: string }

const ACTIONS: BulkActionName[] = ["lookup", "align", "transcribe", "cancel", "skip", "unskip"];
const actionLabel = (a: BulkActionName) => t(`library.action.${a}` as Key);
const EMPTY_SELECTION: Selection = { mode: "ids", ids: new Set() };
const EMPTY_COLS: ColumnFilters = { title: "", artist: "", album: "" };

// Filtros rápidos: combinaciones de estados de letra.
const QUICK: { label: Key; state: string }[] = [
  { label: "library.quick.all", state: "" },
  { label: "library.quick.notSynced", state: "unchecked,plain,none,error,review,conflict" },
  { label: "library.quick.plain", state: "plain" },
  { label: "library.quick.none", state: "none" },
  { label: "library.quick.noneOrTranscribing", state: "none,processing" },
  { label: "library.quick.review", state: "review,conflict" },
  { label: "library.quick.error", state: "error" },
  { label: "library.quick.synced", state: "synced" },
  { label: "library.quick.skipped", state: "skipped" },
];
const LANGS = ["es", "en", "pt", "fr", "it", "de", "ca", "ja", "ko"];

const groupKey = (g: Group) => `${g.by}\u0000${g.artist}\u0000${g.album}`;
const groupLabel = (g: Group) => (g.by === "artist"
  ? t("library.groupArtist", { artist: g.artist || t("library.noArtist") })
  : t("library.groupAlbum", { album: g.album || t("library.noAlbum"), artist: g.artist || t("library.noArtist") }));

function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const trk = setTimeout(() => setV(value), ms);
    return () => clearTimeout(trk);
  }, [value, ms]);
  return v;
}

function SortTh({ label, col, sort, dir, onSort, className }: { label: string; col: string; sort: string; dir: string; onSort: (col: string) => void; className?: string }) {
  const active = sort === col;
  return (
    <th className={`sortable ${className ?? ""}`} aria-sort={active ? (dir === "desc" ? "descending" : "ascending") : "none"}>
      <button className="th-sort" onClick={() => onSort(col)} title={t("library.sort")}>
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
  const embedInfo = usePoll(() => api<{ enabled: boolean }>("/api/embedded-lyrics"), null);
  const actions = embedInfo.data?.enabled ? [...ACTIONS, "embed" as const] : ACTIONS;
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
    ? items.length > 0 && items.every((trk) => isSelected(trk.id))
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
      items.forEach((trk) => (pageSelected ? ex.add(trk.id) : ex.delete(trk.id)));
      setSelection({ mode: "filter", exclude: ex });
    } else {
      const ids = new Set(selection.mode === "ids" ? selection.ids : []);
      items.forEach((trk) => (pageSelected ? ids.delete(trk.id) : ids.add(trk.id)));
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
      toast(action === "cancel" ? t("library.toast.cancelled", { n: r.affected ?? 0 })
        : action === "skip" ? tn("library.toast.skipped", r.created ?? 0)
        : action === "unskip" ? tn("library.toast.unskipped", r.created ?? 0) + (r.skipped ? `; ${t("library.toast.notSkipped", { n: r.skipped })}` : "")
        : action === "lookup" ? t("library.toast.lookup", { created: r.created ?? 0, skipped: r.skipped ?? 0 }) + (r.replaced ? ` ${t("library.toast.replaced", { n: r.replaced })}` : "")
        : t("library.toast.created", { created: r.created ?? 0, skipped: r.skipped ?? 0 }));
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
      toast(lang ? t("library.langSet", { artist, lang }) : t("library.langAuto", { artist }));
      settings.reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  const stateOptions = useMemo(() => Object.entries(facets.data?.states ?? {}), [facets.data]);
  const scopeLabel = hasFilter ? t("library.scopeFiltered") : t("library.scopeLibrary");
  const quickActive = QUICK.find((x) => x.state === state);
  const countLabel = selectedCount === null ? t("library.allTracksScope", { scope: scopeLabel }) : tn("library.selectedTracks", selectedCount);

  return (
    <div className="page">
      <div className="page-header">
        <h1>{t("nav.library")}</h1>
        <div className="tabs view-tabs" role="tablist">
          {([["tracks", "library.viewTracks"], ["artist", "library.viewArtists"], ["album", "library.viewAlbums"]] as const).map(([k, label]) => (
            <button key={k} role="tab" aria-selected={view === k} className={`tab ${view === k ? "active" : ""}`} onClick={() => changeView(k)}>{t(label)}</button>
          ))}
        </div>
      </div>
      <div className="filters">
        <input className="search" type="search" placeholder={t("library.searchPlaceholder")} value={q} onChange={(e) => setQ(e.target.value)} aria-label={t("library.search")} />
        <select value={state} onChange={(e) => setState(e.target.value)} aria-label={t("history.status")}>
          <option value="">{t("library.allStates")}</option>
          <optgroup label={t("history.status")}>
            {stateOptions.map(([k, v]) => <option key={k} value={k}>{stateLabel(k)} ({v})</option>)}
          </optgroup>
          <optgroup label={t("library.grouped")}>
            {QUICK.filter((x) => x.state.includes(",") || x.state === "skipped").map((x) => <option key={x.state} value={x.state}>{t(x.label)}</option>)}
          </optgroup>
        </select>
        <select value={source} onChange={(e) => setSource(e.target.value)} aria-label={t("library.source")}>
          <option value="">{t("library.allSources")}</option>
          {Object.entries(facets.data?.sources ?? {}).map(([k, v]) => <option key={k} value={k}>{sourceLabel(k)} ({v})</option>)}
        </select>
        <select value={format} onChange={(e) => setFormat(e.target.value)} aria-label={t("library.format")}>
          <option value="">{t("library.allFormats")}</option>
          {Object.entries(facets.data?.formats ?? {}).map(([k, v]) => <option key={k} value={k}>{k.toUpperCase()} ({v})</option>)}
        </select>
        {view === "tracks" && (
          <select value={["path", "updated"].includes(sort) ? sort : ""} onChange={(e) => e.target.value && (setSort(e.target.value), setDir(e.target.value === "updated" ? "desc" : "asc"))} aria-label={t("library.otherSorts")}>
            <option value="">{t("library.moreSorts")}</option>
            <option value="path">{t("library.path")}</option>
            <option value="updated">{t("library.lastUpdate")}</option>
          </select>
        )}
        {view === "tracks" && <label className="check"><input type="checkbox" checked={missing} onChange={(e) => setMissing(e.target.checked)} /> {t("library.removed", { n: facets.data?.missing ?? 0 })}</label>}
        {!missing && (view !== "tracks" ? groupItems.length > 0 : total > 0) && selection.mode !== "filter" && (
          <button className="btn" onClick={selectAllMatching} title={t("library.selectAllTitle", { scope: scopeLabel })}>
            {hasFilter ? t("library.selectFiltered") : t("library.selectAll")}{view === "tracks" ? ` (${fmtNum(total)})` : ""}
          </button>
        )}
        {(hasFilter || colsActive) && <button className="btn btn-ghost" onClick={clearFilters}>{t("library.clearFilters")}</button>}
      </div>
      <div className="chips" role="group" aria-label={t("library.quickFilters")}>
        {QUICK.map((x) => (
          <button key={x.label} className={`chip ${state === x.state ? "active" : ""}`} aria-pressed={state === x.state} onClick={() => setState(x.state)}>{t(x.label)}</button>
        ))}
        {!quickActive && state && <span className="chip active">{stateLabel(state)}</span>}
        {view === "tracks" && groupFilter.map((g) => (
          <span key={groupKey(g)} className="chip chip-group">{groupLabel(g)} <button className="chip-x" aria-label={t("library.remove")} onClick={() => setGroupFilter(groupFilter.filter((x) => groupKey(x) !== groupKey(g)))}>✕</button></span>
        ))}
      </div>
      {hasSelection && !missing && (
        <div className="bulkbar">
          <span>
            <strong>{countLabel}</strong>
            {selection.mode === "filter" && selectedCount !== null && <span className="small"> · {t("library.allInScope", { scope: scopeLabel })}{selection.exclude.size ? ` ${t("library.except", { n: selection.exclude.size })}` : ""}</span>}
            {selection.mode === "groups" && <span className="small"> · {view === "artist" ? tn("library.artists", selection.groups.size) : tn("library.albums", selection.groups.size)}</span>}
          </span>
          {actions.map((a) => (
            <button key={a} className={`btn${a === "cancel" ? " btn-danger" : ""}`} disabled={busy} onClick={() => bulk(a)}>{actionLabel(a)}</button>
          ))}
          <button className="btn btn-ghost" onClick={clearSelection}>{t("library.clearSelection")}</button>
        </div>
      )}
      {view === "tracks" && selection.mode === "ids" && pageSelected && total > items.length && !missing && (
        <div className="select-hint">
          {t("library.pageSelected", { n: items.length })}{" "}
          <button className="btn-link" onClick={selectAllMatching}>{t("library.selectAllN", { n: fmtNum(total), scope: scopeLabel })}</button>
        </div>
      )}
      <ErrorBox error={view === "tracks" ? list.error : groups.error} />
      {view === "tracks" ? (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th className="col-check"><input type="checkbox" checked={pageSelected} onChange={togglePage} aria-label={t("library.selectPage")} /></th>
                <SortTh label={t("library.title")} col="title" sort={sort} dir={dir} onSort={onSort} />
                <SortTh label={t("library.artist")} col="artist" sort={sort} dir={dir} onSort={onSort} />
                <SortTh label={t("library.album")} col="album" sort={sort} dir={dir} onSort={onSort} className="hide-sm" />
                <SortTh label={t("history.duration")} col="duration" sort={sort} dir={dir} onSort={onSort} className="hide-sm" />
                <SortTh label={t("library.lyrics")} col="state" sort={sort} dir={dir} onSort={onSort} />
                <th className="hide-md">{t("library.source")}</th>
                <th className="hide-md">{t("library.job")}</th>
              </tr>
              <tr className="filter-row">
                <th className="col-check" />
                {(["title", "artist", "album"] as const).map((k) => {
                  const name = t(`library.${k}` as Key).toLocaleLowerCase();
                  return (
                    <th key={k} className={k === "album" ? "hide-sm" : undefined}>
                      <input type="search" className="col-filter" placeholder={t("library.filterCol", { name })} aria-label={t("library.filterBy", { name })}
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
              {items.map((trk) => (
                <tr key={trk.id} onClick={() => setDetailId(trk.id)} className={`clickable${isSelected(trk.id) ? " selected" : ""}`}>
                  <td className="col-check" onClick={(e) => e.stopPropagation()}>
                    <input type="checkbox" checked={isSelected(trk.id)} onChange={() => toggleOne(trk.id)} aria-label={t("library.selectItem", { name: trk.title ?? "" })} />
                  </td>
                  <td>
                    <div className="cell-title">{trk.title || "—"}</div>
                    <div className="cell-path" title={trk.path}>{trk.path}</div>
                  </td>
                  <td>{trk.artist || "—"}</td>
                  <td className="hide-sm">{trk.album || "—"}</td>
                  <td className="hide-sm mono">{fmtDuration(trk.duration)}</td>
                  <td><StateBadge state={trk.skipped ? "skipped" : trk.lyrics_state} /></td>
                  <td className="hide-md small">{trk.lyrics_source ? sourceLabel(trk.lyrics_source) : "—"}</td>
                  <td className="hide-md">{trk.job_status ? <span className="small">{jobTypeLabel(trk.job_type)} <JobBadge status={trk.job_status} /></span> : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!list.loading && items.length === 0 && <Empty>{hasFilter ? t("library.noMatch") : t("library.noTracks")}</Empty>}
        </div>
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th className="col-check"><input type="checkbox" checked={pageSelected} onChange={togglePage} aria-label={t("library.selectPage")} /></th>
                <SortTh label={view === "artist" ? t("library.artist") : t("library.album")} col="name" sort={gSort} dir={gDir} onSort={onGSort} />
                <SortTh label={t("library.viewTracks")} col="tracks" sort={gSort} dir={gDir} onSort={onGSort} />
                <th>{t("dashboard.withSynced")}</th>
                <SortTh label={t("dashboard.pending")} col="pending" sort={gSort} dir={gDir} onSort={onGSort} className="hide-sm" />
                <SortTh label={t("history.duration")} col="duration" sort={gSort} dir={gDir} onSort={onGSort} className="hide-sm" />
                {view === "artist" && <th className="hide-sm" title={t("library.aiLangTitle")}>{t("library.aiLang")}</th>}
              </tr>
            </thead>
            <tbody>
              {groupItems.map((g) => {
                const pct = g.tracks ? Math.round((g.done / g.tracks) * 100) : 0;
                return (
                  <tr key={groupKey(g)} className={`clickable${isGroupSelected(g) ? " selected" : ""}`} onClick={() => openGroup(g)} title={t("library.viewSongs")}>
                    <td className="col-check" onClick={(e) => e.stopPropagation()}>
                      <input type="checkbox" checked={isGroupSelected(g)} onChange={() => toggleGroup(g)} aria-label={t("library.selectItem", { name: g.album || g.artist })} />
                    </td>
                    <td>
                      <div className="cell-title">{(view === "artist" ? g.artist : g.album) || <span className="muted">{view === "artist" ? t("library.noArtist") : t("library.noAlbum")}</span>}</div>
                      {view === "album" && <div className="cell-path">{g.artist || t("library.noArtist")}</div>}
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
                          <select className="select-sm" value={ruleFor(g.artist)} onChange={(e) => setArtistLanguage(g.artist, e.target.value)} aria-label={t("library.langOf", { artist: g.artist })}>
                            <option value="">{t("common.auto")}</option>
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
          {!groups.loading && groupItems.length === 0 && <Empty>{view === "artist" ? t("library.noArtistsMatch") : t("library.noAlbumsMatch")}</Empty>}
        </div>
      )}
      {view === "tracks" && list.data && <Pagination page={page} size={50} total={list.data.total} onPage={setPage} />}
      {view !== "tracks" && groups.data && <Pagination page={page} size={50} total={groups.data.total} onPage={setPage} />}
      {detailId !== null && <TrackDrawer id={detailId} onClose={() => setDetailId(null)} onChanged={list.reload} />}
      <Modal
        open={pending !== null}
        title={pending ? t("library.confirmTitle", { action: actionLabel(pending.action) }) : ""}
        onClose={() => !busy && setPending(null)}
        footer={<>
          <button className="btn btn-ghost" disabled={busy} onClick={() => setPending(null)}>{t("common.back")}</button>
          <button className={`btn ${pending?.action === "cancel" ? "btn-danger" : "btn-primary"}`} disabled={busy || !pending?.preview || (pending.action === "cancel" ? pending.preview.active === 0
            : pending.action === "skip" ? pending.preview.count === 0
            : pending.action === "unskip" ? !pending.preview.omitted
            : pending.action === "embed" ? !pending.preview.eligible
            : pending.preview.count - pending.preview.active - (pending.preview.omitted ?? 0) <= 0)} onClick={() => pending && run(pending.action)}>
            {pending?.action === "cancel" ? actionLabel("cancel") : pending?.action === "skip" ? t("library.skip") : pending?.action === "unskip" ? actionLabel("unskip") : t("library.enqueue")}
          </button>
        </>}
      >
        {!pending?.preview ? <p className="muted">{t("library.calculating")}</p> : <BulkSummary action={pending.action} preview={pending.preview} />}
      </Modal>
    </div>
  );
}

const songs = (n: number) => tn("library.songs", n, { n: fmtNum(n) });

function BulkSummary({ action, preview }: { action: BulkActionName; preview: Preview }) {
  const { count, active, duration, estimate } = preview;
  if (count === 0) return <p>{t("library.bs.nothing")}</p>;
  if (action === "cancel") return <p>{tj("library.bs.cancel", { active: <strong>{active}</strong>, count })}</p>;
  const omitted = preview.omitted ?? 0;
  if (action === "skip") return (
    <>
      <p>{tj("library.bs.skip", { songs: <strong>{songs(count)}</strong> })}{omitted > 0 && <> {t("library.bs.alreadySkipped", { n: omitted })}</>}.</p>
      <p className="small muted">{t("library.bs.skipHelp")}</p>
    </>
  );
  if (action === "unskip") return (
    <p>{omitted > 0 ? tj("library.bs.unskip", { songs: <strong>{songs(omitted)}</strong> }) : t("library.bs.noneSkipped")}</p>
  );
  if (action === "embed") return (
    <>
      <p>{tj("library.bs.embed", { n: <strong>{fmtNum(preview.eligible ?? 0)}</strong>, count: fmtNum(count) })}</p>
      <p className="small muted">{t("library.bs.embedHelp")}</p>
    </>
  );
  const newOnes = count - active - omitted;
  return (
    <>
      <p>
        {tj("library.bs.enqueue", { n: <strong>{fmtNum(newOnes)}</strong>, count: fmtNum(count) })}
        {active > 0 && <> {t("library.bs.activeSkipped", { n: active })}</>}.
      </p>
      {omitted > 0 && <p className="small">{t("library.bs.omitted", { n: fmtNum(omitted) })}</p>}
      {action === "align" && <p className="small muted">{t("library.bs.alignHelp")}</p>}
      {action === "lookup" && (
        <>
          {!!preview.replaces && <p className="small">{tj("library.bs.replaces", { n: <strong>{fmtNum(preview.replaces)}</strong> })}</p>}
          <p className="small muted">{t("library.bs.lookupHelp")}</p>
        </>
      )}
      {(action === "transcribe" || action === "align") && (
        <p className="small">
          {t("library.bs.aiIntro", { audio: fmtWork(duration) })}
          {estimate && estimate.high > 0 && (estimate.measured
            ? <> {t("library.bs.estMeasured", { n: estimate.samples, low: fmtWork(estimate.low), high: fmtWork(estimate.high) })}{action === "align" ? ` ${t("library.bs.estAlignMax")}` : ""}.</>
            : <> {t("library.bs.estInitial", { low: fmtWork(estimate.low), high: fmtWork(estimate.high) })}</>)}
          {" "}{t("library.bs.aiOutro")}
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
      toast(t("library.jobQueued"));
      reload();
      onChanged();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
    setConfirm(null);
  };

  const toggleSkip = async (skip: boolean) => {
    if (skip && !window.confirm(t("library.skipConfirm"))) return;
    try {
      await api(`/api/tracks/${id}/${skip ? "skip" : "unskip"}`, { method: "POST" });
      toast(skip ? t("library.skippedOne") : t("library.unskippedOne"));
      reload();
      onChanged();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  const trk = data?.track;
  const current = data?.lyrics.find((l) => ["written", "found"].includes(l.status));
  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside className="drawer" onClick={(e) => e.stopPropagation()} aria-label={t("library.trackDetail")}>
        <button className="btn btn-ghost drawer-close" onClick={onClose} aria-label={t("common.close")}>✕</button>
        <ErrorBox error={error} />
        {trk && (
          <>
            <h2>{trk.title}</h2>
            <p className="muted">{trk.artist} · {trk.album}</p>
            <dl className="kv">
              <dt>{t("library.path")}</dt><dd className="mono small break">{trk.path}</dd>
              <dt>{t("history.duration")}</dt><dd>{fmtDuration(trk.duration)} · {trk.format.toUpperCase()}</dd>
              <dt>{t("history.status")}</dt><dd><StateBadge state={trk.skipped ? "skipped" : trk.lyrics_state} /> {trk.lyrics_source && <span className="small">({sourceLabel(trk.lyrics_source)})</span>}</dd>
              <dt>{t("library.localLyrics")}</dt><dd className="small">{[trk.has_external_lrc && t("source.external_lrc"), trk.has_embedded_synced && t("library.embeddedSynced"), trk.has_embedded_plain && t("library.embeddedPlain")].filter(Boolean).join(" · ") || t("library.none")}</dd>
              <dt>{t("dashboard.lastScan")}</dt><dd>{fmtDate(trk.last_scanned_at)}</dd>
            </dl>
            {!trk.missing && (
              <div className="actions wrap">
                <button className="btn" onClick={() => reprocess("lookup")}>{t("library.findLyrics")}</button>
                <button className="btn" onClick={() => reprocess("align")}>{t("library.syncText")}</button>
                <button className="btn" onClick={() => setConfirm("transcribe")}>{actionLabel("transcribe")}</button>
                {["review", "conflict"].includes(trk.lyrics_state) && <button className="btn btn-primary" onClick={() => navigate("review", { track: trk.id })}>{t("library.reviewIt")}</button>}
                {trk.skipped
                  ? <button className="btn" onClick={() => toggleSkip(false)}>{actionLabel("unskip")}</button>
                  : <button className="btn btn-ghost" onClick={() => toggleSkip(true)}>{actionLabel("skip")}</button>}
              </div>
            )}
            {current && (
              <Card title={t("library.currentLyrics", { source: sourceLabel(current.source) })}>
                <pre className="lyrics-pre">{current.content}</pre>
              </Card>
            )}
            {current && <LrclibPublishBox id={id} lyricsId={current.id} />}
            <EmbeddedBox id={id} lyricsId={current?.id ?? null} />
            <Card title={t("library.jobs")}>
              {data!.jobs.length === 0 ? <p className="muted">{t("library.noJobs")}</p> : (
                <ul className="list">
                  {data!.jobs.map((j) => (
                    <li key={j.id}>
                      <span>{jobTypeLabel(j.type)} #{j.id}</span> <JobBadge status={j.status} />
                      <span className="muted small"> {fmtDate(j.created_at)}</span>
                      {j.error && <div className="small text-bad">{j.error}</div>}
                    </li>
                  ))}
                </ul>
              )}
            </Card>
            <Card title={t("nav.history")}>
              <ul className="list small">
                {data!.history.map((h) => <li key={h.id}><span className="muted">{fmtDate(h.created_at)}</span> {h.message}{h.username ? ` (${h.username})` : ""}</li>)}
              </ul>
            </Card>
          </>
        )}
        <Modal open={confirm === "transcribe"} title={actionLabel("transcribe")} onClose={() => setConfirm(null)}
          footer={<><button className="btn btn-ghost" onClick={() => setConfirm(null)}>{t("common.cancel")}</button><button className="btn btn-primary" onClick={() => reprocess("transcribe")}>{t("library.enqueue")}</button></>}>
          <p>{t("library.transcribeHelp")}</p>
        </Modal>
      </aside>
    </div>
  );
}

interface EmbeddedRow { status: string; message: string | null; backup_file: string | null; updated_at: string; written_at: string | null }
interface TrackEmbedded { enabled: boolean; supported: boolean; tag: string | null; has_lrc: boolean; item: EmbeddedRow | null }

function EmbeddedBox({ id, lyricsId }: { id: number; lyricsId: number | null }) {
  const { data, reload } = usePoll(() => api<TrackEmbedded>(`/api/tracks/${id}/embedded-lyrics`), 5000, [id, lyricsId]);
  const [busy, setBusy] = useState(false);
  if (!data || (!data.enabled && !data.item)) return null;
  const item = data.item;
  const run = async (action: "write" | "replace" | "restore", question?: string) => {
    if (question && !confirm(question)) return;
    setBusy(true);
    try {
      await api(`/api/tracks/${id}/embedded-lyrics`, { method: "POST", body: { action } });
      toast(t("library.emb.queued"));
      reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    } finally {
      setBusy(false);
    }
  };
  const canWrite = data.enabled && data.supported && data.has_lrc && item?.status !== "pending";
  return (
    <Card title={t("library.emb.title")}>
      {item && (
        <p className="small">
          <span className={`badge badge-emb-${item.status}`}>{tDyn("embedStatus", item.status)}</span>{" "}
          {fmtDate(item.written_at && item.status === "written" ? item.written_at : item.updated_at)}
          {item.message && <span className="muted"> · {item.message}</span>}
        </p>
      )}
      {data.tag && <p className="small muted">{t("library.emb.tag", { tag: data.tag })}</p>}
      {!data.supported && <p className="small muted">{t("library.emb.unsupported")}</p>}
      {data.supported && !data.has_lrc && <p className="small muted">{t("library.emb.noLrc")}</p>}
      <div className="actions">
        {canWrite && item?.status === "needs_confirm" && (
          <button className="btn" disabled={busy} onClick={() => run("replace", t("library.emb.replaceConfirm"))}>{t("library.emb.replace")}</button>
        )}
        {canWrite && item?.status !== "needs_confirm" && item?.status !== "written" && (
          <button className="btn" disabled={busy} onClick={() => run("write")}>{item?.status === "error" ? t("processing.retry") : t("library.emb.write")}</button>
        )}
        {item?.status === "written" && (item.backup_file
          ? <button className="btn btn-ghost" disabled={busy} onClick={() => run("restore", t("library.emb.restoreConfirm"))}>{t("library.emb.restore")}</button>
          : <button className="btn btn-ghost" disabled={busy} onClick={() => run("restore", t("library.emb.removeConfirm"))}>{t("library.emb.remove")}</button>)}
      </div>
    </Card>
  );
}

interface Publication { id: number; status: string; message: string | null; trigger: string; updated_at: string; published_at: string | null }
interface TrackPublish { enabled: boolean; lyrics_id: number | null; eligible: boolean; reason: string | null; publication: Publication | null; last_published: Publication | null }


function LrclibPublishBox({ id, lyricsId }: { id: number; lyricsId: number }) {
  const { data, reload } = usePoll(() => api<TrackPublish>(`/api/tracks/${id}/lrclib-publish`), 5000, [id, lyricsId]);
  const [busy, setBusy] = useState(false);
  if (!data?.enabled) return null;
  const pub = data.publication;
  const publishNow = async () => {
    setBusy(true);
    try {
      await api(`/api/tracks/${id}/lrclib-publish`, { method: "POST" });
      toast(t("library.pub.queued"));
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
    <Card title={t("library.pub.title")}>
      {pub ? (
        <p className="small">
          <span className={`badge badge-pub-${pub.status}`}>{tDyn("pubStatus", pub.status)}</span>{" "}
          {pub.status === "published" ? fmtDate(pub.published_at) : fmtDate(pub.updated_at)}
          {pub.message && pub.status !== "published" && <span className="muted"> · {pub.message}</span>}
        </p>
      ) : data.last_published ? (
        <p className="small muted">{t("library.pub.previous", { date: fmtDate(data.last_published.published_at) })}</p>
      ) : null}
      {!data.eligible && <p className="small muted">{t("library.pub.notEligible", { reason: data.reason })}</p>}
      {data.eligible && !active && !done && (
        <div className="actions">
          <button className="btn" disabled={busy} onClick={publishNow}>{pub?.status === "skipped" ? t("library.pub.tryAgain") : pub?.status === "error" ? t("processing.retry") : t("library.pub.title")}</button>
        </div>
      )}
    </Card>
  );
}
