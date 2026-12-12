import { api, type WorkerStatus } from "../api";
import { Card, ErrorBox, Progress, Stat, toast, usePoll } from "../components/ui";
import { fmtBytes, fmtDate, fmtRelative, SOURCE_LABELS } from "../format";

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
  if (!w.seen) return <p className="muted">El worker aún no se ha conectado. Revise <code>docker compose logs orquestarr-worker</code>.</p>;
  const statusText: Record<string, string> = { idle: "En espera", busy: "Procesando", paused: "Cola en pausa", waiting_memory: "Esperando memoria", starting: "Iniciando" };
  return (
    <dl className="kv">
      <dt>Estado</dt>
      <dd>
        <span className={`dot ${w.online ? "dot-ok" : "dot-bad"}`} /> {w.online ? statusText[w.status ?? ""] ?? w.status : `Desconectado (último latido hace ${Math.round(w.age_seconds ?? 0)} s)`}
      </dd>
      {w.postponed_reason && (<><dt>Motivo</dt><dd>{w.postponed_reason}</dd></>)}
      <dt>Memoria disponible</dt>
      <dd>{fmtBytes(w.memory_available)}{w.memory_limit ? ` · límite ${fmtBytes(w.memory_limit)}` : ""}</dd>
      {w.memory_used ? (<><dt>Uso del contenedor</dt><dd>{fmtBytes(w.memory_used)}</dd></>) : null}
      <dt>CPU asignada</dt>
      <dd>{w.cpu_limit ? `${w.cpu_limit} núcleos` : "sin límite"}</dd>
      <dt>Versiones</dt>
      <dd className="small">torch {w.torch ?? "?"} · faster-whisper {w.faster_whisper ?? "?"} · demucs {w.demucs ?? "?"} · whisperx {w.whisperx ?? "?"}</dd>
    </dl>
  );
}

export default function Dashboard() {
  const { data, error, reload } = usePoll(() => api<DashboardData>("/api/dashboard"), 5000);

  const scan = async () => {
    try {
      await api("/api/scans", { method: "POST" });
      toast("Escaneo iniciado");
      reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  if (!data) return <><h1>Panel</h1><ErrorBox error={error} />{!error && <p className="muted">Cargando…</p>}</>;
  const pct = data.tracks_total ? data.with_synced_lyrics / data.tracks_total : 0;
  const r = data.resources;
  const qc = data.queue.counts;
  return (
    <div className="page">
      <div className="page-header">
        <h1>Panel</h1>
        <div className="actions">
          <button className="btn" onClick={scan} disabled={data.scan_running}>
            {data.scan_running ? `Escaneando… (${data.scan_progress.files_seen ?? 0} archivos)` : "Escanear ahora"}
          </button>
        </div>
      </div>
      <ErrorBox error={error} />
      <div className="stats-grid">
        <Stat label="Canciones indexadas" value={data.tracks_total.toLocaleString("es-CL")} hint={data.missing ? `${data.missing} eliminadas (retenidas)` : undefined} />
        <Stat label="Con letra sincronizada" value={data.with_synced_lyrics.toLocaleString("es-CL")} hint={`${Math.round(pct * 100)}% de la biblioteca`} tone="ok" />
        <Stat label="Pendientes" value={data.pending_tracks.toLocaleString("es-CL")} hint={`${data.unchecked} sin revisar`} tone="info" />
        <Stat label="Procesadas por Orquestarr" value={data.processed_by_orquestarr.toLocaleString("es-CL")} hint="LRC escritos" />
        <Stat label="Requieren revisión" value={data.review} hint={data.conflicts ? `${data.conflicts} conflictos` : undefined} tone={data.review ? "warn" : undefined} />
        <Stat label="Errores" value={data.errors} tone={data.errors ? "bad" : undefined} />
      </div>
      <div className="grid-2">
        <Card title="Cobertura de letras">
          <Progress value={pct} />
          <ul className="legend">
            <li><b>{data.with_synced_lyrics}</b> sincronizadas</li>
            <li><b>{data.plain_only}</b> solo texto</li>
            <li><b>{data.without_lyrics}</b> sin letra</li>
            <li><b>{data.instrumental}</b> instrumentales</li>
            <li><b>{data.processing}</b> en proceso</li>
          </ul>
          {Object.keys(data.synced_by_source).length > 0 && (
            <>
              <h3 className="h3">Origen de las letras sincronizadas</h3>
              <ul className="legend">
                {Object.entries(data.synced_by_source).map(([k, v]) => <li key={k}><b>{v}</b> {SOURCE_LABELS[k] ?? k}</li>)}
              </ul>
            </>
          )}
        </Card>
        <Card title="Último escaneo">
          {data.last_scan ? (
            <dl className="kv">
              <dt>Inicio</dt><dd>{fmtDate(data.last_scan.started_at)} ({fmtRelative(data.last_scan.started_at)})</dd>
              <dt>Estado</dt><dd>{data.last_scan.status}{data.last_scan.error ? ` — ${data.last_scan.error}` : ""}</dd>
              <dt>Archivos</dt><dd>{data.last_scan.files_seen}</dd>
              <dt>Cambios</dt><dd>{data.last_scan.new_count} nuevos · {data.last_scan.modified_count} modificados · {data.last_scan.moved_count} movidos · {data.last_scan.missing_count} eliminados</dd>
            </dl>
          ) : <p className="muted">Todavía no se ha escaneado la biblioteca.</p>}
        </Card>
        <Card title="Worker de IA">
          <WorkerPanel w={data.worker} />
          <p className="small muted">Cola: {qc.pending ?? 0} pendientes · {(qc.searching ?? 0) + (qc.separating ?? 0) + (qc.transcribing ?? 0) + (qc.aligning ?? 0)} en curso{data.queue.paused ? " · EN PAUSA" : ""}</p>
        </Card>
        <Card title="Recursos del sistema">
          <dl className="kv">
            <dt>Memoria del host</dt>
            <dd>{fmtBytes(r.host_memory_available)} libres de {fmtBytes(r.host_memory_total)}</dd>
            {r.container_memory?.limit ? (<><dt>Backend</dt><dd>{fmtBytes(r.container_memory.current)} de {fmtBytes(r.container_memory.limit)}</dd></>) : null}
            <dt>Carga (1/5/15 min)</dt><dd>{r.load_avg?.join(" / ")} · {r.cpu_count} CPU</dd>
            {Object.entries(r.disks ?? {}).map(([k, d]) => (
              <span key={k} style={{ display: "contents" }}>
                <dt>Disco {k === "music" ? "biblioteca" : "datos"}</dt>
                <dd>{fmtBytes(d.free)} libres de {fmtBytes(d.total)}</dd>
              </span>
            ))}
          </dl>
        </Card>
      </div>
      <p className="muted small">Orquestarr {data.version}</p>
    </div>
  );
}
