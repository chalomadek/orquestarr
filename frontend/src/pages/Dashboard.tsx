import { api, type WorkerStatus } from "../api";
import { Card, ErrorBox, Progress, Stat, toast, usePoll } from "../components/ui";
import { fmtBytes, fmtDate, fmtRelative, sourceLabel } from "../format";
import { fmtNum, t, tDyn } from "../i18n";
import { tj } from "../i18n/rich";

interface DashboardData {
  version: string;
  tracks_total: number;
  with_synced_lyrics: number;
  plain_only: number;
  without_lyrics: number;
  instrumental: number;
  review: number;
  conflicts: number;
  errors: number;
  unchecked: number;
  processing: number;
  pending_tracks: number;
  processed_by_orquestarr: number;
  missing: number;
  synced_by_source: Record<string, number>;
  queue: { paused: boolean; counts: Record<string, number> };
  last_scan: null | { status: string; started_at: string; finished_at: string | null; files_seen: number; new_count: number; modified_count: number; moved_count: number; missing_count: number; error: string | null };
  scan_running: boolean;
  scan_progress: { files_seen?: number };
  worker: WorkerStatus;
  resources: {
    host_memory_total?: number;
    host_memory_available?: number;
    container_memory?: { limit?: number; current?: number };
    cpu_limit?: number | null;
    cpu_count?: number;
    load_avg?: number[];
    disks?: Record<string, { total: number; used: number; free: number }>;
  };
}

export function WorkerPanel({ w }: { w: WorkerStatus }) {
  if (!w.seen) return <p className="muted">{tj("dashboard.workerNotSeen", { cmd: <code>docker compose logs orquestarr-worker</code> })}</p>;
  return (
    <dl className="kv">
      <dt>{t("dashboard.status")}</dt>
      <dd>
        <span className={`dot ${w.online ? "dot-ok" : "dot-bad"}`} /> {w.online ? tDyn("workerStatus", w.status) : t("dashboard.workerOffline", { seconds: Math.round(w.age_seconds ?? 0) })}
      </dd>
      {w.postponed_reason && (<><dt>{t("dashboard.reason")}</dt><dd>{w.postponed_reason}</dd></>)}
      <dt>{t("dashboard.memoryAvailable")}</dt>
      <dd>{fmtBytes(w.memory_available)}{w.memory_limit ? ` · ${t("dashboard.limit", { value: fmtBytes(w.memory_limit) })}` : ""}</dd>
      {w.memory_used ? (<><dt>{t("dashboard.containerUsage")}</dt><dd>{fmtBytes(w.memory_used)}</dd></>) : null}
      <dt>{t("dashboard.cpuAssigned")}</dt>
      <dd>{w.cpu_limit ? t("dashboard.cores", { n: w.cpu_limit }) : t("dashboard.noLimit")}</dd>
      <dt>{t("dashboard.versions")}</dt>
      <dd className="small">torch {w.torch ?? "?"} · faster-whisper {w.faster_whisper ?? "?"} · demucs {w.demucs ?? "?"} · whisperx {w.whisperx ?? "?"}</dd>
    </dl>
  );
}

export default function Dashboard() {
  const { data, error, reload } = usePoll(() => api<DashboardData>("/api/dashboard"), 5000);

  const scan = async () => {
    try {
      await api("/api/scans", { method: "POST" });
      toast(t("dashboard.scanStarted"));
      reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  if (!data) return <><h1>{t("nav.dashboard")}</h1><ErrorBox error={error} />{!error && <p className="muted">{t("common.loading")}</p>}</>;
  const pct = data.tracks_total ? data.with_synced_lyrics / data.tracks_total : 0;
  const r = data.resources;
  const qc = data.queue.counts;
  return (
    <div className="page">
      <div className="page-header">
        <h1>{t("nav.dashboard")}</h1>
        <div className="actions">
          <button className="btn" onClick={scan} disabled={data.scan_running}>
            {data.scan_running ? t("dashboard.scanning", { files: data.scan_progress.files_seen ?? 0 }) : t("dashboard.scanNow")}
          </button>
        </div>
      </div>
      <ErrorBox error={error} />
      <div className="stats-grid">
        <Stat label={t("dashboard.tracksIndexed")} value={fmtNum(data.tracks_total)} hint={data.missing ? t("dashboard.removedKept", { n: data.missing }) : undefined} />
        <Stat label={t("dashboard.withSynced")} value={fmtNum(data.with_synced_lyrics)} hint={t("dashboard.pctOfLibrary", { pct: Math.round(pct * 100) })} tone="ok" />
        <Stat label={t("dashboard.pending")} value={fmtNum(data.pending_tracks)} hint={t("dashboard.unchecked", { n: data.unchecked })} tone="info" />
        <Stat label={t("dashboard.processedByApp")} value={fmtNum(data.processed_by_orquestarr)} hint={t("dashboard.lrcWritten")} />
        <Stat label={t("dashboard.needReview")} value={data.review} hint={data.conflicts ? t("dashboard.conflicts", { n: data.conflicts }) : undefined} tone={data.review ? "warn" : undefined} />
        <Stat label={t("dashboard.errors")} value={data.errors} tone={data.errors ? "bad" : undefined} />
      </div>
      <div className="grid-2">
        <Card title={t("dashboard.coverage")}>
          <Progress value={pct} />
          <ul className="legend">
            <li><b>{data.with_synced_lyrics}</b> {t("dashboard.legendSynced")}</li>
            <li><b>{data.plain_only}</b> {t("dashboard.legendPlain")}</li>
            <li><b>{data.without_lyrics}</b> {t("dashboard.legendNone")}</li>
            <li><b>{data.instrumental}</b> {t("dashboard.legendInstrumental")}</li>
            <li><b>{data.processing}</b> {t("dashboard.legendProcessing")}</li>
          </ul>
          {Object.keys(data.synced_by_source).length > 0 && (
            <>
              <h3 className="h3">{t("dashboard.syncedBySource")}</h3>
              <ul className="legend">
                {Object.entries(data.synced_by_source).map(([k, v]) => <li key={k}><b>{v}</b> {sourceLabel(k)}</li>)}
              </ul>
            </>
          )}
        </Card>
        <Card title={t("dashboard.lastScan")}>
          {data.last_scan ? (
            <dl className="kv">
              <dt>{t("dashboard.started")}</dt><dd>{fmtDate(data.last_scan.started_at)} ({fmtRelative(data.last_scan.started_at)})</dd>
              <dt>{t("dashboard.status")}</dt><dd>{tDyn("scanStatus", data.last_scan.status)}{data.last_scan.error ? ` — ${data.last_scan.error}` : ""}</dd>
              <dt>{t("dashboard.files")}</dt><dd>{data.last_scan.files_seen}</dd>
              <dt>{t("dashboard.changes")}</dt><dd>{t("dashboard.changesValue", { new: data.last_scan.new_count, modified: data.last_scan.modified_count, moved: data.last_scan.moved_count, missing: data.last_scan.missing_count })}</dd>
            </dl>
          ) : <p className="muted">{t("dashboard.neverScanned")}</p>}
        </Card>
        <Card title={t("dashboard.worker")}>
          <WorkerPanel w={data.worker} />
          <p className="small muted">{t("dashboard.queueLine", { pending: qc.pending ?? 0, running: (qc.searching ?? 0) + (qc.separating ?? 0) + (qc.transcribing ?? 0) + (qc.aligning ?? 0) })}{data.queue.paused ? ` · ${t("dashboard.paused")}` : ""}</p>
        </Card>
        <Card title={t("dashboard.resources")}>
          <dl className="kv">
            <dt>{t("dashboard.hostMemory")}</dt>
            <dd>{t("dashboard.freeOf", { free: fmtBytes(r.host_memory_available), total: fmtBytes(r.host_memory_total) })}</dd>
            {r.container_memory?.limit ? (<><dt>Backend</dt><dd>{t("dashboard.usedOf", { used: fmtBytes(r.container_memory.current), total: fmtBytes(r.container_memory.limit) })}</dd></>) : null}
            <dt>{t("dashboard.load")}</dt><dd>{r.load_avg?.join(" / ")} · {r.cpu_count} CPU</dd>
            {Object.entries(r.disks ?? {}).map(([k, d]) => (
              <span key={k} style={{ display: "contents" }}>
                <dt>{k === "music" ? t("dashboard.diskLibrary") : t("dashboard.diskData")}</dt>
                <dd>{t("dashboard.freeOf", { free: fmtBytes(d.free), total: fmtBytes(d.total) })}</dd>
              </span>
            ))}
          </dl>
        </Card>
      </div>
      <p className="muted small">Orquestarr {data.version}</p>
    </div>
  );
}
