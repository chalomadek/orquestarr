import { useState } from "react";
import { api, type Job, type WorkerStatus } from "../api";
import { Card, Empty, ErrorBox, JobBadge, Pagination, Progress, toast, usePoll } from "../components/ui";
import { elapsed, fmtDate, fmtRelative, fmtWhen, fmtWork, JOB_TYPE_LABELS, SOURCE_LABELS } from "../format";
import { WorkerPanel } from "./Dashboard";

interface QueueData {
  paused: boolean;
  counts: Record<string, number>;
  running: Job[];
  worker: WorkerStatus;
  schedule: { enabled: boolean; open: boolean; next_change: string | null };
  manual_bypass: boolean;
  estimate: {
    jobs: number;
    low: number;
    high: number;
    finish_low: string | null;
    finish_high: string | null;
    measured: boolean;
    ratios: Record<string, { measured: boolean; samples: number; median: number }>;
  };
}

interface LookupBatch {
  batch: { id: number; started_at: string; count: number; username: string } | null;
  total?: number;
  in_progress?: number;
  synced?: Record<string, number>;
  plain?: Record<string, number>;
  not_found?: number;
  review?: number;
  instrumental?: number;
  error?: number;
  cancelled?: number;
}

const FILTERS: { key: string; label: string; status: string }[] = [
  { key: "active", label: "Activos", status: "pending,searching,separating,transcribing,aligning" },
  { key: "review", label: "Revisión", status: "review" },
  { key: "error", label: "Errores", status: "error" },
  { key: "done", label: "Completados", status: "completed" },
  { key: "cancelled", label: "Cancelados", status: "cancelled" },
  { key: "all", label: "Todos", status: "" },
];

export default function Processing() {
  const [filter, setFilter] = useState("active");
  const [type, setType] = useState("");
  const [page, setPage] = useState(1);
  const queue = usePoll(() => api<QueueData>("/api/queue"), 2500);
  const status = FILTERS.find((f) => f.key === filter)!.status;
  const jobs = usePoll(() => api<{ total: number; items: Job[] }>("/api/jobs", { params: { status, type, page, size: 50 } }), 4000, [status, type, page]);

  const act = async (path: string, msg: string) => {
    try {
      await api(path, { method: "POST" });
      toast(msg);
      queue.reload();
      jobs.reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  const q = queue.data;
  return (
    <div className="page">
      <div className="page-header">
        <h1>Procesamiento</h1>
        <div className="actions wrap">
          {q && (q.paused
            ? <button className="btn btn-primary" onClick={() => act("/api/queue/resume", "Cola reanudada")}>▶ Reanudar cola</button>
            : <button className="btn" onClick={() => act("/api/queue/pause", "Cola en pausa: el trabajo en curso terminará")}>⏸ Pausar cola</button>)}
          <button className="btn" onClick={() => act("/api/jobs/retry-failed", "Reintentos encolados")}>Reintentar fallidos</button>
          <button className="btn btn-danger" onClick={() => confirm("¿Cancelar todos los trabajos pendientes?") && act("/api/jobs/cancel-pending", "Pendientes cancelados")}>Cancelar pendientes</button>
        </div>
      </div>
      <ErrorBox error={queue.error} />
      {q?.paused && <div className="alert alert-warn">La cola de IA está en pausa. Las búsquedas en LRCLIB siguen funcionando.</div>}
      {q && !q.paused && q.schedule.enabled && !q.schedule.open && (
        <div className="alert alert-info">
          Fuera del horario de IA: los trabajos de IA esperarán hasta {fmtWhen(q.schedule.next_change)}.
          {q.manual_bypass ? " Los reprocesos manuales de una canción sí se ejecutan." : ""} Las búsquedas en LRCLIB siguen funcionando.
        </div>
      )}
      <div className="grid-2">
        <Card title="En curso">
          {q && q.running.length === 0 && <Empty>No hay trabajos en ejecución.</Empty>}
          {q?.running.map((j) => (
            <div key={j.id} className="running-job">
              <div className="running-head">
                <strong>{j.title || j.path}</strong> <span className="muted">{j.artist}</span>
              </div>
              <div className="small">{JOB_TYPE_LABELS[j.type]} · <JobBadge status={j.status} /> · intento {j.attempts}/{j.max_attempts} · {elapsed(j.started_at)} transcurrido</div>
              <Progress value={j.progress} />
              <div className="small muted">{j.progress !== null ? `${Math.round(j.progress * 100)}% · ` : ""}{j.progress_detail ?? ""}{j.cancel_requested ? " · cancelando…" : ""}</div>
              <button className="btn btn-ghost btn-sm" disabled={!!j.cancel_requested} onClick={() => act(`/api/jobs/${j.id}/cancel`, "Cancelación solicitada")}>Detener</button>
            </div>
          ))}
        </Card>
        <LookupBatchCard />
        <Card title="Tiempo restante de la cola de IA">
          {q && <QueueEstimate q={q} />}
        </Card>
        <Card title="Worker">
          {q && <WorkerPanel w={q.worker} />}
          {q && (
            <p className="small muted">
              {q.counts.pending ?? 0} pendientes · {q.counts.completed ?? 0} completados · {q.counts.review ?? 0} en revisión · {q.counts.error ?? 0} con error
            </p>
          )}
        </Card>
      </div>
      <div className="tabs">
        {FILTERS.map((f) => (
          <button key={f.key} className={`tab ${filter === f.key ? "active" : ""}`} onClick={() => { setFilter(f.key); setPage(1); }}>{f.label}</button>
        ))}
        <select value={type} onChange={(e) => { setType(e.target.value); setPage(1); }} aria-label="Tipo">
          <option value="">Todos los tipos</option>
          <option value="lookup">Búsqueda</option>
          <option value="align">Sincronización</option>
          <option value="transcribe">Transcripción</option>
        </select>
      </div>
      <ErrorBox error={jobs.error} />
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr><th>#</th><th>Canción</th><th>Tipo</th><th>Estado</th><th className="hide-sm">Creado</th><th className="hide-sm">Duración</th><th>Detalle</th><th /></tr>
          </thead>
          <tbody>
            {jobs.data?.items.map((j) => (
              <tr key={j.id}>
                <td className="mono">{j.id}</td>
                <td><div className="cell-title">{j.title || "—"}</div><div className="cell-path">{j.artist}</div></td>
                <td>{JOB_TYPE_LABELS[j.type]}</td>
                <td><JobBadge status={j.status} /></td>
                <td className="hide-sm small">{fmtDate(j.created_at)}</td>
                <td className="hide-sm small mono">{j.started_at ? elapsed(j.started_at, j.finished_at) : "—"}</td>
                <td className="small">
                  {j.error && <span className="text-bad">{j.error}</span>}
                  {!j.error && j.status === "pending" && j.not_before && new Date(j.not_before) > new Date() && <span className="muted">programado {fmtRelative(j.not_before)}</span>}
                  {!j.error && j.progress_detail && j.status !== "completed" && <span className="muted"> {j.progress_detail}</span>}
                  {j.metrics && typeof j.metrics.peak_rss_mb === "number" && <span className="muted"> · pico {String(j.metrics.peak_rss_mb)} MB</span>}
                </td>
                <td className="nowrap">
                  {["pending", "searching", "separating", "transcribing", "aligning"].includes(j.status) && (
                    <button className="btn btn-ghost btn-sm" onClick={() => act(`/api/jobs/${j.id}/cancel`, "Cancelación solicitada")}>Cancelar</button>
                  )}
                  {["error", "cancelled", "review"].includes(j.status) && (
                    <button className="btn btn-ghost btn-sm" onClick={() => act(`/api/jobs/${j.id}/retry`, "Reintento encolado")}>Reintentar</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {jobs.data && jobs.data.items.length === 0 && <Empty>No hay trabajos en esta vista.</Empty>}
      </div>
      {jobs.data && <Pagination page={page} size={50} total={jobs.data.total} onPage={setPage} />}
    </div>
  );
}

function QueueEstimate({ q }: { q: QueueData }) {
  const e = q.estimate;
  if (!e.jobs) return <Empty>No hay trabajos de IA pendientes.</Empty>;
  const r = e.ratios;
  return (
    <>
      <p>
        <strong>{e.jobs}</strong> trabajo(s) de IA · entre <strong>{fmtWork(e.low)}</strong> y <strong>{fmtWork(e.high)}</strong> de procesamiento.
      </p>
      <p className="small">
        Fin estimado: {e.finish_low === e.finish_high ? fmtWhen(e.finish_high) : <>entre {fmtWhen(e.finish_low)} y {fmtWhen(e.finish_high)}</>}
        {q.schedule.enabled && " (respetando el horario de IA)"}{q.paused && " · la cola está en pausa"}.
      </p>
      <p className="small muted">
        {Object.entries(r).map(([t, v]) => (
          <span key={t}>{JOB_TYPE_LABELS[t]}: {v.measured ? `≈${v.median.toFixed(1).replace(".", ",")}× la duración del audio (${v.samples} medidos en este NAS)` : "estimación inicial, sin mediciones suficientes"}. </span>
        ))}
      </p>
    </>
  );
}

function LookupBatchCard() {
  const { data } = usePoll(() => api<LookupBatch>("/api/lookup-batch"), 5000);
  if (!data?.batch) return null;
  const sum = (o?: Record<string, number>) => Object.values(o ?? {}).reduce((a, b) => a + b, 0);
  const list = (o?: Record<string, number>) => Object.entries(o ?? {}).sort((a, b) => b[1] - a[1])
    .map(([k, v]) => `${SOURCE_LABELS[k] ?? k} ${v.toLocaleString("es-CL")}`).join(" · ");
  const n = (v?: number) => (v ?? 0).toLocaleString("es-CL");
  const synced = sum(data.synced);
  const plain = sum(data.plain);
  return (
    <Card title="Última búsqueda masiva de letras">
      <p className="small muted">{fmtDate(data.batch.started_at)} · {n(data.total)} canciones{data.in_progress ? ` · ${n(data.in_progress)} en curso` : " · terminada"}</p>
      <dl className="kv">
        <dt>Sincronizada encontrada</dt><dd><strong>{n(synced)}</strong>{synced > 0 && <span className="small muted"> ({list(data.synced)})</span>}</dd>
        <dt>Solo texto → sincronizar con IA</dt><dd>{n(plain)}{plain > 0 && <span className="small muted"> ({list(data.plain)})</span>}</dd>
        <dt>Sin letra → transcribir</dt><dd>{n(data.not_found)}</dd>
        {!!data.review && <><dt>A revisión (coincidencia dudosa)</dt><dd>{n(data.review)}</dd></>}
        {!!data.instrumental && <><dt>Instrumentales</dt><dd>{n(data.instrumental)}</dd></>}
        {!!(data.error || data.cancelled) && <><dt>Errores / cancelados</dt><dd>{n(data.error)} / {n(data.cancelled)}</dd></>}
      </dl>
    </Card>
  );
}
