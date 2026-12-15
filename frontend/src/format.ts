export function fmtDuration(sec: number | null | undefined): string {
  if (sec === null || sec === undefined || !isFinite(sec)) return "—";
  const s = Math.round(sec);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}` : `${m}:${String(r).padStart(2, "0")}`;
}

export function fmtBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(v >= 10 || i === 0 ? 0 : 1)} ${units[i]}`;
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleString("es-CL", { dateStyle: "short", timeStyle: "short" });
}

export function fmtRelative(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso).getTime();
  const diff = (Date.now() - d) / 1000;
  if (Math.abs(diff) < 60) return "hace un momento";
  const abs = Math.abs(diff);
  const fut = diff < 0;
  const unit = abs < 3600 ? [Math.round(abs / 60), "min"] : abs < 86400 ? [Math.round(abs / 3600), "h"] : [Math.round(abs / 86400), "d"];
  return fut ? `en ${unit[0]} ${unit[1]}` : `hace ${unit[0]} ${unit[1]}`;
}

export function elapsed(fromIso: string | null | undefined, toIso?: string | null): string {
  if (!fromIso) return "—";
  const a = new Date(fromIso).getTime();
  const b = toIso ? new Date(toIso).getTime() : Date.now();
  return fmtDuration(Math.max(0, (b - a) / 1000));
}

// mm:ss.cc <-> segundos
export function fmtTs(sec: number): string {
  if (!isFinite(sec) || sec < 0) sec = 0;
  const cs = Math.round(sec * 100);
  const m = Math.floor(cs / 6000);
  const s = Math.floor((cs % 6000) / 100);
  const c = cs % 100;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${String(c).padStart(2, "0")}`;
}

export function parseTs(text: string): number | null {
  const m = /^\s*(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\s*$/.exec(text);
  if (!m) return null;
  const frac = m[3] ? Number(m[3]) / Math.pow(10, m[3].length) : 0;
  const s = Number(m[2]);
  if (s >= 60) return null;
  return Number(m[1]) * 60 + s + frac;
}

export const STATE_LABELS: Record<string, string> = {
  unchecked: "Sin revisar",
  synced: "Sincronizada",
  plain: "Solo texto",
  none: "Sin letra",
  instrumental: "Instrumental",
  skipped: "Omitida",
  review: "Revisión",
  conflict: "Conflicto",
  error: "Error",
  processing: "En proceso",
};

export const SOURCE_LABELS: Record<string, string> = {
  external_lrc: "LRC externo",
  embedded_synced: "Incrustada (sinc.)",
  embedded_plain: "Incrustada (texto)",
  lrclib_synced: "LRCLIB sincronizada",
  lrclib_plain: "LRCLIB texto",
  lrclib: "LRCLIB",
  sidecar_txt: ".txt junto a la canción",
  embedded: "Incrustada",
  megalobiz_synced: "Megalobiz sincronizada",
  megalobiz: "Megalobiz",
  netease_synced: "NetEase sincronizada",
  netease_plain: "NetEase texto",
  netease: "NetEase",
  musixmatch_synced: "Musixmatch sincronizada",
  musixmatch_plain: "Musixmatch texto",
  musixmatch: "Musixmatch",
  aligned: "Alineada (IA)",
  transcribed: "Transcrita (IA)",
  manual: "Manual",
};

export const JOB_STATUS_LABELS: Record<string, string> = {
  pending: "Pendiente",
  searching: "Buscando",
  separating: "Separando voz",
  transcribing: "Transcribiendo",
  aligning: "Alineando",
  completed: "Completado",
  review: "Revisión",
  error: "Error",
  cancelled: "Cancelado",
};

export const JOB_TYPE_LABELS: Record<string, string> = {
  lookup: "Búsqueda",
  align: "Sincronización",
  transcribe: "Transcripción",
};

// Duración aproximada de trabajo: "45 min", "3,5 h", "2 d 4 h"
export function fmtWork(seconds: number): string {
  if (!isFinite(seconds) || seconds <= 0) return "0 min";
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))} min`;
  const h = seconds / 3600;
  if (h < 48) return `${h < 10 ? h.toFixed(1).replace(".", ",") : Math.round(h)} h`;
  const d = Math.floor(h / 24);
  return `${d} d ${Math.round(h - d * 24)} h`;
}

// Fecha/hora futura legible: "hoy 23:40", "mañana 05:10", "vie 13/12 05:10"
export function fmtWhen(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  const time = d.toLocaleTimeString("es-CL", { hour: "2-digit", minute: "2-digit" });
  const today = new Date();
  const days = Math.round((new Date(d.toDateString()).getTime() - new Date(today.toDateString()).getTime()) / 86400000);
  if (days === 0) return `hoy ${time}`;
  if (days === 1) return `mañana ${time}`;
  return `${d.toLocaleDateString("es-CL", { weekday: "short", day: "2-digit", month: "2-digit" })} ${time}`;
}
