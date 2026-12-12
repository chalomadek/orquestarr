import { useState } from "react";
import { api } from "../api";
import { Empty, ErrorBox, Pagination, usePoll } from "../components/ui";
import { elapsed, fmtDate } from "../format";

interface HistItem {
  id: number;
  category: string;
  event: string;
  message: string;
  created_at: string;
  username: string | null;
  artist: string | null;
  title: string | null;
  path: string | null;
}

interface Scan {
  id: number;
  trigger: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  files_seen: number;
  new_count: number;
  modified_count: number;
  moved_count: number;
  missing_count: number;
  error_count: number;
  error: string | null;
}

const TABS = [
  { key: "scans", label: "Escaneos" },
  { key: "lookup,ai,write", label: "Procesamientos" },
  { key: "error,conflict", label: "Errores y conflictos" },
  { key: "manual,auth", label: "Cambios manuales" },
  { key: "", label: "Todo" },
];

const CAT_LABELS: Record<string, string> = { scan: "Escaneo", lookup: "Búsqueda", ai: "IA", write: "Escritura", conflict: "Conflicto", error: "Error", manual: "Manual", auth: "Acceso", system: "Sistema" };

export default function History() {
  const [tab, setTab] = useState("scans");
  const [page, setPage] = useState(1);
  const scans = usePoll(() => api<{ items: Scan[] }>("/api/scans"), tab === "scans" ? 10000 : null, [tab]);
  const hist = usePoll(() => (tab === "scans" ? Promise.resolve({ total: 0, items: [] as HistItem[] }) : api<{ total: number; items: HistItem[] }>("/api/history", { params: { category: tab, page, size: 100 } })), 15000, [tab, page]);

  return (
    <div className="page">
      <div className="page-header"><h1>Historial</h1></div>
      <div className="tabs">
        {TABS.map((t) => <button key={t.key} className={`tab ${tab === t.key ? "active" : ""}`} onClick={() => { setTab(t.key); setPage(1); }}>{t.label}</button>)}
      </div>
      {tab === "scans" ? (
        <>
          <ErrorBox error={scans.error} />
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>#</th><th>Inicio</th><th>Origen</th><th>Estado</th><th>Duración</th><th>Archivos</th><th>Nuevos</th><th className="hide-sm">Modif.</th><th className="hide-sm">Movidos</th><th className="hide-sm">Eliminados</th></tr></thead>
              <tbody>
                {scans.data?.items.map((s) => (
                  <tr key={s.id}>
                    <td className="mono">{s.id}</td><td className="small">{fmtDate(s.started_at)}</td><td>{s.trigger}</td>
                    <td>{s.status}{s.error && <div className="small text-bad">{s.error}</div>}</td>
                    <td className="mono small">{elapsed(s.started_at, s.finished_at ?? undefined)}</td>
                    <td>{s.files_seen}</td><td>{s.new_count}</td><td className="hide-sm">{s.modified_count}</td><td className="hide-sm">{s.moved_count}</td><td className="hide-sm">{s.missing_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {scans.data?.items.length === 0 && <Empty>Sin escaneos.</Empty>}
          </div>
        </>
      ) : (
        <>
          <ErrorBox error={hist.error} />
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Fecha</th><th>Tipo</th><th>Canción</th><th>Evento</th><th className="hide-sm">Usuario</th></tr></thead>
              <tbody>
                {hist.data?.items.map((h) => (
                  <tr key={h.id}>
                    <td className="small nowrap">{fmtDate(h.created_at)}</td>
                    <td><span className={`badge badge-cat-${h.category}`}>{CAT_LABELS[h.category] ?? h.category}</span></td>
                    <td className="small">{h.title ? <><b>{h.title}</b> <span className="muted">{h.artist}</span></> : "—"}</td>
                    <td className="small">{h.message}</td>
                    <td className="hide-sm small">{h.username ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {hist.data?.items.length === 0 && <Empty>Sin eventos.</Empty>}
          </div>
          {hist.data && <Pagination page={page} size={100} total={hist.data.total} onPage={setPage} />}
        </>
      )}
    </div>
  );
}
