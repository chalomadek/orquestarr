import { useState } from "react";
import { api } from "../api";
import { Empty, ErrorBox, Pagination, usePoll } from "../components/ui";
import { elapsed, fmtDate } from "../format";
import { t, tDyn } from "../i18n";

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
  { key: "scans", label: "history.tabScans" },
  { key: "lookup,ai,write", label: "history.tabProcessing" },
  { key: "error,conflict", label: "history.tabErrors" },
  { key: "manual,auth", label: "history.tabManual" },
  { key: "", label: "history.tabAll" },
] as const;

export default function History() {
  const [tab, setTab] = useState("scans");
  const [page, setPage] = useState(1);
  const scans = usePoll(() => api<{ items: Scan[] }>("/api/scans"), tab === "scans" ? 10000 : null, [tab]);
  const hist = usePoll(() => (tab === "scans" ? Promise.resolve({ total: 0, items: [] as HistItem[] }) : api<{ total: number; items: HistItem[] }>("/api/history", { params: { category: tab, page, size: 100 } })), 15000, [tab, page]);

  return (
    <div className="page">
      <div className="page-header"><h1>{t("nav.history")}</h1></div>
      <div className="tabs">
        {TABS.map((tb) => <button key={tb.key} className={`tab ${tab === tb.key ? "active" : ""}`} onClick={() => { setTab(tb.key); setPage(1); }}>{t(tb.label)}</button>)}
      </div>
      {tab === "scans" ? (
        <>
          <ErrorBox error={scans.error} />
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>#</th><th>{t("history.started")}</th><th>{t("history.trigger")}</th><th>{t("history.status")}</th><th>{t("history.duration")}</th><th>{t("history.files")}</th><th>{t("history.new")}</th><th className="hide-sm">{t("history.modified")}</th><th className="hide-sm">{t("history.moved")}</th><th className="hide-sm">{t("history.removed")}</th></tr></thead>
              <tbody>
                {scans.data?.items.map((s) => (
                  <tr key={s.id}>
                    <td className="mono">{s.id}</td><td className="small">{fmtDate(s.started_at)}</td><td>{tDyn("scanTrigger", s.trigger)}</td>
                    <td>{tDyn("scanStatus", s.status)}{s.error && <div className="small text-bad">{s.error}</div>}</td>
                    <td className="mono small">{elapsed(s.started_at, s.finished_at ?? undefined)}</td>
                    <td>{s.files_seen}</td><td>{s.new_count}</td><td className="hide-sm">{s.modified_count}</td><td className="hide-sm">{s.moved_count}</td><td className="hide-sm">{s.missing_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {scans.data?.items.length === 0 && <Empty>{t("history.noScans")}</Empty>}
          </div>
        </>
      ) : (
        <>
          <ErrorBox error={hist.error} />
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>{t("history.date")}</th><th>{t("history.type")}</th><th>{t("history.track")}</th><th>{t("history.event")}</th><th className="hide-sm">{t("history.user")}</th></tr></thead>
              <tbody>
                {hist.data?.items.map((h) => (
                  <tr key={h.id}>
                    <td className="small nowrap">{fmtDate(h.created_at)}</td>
                    <td><span className={`badge badge-cat-${h.category}`}>{tDyn("historyCategory", h.category)}</span></td>
                    <td className="small">{h.title ? <><b>{h.title}</b> <span className="muted">{h.artist}</span></> : "—"}</td>
                    <td className="small">{h.message}</td>
                    <td className="hide-sm small">{h.username ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {hist.data?.items.length === 0 && <Empty>{t("history.noEvents")}</Empty>}
          </div>
          {hist.data && <Pagination page={page} size={100} total={hist.data.total} onPage={setPage} />}
        </>
      )}
    </div>
  );
}
