import { getLang, t, tDyn } from "./i18n";
// Cliente HTTP: cookies de sesión (HttpOnly) + cabecera CSRF en peticiones de escritura.

let csrfToken: string | null = null;
let onUnauthorized: (() => void) | null = null;

export function setCsrf(token: string | null) {
  csrfToken = token;
}

export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn;
}

export class ApiError extends Error {
  status: number;
  data: unknown;
  constructor(status: number, message: string, data: unknown) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

function errorMessage(data: unknown, fallback: string): string {
  if (data && typeof data === "object" && "detail" in data) {
    const d = (data as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    if (d && typeof d === "object" && "message" in d) {
      const m = d as { message: string; errors?: Record<string, string> };
      const extra = m.errors ? ": " + Object.entries(m.errors).map(([k, v]) => `${tDyn("settings.field", k, k)} (${v})`).join(", ") : "";
      return m.message + extra;
    }
    if (Array.isArray(d)) return d.map((x) => (x && typeof x === "object" && "msg" in x ? String(x.msg) : String(x))).join("; ");
  }
  return fallback;
}

export async function api<T = unknown>(path: string, opts: { method?: string; body?: unknown; params?: Record<string, unknown> } = {}): Promise<T> {
  const method = opts.method ?? "GET";
  let url = path;
  if (opts.params) {
    const sp = new URLSearchParams();
    for (const [k, v] of Object.entries(opts.params)) {
      if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
    }
    const qs = sp.toString();
    if (qs) url += "?" + qs;
  }
  const headers: Record<string, string> = { Accept: "application/json", "X-UI-Lang": getLang() };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && csrfToken) headers["X-CSRF-Token"] = csrfToken;
  const res = await fetch(url, {
    method,
    headers,
    credentials: "same-origin",
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  let data: unknown = null;
  const text = await res.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!res.ok) {
    if (res.status === 401 && onUnauthorized && !path.startsWith("/api/auth/")) onUnauthorized();
    throw new ApiError(res.status, errorMessage(data, t("common.httpError", { status: res.status })), data);
  }
  return data as T;
}

// ---- Tipos compartidos ----------------------------------------------------

export interface Track {
  id: number;
  path: string;
  artist: string | null;
  title: string | null;
  album: string | null;
  duration: number | null;
  format: string;
  lyrics_state: string;
  lyrics_source: string | null;
  has_external_lrc: number;
  has_embedded_synced: number;
  has_embedded_plain: number;
  missing: number;
  skipped?: number;
  updated_at: string;
  last_scanned_at: string;
  job_status?: string | null;
  job_type?: string | null;
  lyrics_id?: number | null;
  quality_score?: number | null;
  review_reason?: string | null;
}

export interface Job {
  id: number;
  track_id: number;
  type: "lookup" | "align" | "transcribe";
  status: string;
  stage: string | null;
  progress: number | null;
  progress_detail: string | null;
  attempts: number;
  max_attempts: number;
  error: string | null;
  cancel_requested: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  not_before: string | null;
  artist: string | null;
  title: string | null;
  path: string;
  duration: number | null;
  result: Record<string, unknown> | null;
  metrics: Record<string, unknown> | null;
}

export interface Lyrics {
  id: number;
  track_id: number;
  source: string;
  kind: string;
  content: string;
  language: string | null;
  quality_score: number | null;
  status: string;
  file_path: string | null;
  created_at: string;
  details: Record<string, unknown> | null;
}

export interface WorkerStatus {
  online: boolean;
  seen: boolean;
  worker_id?: string;
  status?: string;
  age_seconds?: number;
  memory_available?: number;
  memory_limit?: number | null;
  memory_used?: number | null;
  cpu_limit?: number | null;
  postponed_reason?: string | null;
  torch?: string;
  faster_whisper?: string;
  demucs?: string;
  whisperx?: string;
  ctranslate2?: string;
  current_job?: number;
}
