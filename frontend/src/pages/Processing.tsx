import { useState } from "react";
import { api, type Job, type WorkerStatus } from "../api";
import { Card, Empty, ErrorBox, JobBadge, Pagination, Progress, toast, usePoll } from "../components/ui";
import { elapsed, fmtDate, fmtRelative, fmtWhen, fmtWork, jobTypeLabel, sourceLabel } from "../format";
import { fmtNum, t, tn } from "../i18n";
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

const FILTERS = [
  { key: "active", label: "processing.fActive", status: "pending,searching,separating,transcribing,aligning" },
  { key: "review", label: "processing.fReview", status: "review" },
  { key: "error", label: "processing.fError", status: "error" },
  { key: "done", label: "processing.fDone", status: "completed" },
  { key: "cancelled", label: "processing.fCancelled", status: "cancelled" },
  { key: "all", label: "processing.fAll", status: "" },
] as const;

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
        <h1>{t("nav.processing")}</h1>
        <div className="actions wrap">
          {q && (q.paused
            ? <button className="btn btn-primary" onClick={() => act("/api/queue/resume", t("processing.resumed"))}>▶ {t("processing.resume")}</button>
            : <button className="btn" onClick={() => act("/api/queue/pause", t("processing.pausedToast"))}>⏸ {t("processing.pause")}</button>)}
          <button className="btn" onClick={() => act("/api/jobs/retry-failed", t("processing.retriesQueued"))}>{t("processing.retryFailed")}</button>
          <button className="btn btn-danger" onClick={() => confirm(t("processing.cancelPendingConfirm")) && act("/api/jobs/cancel-pending", t("processing.pendingCancelled"))}>{t("processing.cancelPending")}</button>
        </div>
      </div>
      <ErrorBox error={queue.error} />
      {q?.paused && <div className="alert alert-warn">{t("processing.pausedAlert")}</div>}
      {q && !q.paused && q.schedule.enabled && !q.schedule.open && (
        <div className="alert alert-info">
          {t("processing.outsideSchedule", { when: fmtWhen(q.schedule.next_change) })}
          {q.manual_bypass ? ` ${t("processing.manualBypass")}` : ""} {t("processing.lookupsStillRun")}
        </div>
      )}
      <div className="grid-2">
        <Card title={t("processing.running")}>
          {q && q.running.length === 0 && <Empty>{t("processing.noneRunning")}</Empty>}
          {q?.running.map((j) => (
            <div key={j.id} className="running-job">
              <div className="running-head">
                <strong>{j.title || j.path}</strong> <span className="muted">{j.artist}</span>
              </div>
              <div className="small">{jobTypeLabel(j.type)} · <JobBadge status={j.status} /> · {t("processing.attempt", { a: j.attempts, max: j.max_attempts })} · {t("processing.elapsed", { time: elapsed(j.started_at) })}</div>
              <Progress value={j.progress} />
              <div className="small muted">{j.progress !== null ? `${Math.round(j.progress * 100)}% · ` : ""}{j.progress_detail ?? ""}{j.cancel_requested ? ` · ${t("processing.cancelling")}` : ""}</div>
              <button className="btn btn-ghost btn-sm" disabled={!!j.cancel_requested} onClick={() => act(`/api/jobs/${j.id}/cancel`, t("processing.cancelRequested"))}>{t("processing.stop")}</button>
            </div>
          ))}
        </Card>
        <LookupBatchCard />
        <Card title={t("processing.remaining")}>
          {q && <QueueEstimate q={q} />}
        </Card>
        <Card title={t("processing.worker")}>
          {q && <WorkerPanel w={q.worker} />}
          {q && (
            <p className="small muted">
              {t("processing.countsLine", { pending: q.counts.pending ?? 0, completed: q.counts.completed ?? 0, review: q.counts.review ?? 0, error: q.counts.error ?? 0 })}
            </p>
          )}
        </Card>
      </div>
      <div className="tabs">
        {FILTERS.map((f) => (
          <button key={f.key} className={`tab ${filter === f.key ? "active" : ""}`} onClick={() => { setFilter(f.key); setPage(1); }}>{t(f.label)}</button>
        ))}
        <select value={type} onChange={(e) => { setType(e.target.value); setPage(1); }} aria-label={t("processing.type")}>
          <option value="">{t("processing.allTypes")}</option>
          <option value="lookup">{t("jobType.lookup")}</option>
          <option value="align">{t("jobType.align")}</option>
          <option value="transcribe">{t("jobType.transcribe")}</option>
        </select>
      </div>
      <ErrorBox error={jobs.error} />
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr><th>#</th><th>{t("history.track")}</th><th>{t("processing.type")}</th><th>{t("history.status")}</th><th className="hide-sm">{t("processing.created")}</th><th className="hide-sm">{t("history.duration")}</th><th>{t("processing.detail")}</th><th /></tr>
          </thead>
          <tbody>
            {jobs.data?.items.map((j) => (
              <tr key={j.id}>
                <td className="mono">{j.id}</td>
                <td><div className="cell-title">{j.title || "—"}</div><div className="cell-path">{j.artist}</div></td>
                <td>{jobTypeLabel(j.type)}</td>
                <td><JobBadge status={j.status} /></td>
                <td className="hide-sm small">{fmtDate(j.created_at)}</td>
                <td className="hide-sm small mono">{j.started_at ? elapsed(j.started_at, j.finished_at) : "—"}</td>
                <td className="small">
                  {j.error && <span className="text-bad">{j.error}</span>}
                  {!j.error && j.status === "pending" && j.not_before && new Date(j.not_before) > new Date() && <span className="muted">{t("processing.scheduled", { when: fmtRelative(j.not_before) })}</span>}
                  {!j.error && j.progress_detail && j.status !== "completed" && <span className="muted"> {j.progress_detail}</span>}
                  {j.metrics && typeof j.metrics.peak_rss_mb === "number" && <span className="muted"> · {t("processing.peak", { mb: j.metrics.peak_rss_mb })}</span>}
                </td>
                <td className="nowrap">
                  {["pending", "searching", "separating", "transcribing", "aligning"].includes(j.status) && (
                    <button className="btn btn-ghost btn-sm" onClick={() => act(`/api/jobs/${j.id}/cancel`, t("processing.cancelRequested"))}>{t("common.cancel")}</button>
                  )}
                  {["error", "cancelled", "review"].includes(j.status) && (
                    <button className="btn btn-ghost btn-sm" onClick={() => act(`/api/jobs/${j.id}/retry`, t("processing.retryQueued"))}>{t("processing.retry")}</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {jobs.data && jobs.data.items.length === 0 && <Empty>{t("processing.noneInView")}</Empty>}
      </div>
      {jobs.data && <Pagination page={page} size={50} total={jobs.data.total} onPage={setPage} />}
    </div>
  );
}

function QueueEstimate({ q }: { q: QueueData }) {
  const e = q.estimate;
  if (!e.jobs) return <Empty>{t("processing.noAiPending")}</Empty>;
  const r = e.ratios;
  return (
    <>
      <p>
        <strong>{e.jobs}</strong> {tn("processing.aiJobs", e.jobs)} · {t("processing.between", { low: fmtWork(e.low), high: fmtWork(e.high) })}
      </p>
      <p className="small">
        {t("processing.eta")} {e.finish_low === e.finish_high ? fmtWhen(e.finish_high) : t("processing.etaRange", { a: fmtWhen(e.finish_low), b: fmtWhen(e.finish_high) })}
        {q.schedule.enabled && ` ${t("processing.respectingSchedule")}`}{q.paused && ` · ${t("processing.queuePaused")}`}.
      </p>
      <p className="small muted">
        {Object.entries(r).map(([k, v]) => (
          <span key={k}>{jobTypeLabel(k)}: {v.measured ? t("processing.ratioMeasured", { ratio: fmtNum(v.median, { minimumFractionDigits: 1, maximumFractionDigits: 1 }), n: v.samples }) : t("processing.ratioInitial")}. </span>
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
    .map(([k, v]) => `${sourceLabel(k)} ${fmtNum(v)}`).join(" · ");
  const n = (v?: number) => fmtNum(v ?? 0);
  const synced = sum(data.synced);
  const plain = sum(data.plain);
  return (
    <Card title={t("processing.batchTitle")}>
      <p className="small muted">{fmtDate(data.batch.started_at)} · {t("processing.batchTracks", { n: n(data.total) })}{data.in_progress ? ` · ${t("processing.batchRunning", { n: n(data.in_progress) })}` : ` · ${t("processing.batchDone")}`}</p>
      <dl className="kv">
        <dt>{t("processing.bSynced")}</dt><dd><strong>{n(synced)}</strong>{synced > 0 && <span className="small muted"> ({list(data.synced)})</span>}</dd>
        <dt>{t("processing.bPlain")}</dt><dd>{n(plain)}{plain > 0 && <span className="small muted"> ({list(data.plain)})</span>}</dd>
        <dt>{t("processing.bNone")}</dt><dd>{n(data.not_found)}</dd>
        {!!data.review && <><dt>{t("processing.bReview")}</dt><dd>{n(data.review)}</dd></>}
        {!!data.instrumental && <><dt>{t("processing.bInstrumental")}</dt><dd>{n(data.instrumental)}</dd></>}
        {!!(data.error || data.cancelled) && <><dt>{t("processing.bErrors")}</dt><dd>{n(data.error)} / {n(data.cancelled)}</dd></>}
      </dl>
    </Card>
  );
}
