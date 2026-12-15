import { useEffect, useState, type FormEvent } from "react";
import { api, setCsrf } from "../api";
import { Card, ErrorBox, Modal, toast, usePoll } from "../components/ui";
import { fmtBytes, fmtWhen } from "../format";

type Values = Record<string, unknown>;
interface SettingsData {
  values: Values;
  specs: Record<string, { default: unknown; description: string }>;
}
interface SystemData {
  version: string;
  paths: Record<string, string>;
  models: { name: string; size: number }[];
  backups: string[];
  cookie_secure_mode: string;
  worker: { online: boolean; memory_limit?: number | null; cpu_limit?: number | null };
}

const GROUPS: { title: string; keys: string[] }[] = [
  { title: "Escaneo", keys: ["scan_interval_hours", "scan_on_startup", "scan_exclude_patterns", "missing_retention_days"] },
  { title: "Detección de letras", keys: ["auto_process_new", "read_txt_sidecar", "export_embedded_synced", "lrclib_min_score"] },
  { title: "Fuentes de letras", keys: ["lrclib_enabled", "lrclib_requests_per_minute", "lyrics_sources"] },
  { title: "Inteligencia artificial", keys: ["auto_align", "auto_transcribe", "preferred_language", "whisper_model", "whisper_compute_type", "whisper_beam_size", "demucs_model", "demucs_for_align", "max_track_minutes"] },
  { title: "Recursos y cola", keys: ["cpu_threads", "min_free_memory_mb", "job_max_attempts", "worker_stale_minutes"] },
  { title: "Horarios", keys: ["ai_schedule", "ai_schedule_manual_bypass", "scan_schedule"] },
  { title: "Idioma por artista o carpeta", keys: ["language_rules"] },
  { title: "Publicar en LRCLIB", keys: ["lrclib_publish_enabled", "lrclib_publish_auto", "lrclib_publish_min_score"] },
  { title: "Servidor multimedia", keys: ["media_server_type", "media_server_url", "media_server_user", "media_server_secret"] },
  { title: "Calidad y escritura", keys: ["auto_save_min_score"] },
  { title: "Mantenimiento y sesión", keys: ["backup_interval_hours", "backup_keep", "session_hours"] },
];

const CHOICES: Record<string, string[]> = {
  whisper_model: ["tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"],
  whisper_compute_type: ["int8", "int8_float32", "float32"],
  demucs_model: ["htdemucs", "htdemucs_ft", "mdx_extra_q"],
  media_server_type: ["none", "navidrome", "jellyfin", "plex"],
};
const CHOICE_LABELS: Record<string, string> = { none: "Ninguno", navidrome: "Navidrome", jellyfin: "Jellyfin", plex: "Plex" };

const HINTS: Record<string, string> = {
  whisper_model: "small + INT8 es el equilibrio recomendado para un Intel N100. medium/large requieren mucha más memoria y tiempo.",
  demucs_model: "htdemucs_ft es 4 veces más lento (bolsa de 4 modelos).",
  preferred_language: "Ej.: es, en. Vacío = detección automática.",
  cpu_threads: "El límite real de CPU del worker se define en docker-compose (WORKER_CPUS).",
  min_free_memory_mb: "Si hay menos memoria disponible, los trabajos de IA se posponen.",
  ai_schedule: "Fuera de estas franjas no empieza ningún trabajo de IA (el que esté en curso termina). La búsqueda en LRCLIB no se limita.",
  ai_schedule_manual_bypass: "Permite usar «Transcribir» o «Sincronizar» desde el detalle de una canción o desde Revisión a cualquier hora. Las acciones masivas siempre respetan el horario.",
  scan_schedule: "Solo afecta a los escaneos automáticos periódicos; el escaneo manual funciona siempre.",
  media_server_url: "URL accesible desde el contenedor, p. ej. http://192.168.1.10:4533 (Navidrome), :8096 (Jellyfin) o :32400 (Plex).",
  media_server_user: "Navidrome exige un usuario administrador para iniciar escaneos.",
  read_txt_sidecar: "Si existe «Canción.txt» junto a «Canción.mp3», se usa como letra sin sincronizar (se sincroniza con IA). El archivo solo se lee.",
  lrclib_min_score: "Se aplica a LRCLIB y a las demás fuentes. Por debajo, la coincidencia se descarta o va a Revisión si queda cerca.",
  lrclib_publish_enabled: "Comparte con LRCLIB las letras que Orquestarr sincronizó o transcribió con IA, para que otros las encuentren. Nunca se envía lo que vino de LRCLIB u otras fuentes ni sus .lrc previos. No requiere cuenta ni clave.",
  lrclib_publish_auto: "Al guardar una letra elegible (automáticamente o al aprobarla en Revisión) queda en cola para publicarse. Sin esta opción, use el botón en el detalle de la canción o la casilla en Revisión.",
  lrclib_publish_min_score: "Solo para las guardadas sin pasar por Revisión. Las que usted aprueba se pueden publicar siempre.",
  lrclib_enabled: "LRCLIB es abierta y gratuita, y siempre se consulta primero.",
  media_server_secret: "Jellyfin: clave API (Panel de control → Claves API). Plex: X-Plex-Token. Se guarda en la base de datos de /data y nunca se muestra.",
};

export default function Settings({ username, onPasswordChanged }: { username: string; onPasswordChanged: () => void }) {
  const settings = usePoll(() => api<SettingsData>("/api/settings"), null);
  const system = usePoll(() => api<SystemData>("/api/system"), 30000);
  const [values, setValues] = useState<Values>({});
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (settings.data) setValues(settings.data.values);
  }, [settings.data]);

  const save = async () => {
    setError(null);
    try {
      const r = await api<{ values: Values }>("/api/settings", { method: "PUT", body: { values } });
      setValues(r.values);
      settings.reload();
      toast("Configuración guardada");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const backup = async () => {
    try {
      const r = await api<{ file: string }>("/api/backup", { method: "POST" });
      toast(`Respaldo creado: ${r.file}`);
      system.reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  const field = (key: string) => {
    const spec = settings.data?.specs[key];
    if (!spec) return null;
    const v = values[key];
    let input;
    if (typeof spec.default === "boolean") {
      input = <input type="checkbox" checked={Boolean(v)} onChange={(e) => setValues({ ...values, [key]: e.target.checked })} />;
    } else if (CHOICES[key]) {
      input = <select value={String(v)} onChange={(e) => setValues({ ...values, [key]: e.target.value })}>{CHOICES[key].map((c) => <option key={c} value={c}>{CHOICE_LABELS[c] ?? c}</option>)}</select>;
    } else if (key === "ai_schedule" || key === "scan_schedule") {
      input = <ScheduleEditor value={v as Schedule} onChange={(nv) => setValues({ ...values, [key]: nv })} />;
    } else if (key === "language_rules") {
      input = <RulesEditor value={(v as LanguageRule[]) ?? []} onChange={(nv) => setValues({ ...values, [key]: nv })} />;
    } else if (key === "lyrics_sources") {
      input = <SourcesEditor values={values} setValues={setValues} />;
    } else if (key === "media_server_secret") {
      input = <input type="password" autoComplete="new-password" value={String(v ?? "")} placeholder="(sin guardar)" onFocus={(e) => v === SECRET_MASK && e.currentTarget.select()} onChange={(e) => setValues({ ...values, [key]: e.target.value })} />;
    } else if (Array.isArray(spec.default)) {
      input = <input value={(v as string[] | undefined)?.join(", ") ?? ""} onChange={(e) => setValues({ ...values, [key]: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) })} />;
    } else if (typeof spec.default === "number") {
      input = <input type="number" step={Number.isInteger(spec.default) ? 1 : 0.01} value={String(v ?? "")} onChange={(e) => setValues({ ...values, [key]: e.target.value === "" ? "" : Number(e.target.value) })} />;
    } else {
      input = <input value={String(v ?? "")} onChange={(e) => setValues({ ...values, [key]: e.target.value })} />;
    }
    if (key === "media_server_user" && values.media_server_type !== "navidrome") return null;
    if (["media_server_url", "media_server_secret"].includes(key) && values.media_server_type === "none") return null;
    const Wrapper = typeof spec.default === "object" && spec.default !== null ? "div" : "label";
    return (
      <Wrapper key={key} className={`field ${typeof spec.default === "boolean" ? "field-check" : ""}`}>
        <span className="field-label">{spec.description}</span>
        {input}
        {HINTS[key] && <span className="field-hint">{HINTS[key]}</span>}
      </Wrapper>
    );
  };

  const sys = system.data;
  return (
    <div className="page">
      <div className="page-header">
        <h1>Configuración</h1>
        <div className="actions"><button className="btn btn-primary" onClick={save}>Guardar cambios</button></div>
      </div>
      <ErrorBox error={error || settings.error} />
      <div className="grid-2">
        {GROUPS.map((g) => (
          <Card key={g.title} title={g.title}>
            <div className="form">{g.keys.map(field)}</div>
            {g.title === "Servidor multimedia" && <MediaServerHelp values={values} />}
            {g.title === "Publicar en LRCLIB" && <LrclibPublishPanel savedEnabled={Boolean(settings.data?.values.lrclib_publish_enabled)} />}
            {g.title === "Idioma por artista o carpeta" && <p className="small muted">La regla de artista tiene prioridad; entre carpetas gana la más específica. Sin regla se usa el idioma preferido o la detección automática. También puede asignar el idioma de un artista desde Biblioteca → Artistas.</p>}
            {g.title === "Calidad y escritura" && (
              <p className="small muted">
                Reglas de escritura (fijas por seguridad): los archivos .lrc se guardan junto al audio con el mismo nombre, mediante escritura atómica;
                nunca se modifica el audio ni se sobrescribe un .lrc existente sin confirmación explícita en Revisión (el original se respalda).
              </p>
            )}
          </Card>
        ))}
        <Card title="Rutas y modelos">
          {sys && (
            <>
              <dl className="kv">
                {Object.entries(sys.paths).map(([k, v]) => (<span key={k} style={{ display: "contents" }}><dt>{k}</dt><dd className="mono small">{v}</dd></span>))}
              </dl>
              <p className="small muted">Las rutas del host (MUSIC_PATH, APP_DATA_PATH) se configuran en el archivo <code>.env</code> y requieren reiniciar los contenedores.</p>
              <h3 className="h3">Modelos descargados</h3>
              {sys.models.length === 0 ? <p className="muted small">Aún no hay modelos: se descargan una sola vez en el primer trabajo de IA.</p> : (
                <ul className="list small">{sys.models.map((m) => <li key={m.name}><b>{m.name}</b> · {fmtBytes(m.size)}</li>)}</ul>
              )}
              <h3 className="h3">Límites del worker (docker-compose)</h3>
              <p className="small">Memoria: {sys.worker.memory_limit ? fmtBytes(sys.worker.memory_limit) : "sin límite o desconocido"} · CPU: {sys.worker.cpu_limit ?? "sin límite o desconocido"}</p>
            </>
          )}
        </Card>
        <Card title="Respaldos de la base de datos" actions={<button className="btn btn-sm" onClick={backup}>Respaldar ahora</button>}>
          {sys && (sys.backups.length ? <ul className="list small mono">{sys.backups.slice(0, 10).map((b) => <li key={b}>{b}</li>)}</ul> : <p className="muted small">Sin respaldos todavía.</p>)}
          <p className="small muted">Restauración: ver README (sección «Respaldo y restauración»).</p>
        </Card>
        <DuplicateLrcCard />
        <PasswordCard username={username} onChanged={onPasswordChanged} cookieMode={sys?.cookie_secure_mode} />
      </div>
    </div>
  );
}

function PasswordCard({ username, onChanged, cookieMode }: { username: string; onChanged: () => void; cookieMode?: string }) {
  const [cur, setCur] = useState("");
  const [n1, setN1] = useState("");
  const [n2, setN2] = useState("");
  const [error, setError] = useState<string | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (n1 !== n2) return setError("Las contraseñas nuevas no coinciden");
    try {
      const r = await api<{ csrf_token: string }>("/api/auth/password", { method: "POST", body: { current_password: cur, new_password: n1 } });
      setCsrf(r.csrf_token);
      setCur(""); setN1(""); setN2("");
      toast("Contraseña cambiada; se cerraron las demás sesiones");
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };
  const logoutAll = async () => {
    await api("/api/auth/logout-all", { method: "POST" });
    onChanged();
  };
  return (
    <Card title="Autenticación">
      <p className="small">Usuario: <b>{username}</b> · Cookie segura: <code>{cookieMode ?? "auto"}</code></p>
      <form className="form" onSubmit={submit}>
        <label className="field"><span className="field-label">Contraseña actual</span><input type="password" value={cur} onChange={(e) => setCur(e.target.value)} autoComplete="current-password" required /></label>
        <label className="field"><span className="field-label">Nueva contraseña</span><input type="password" value={n1} onChange={(e) => setN1(e.target.value)} autoComplete="new-password" required /></label>
        <label className="field"><span className="field-label">Repetir nueva contraseña</span><input type="password" value={n2} onChange={(e) => setN2(e.target.value)} autoComplete="new-password" required /></label>
        <ErrorBox error={error} />
        <div className="actions"><button className="btn" type="submit">Cambiar contraseña</button><button className="btn btn-ghost" type="button" onClick={logoutAll}>Cerrar todas las sesiones</button></div>
      </form>
    </Card>
  );
}

// ---- Editores específicos -------------------------------------------------

const SECRET_MASK = "••••••••";
const DAYS = ["L", "M", "X", "J", "V", "S", "D"];
const DAY_TITLES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"];

interface Window { days: number[]; start: string; end: string }
interface Schedule { enabled: boolean; windows: Window[] }
interface LanguageRule { type: "artist" | "folder"; value: string; language: string }

function ScheduleEditor({ value, onChange }: { value: Schedule | undefined; onChange: (v: Schedule) => void }) {
  const sched: Schedule = value ?? { enabled: false, windows: [] };
  const setWin = (i: number, w: Partial<Window>) => onChange({ ...sched, windows: sched.windows.map((x, j) => (j === i ? { ...x, ...w } : x)) });
  return (
    <div className="schedule">
      <label className="check"><input type="checkbox" checked={sched.enabled} onChange={(e) => onChange({ ...sched, enabled: e.target.checked, windows: sched.windows.length ? sched.windows : [{ days: [0, 1, 2, 3, 4, 5, 6], start: "01:00", end: "08:00" }] })} /> Limitar a estas franjas</label>
      {sched.enabled && (
        <>
          {sched.windows.map((w, i) => (
            <div key={i} className="schedule-row">
              <div className="days" role="group" aria-label="Días">
                {DAYS.map((d, di) => (
                  <button key={di} type="button" title={DAY_TITLES[di]} aria-pressed={w.days.includes(di)} className={`day ${w.days.includes(di) ? "on" : ""}`}
                    onClick={() => setWin(i, { days: w.days.includes(di) ? w.days.filter((x) => x !== di) : [...w.days, di].sort() })}>{d}</button>
                ))}
              </div>
              <input type="time" value={w.start} onChange={(e) => setWin(i, { start: e.target.value })} aria-label="Desde" />
              <span className="muted small">a</span>
              <input type="time" value={w.end} onChange={(e) => setWin(i, { end: e.target.value })} aria-label="Hasta" />
              {w.end <= w.start && <span className="small muted">{w.end === w.start ? "(todo el día)" : "(hasta el día siguiente)"}</span>}
              <button type="button" className="btn btn-icon" title="Quitar franja" onClick={() => onChange({ ...sched, windows: sched.windows.filter((_, j) => j !== i) })}>✕</button>
            </div>
          ))}
          {sched.windows.length < 14 && <button type="button" className="btn btn-ghost btn-sm" onClick={() => onChange({ ...sched, windows: [...sched.windows, { days: [5, 6], start: "10:00", end: "18:00" }] })}>＋ Añadir franja</button>}
        </>
      )}
    </div>
  );
}

function RulesEditor({ value, onChange }: { value: LanguageRule[]; onChange: (v: LanguageRule[]) => void }) {
  const set = (i: number, r: Partial<LanguageRule>) => onChange(value.map((x, j) => (j === i ? { ...x, ...r } : x)));
  return (
    <div className="rules">
      {value.length === 0 && <p className="small muted">Sin reglas.</p>}
      {value.map((r, i) => (
        <div key={i} className="rule-row">
          <select value={r.type} onChange={(e) => set(i, { type: e.target.value as LanguageRule["type"] })} aria-label="Tipo de regla">
            <option value="artist">Artista</option>
            <option value="folder">Carpeta</option>
          </select>
          <input value={r.value} placeholder={r.type === "artist" ? "Nombre exacto del artista" : "Carpeta, p. ej. Rock/Latino"} onChange={(e) => set(i, { value: e.target.value })} aria-label="Artista o carpeta" />
          <input className="lang" value={r.language} placeholder="es" maxLength={3} onChange={(e) => set(i, { language: e.target.value.toLowerCase() })} aria-label="Idioma" />
          <button type="button" className="btn btn-icon" title="Quitar regla" onClick={() => onChange(value.filter((_, j) => j !== i))}>✕</button>
        </div>
      ))}
      <button type="button" className="btn btn-ghost btn-sm" onClick={() => onChange([...value, { type: "artist", value: "", language: "" }])}>＋ Añadir regla</button>
    </div>
  );
}

function MediaServerHelp({ values }: { values: Values }) {
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  if (values.media_server_type === "none") {
    return <p className="small muted">Opcional: al terminar toda la cola, Orquestarr puede pedir a Navidrome, Jellyfin o Plex que reescaneen la biblioteca para que las letras nuevas aparezcan sin esperar a su escaneo programado.</p>;
  }
  const test = async () => {
    setBusy(true);
    setResult(null);
    try {
      const r = await api<{ message: string }>("/api/media-server/test", { method: "POST", body: { type: values.media_server_type, url: values.media_server_url, user: values.media_server_user, secret: values.media_server_secret } });
      setResult({ ok: true, text: r.message });
    } catch (e) {
      setResult({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <div className="actions"><button type="button" className="btn btn-sm" disabled={busy} onClick={test}>{busy ? "Probando…" : "Probar conexión"}</button></div>
      {result && <div className={`alert small ${result.ok ? "alert-ok" : "alert-error"}`}>{result.text}</div>}
      <p className="small muted">
        Se avisa una sola vez cada vez que la cola queda vacía (sin trabajos pendientes ni en curso) y se escribió al menos un .lrc nuevo; nunca por cada archivo.
        La prueba solo comprueba la conexión y no lanza ningún escaneo. Recuerde guardar los cambios.
      </p>
    </>
  );
}

interface SourceEntry { id: string; enabled: boolean }
interface SourceStatus {
  id: string;
  label: string;
  official: boolean;
  synced: boolean;
  key_setting: string | null;
  key_required: boolean;
  has_key: boolean;
  paused: string | null;
  paused_until: string | null;
  last_ok: string | null;
  last_error: string | null;
  notes: Record<string, string>;
}

const SOURCE_INFO: Record<string, { label: string; text: string; keyLabel?: string; keyHint?: string }> = {
  megalobiz: {
    label: "Megalobiz",
    text: "API pública y gratuita de letras sincronizadas. Sin clave: 30 consultas por minuto y 1000 al día. Uso personal y no comercial; se guarda el enlace a la página de cada letra.",
    keyLabel: "Clave de API (opcional)",
    keyHint: "Gratuita en megalobiz.com/developers: sube el límite a 300 por minuto y 20 000 al día.",
  },
  netease: {
    label: "NetEase",
    text: "API no oficial de NetEase Cloud Music (China), sin clave. Buen catálogo occidental y asiático. Puede dejar de funcionar sin aviso y sus términos no autorizan este uso: actívela bajo su responsabilidad.",
  },
  musixmatch: {
    label: "Musixmatch",
    text: "Solo con la API oficial. Según su documentación, las letras sincronizadas requieren un plan de pago; el plan gratuito entrega letras recortadas, que se descartan. Sin clave no se consulta.",
    keyLabel: "Clave de API",
    keyHint: "Se obtiene en developer.musixmatch.com.",
  },
};

function SourcesEditor({ values, setValues }: { values: Values; setValues: React.Dispatch<React.SetStateAction<Values>> }) {
  const status = usePoll(() => api<{ sources: SourceStatus[] }>("/api/lyrics-sources"), 30000);
  const [results, setResults] = useState<Record<string, { ok: boolean; text: string } | undefined>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const list = (values.lyrics_sources as SourceEntry[] | undefined) ?? [];
  const byId = Object.fromEntries((status.data?.sources ?? []).map((s) => [s.id, s]));
  const update = (next: SourceEntry[]) => setValues((v) => ({ ...v, lyrics_sources: next }));
  const move = (i: number, d: number) => {
    const next = [...list];
    const j = i + d;
    if (j < 0 || j >= next.length) return;
    [next[i], next[j]] = [next[j], next[i]];
    update(next);
  };
  const test = async (s: SourceEntry) => {
    const keySetting = byId[s.id]?.key_setting;
    setBusy(s.id);
    setResults((r) => ({ ...r, [s.id]: undefined }));
    try {
      const r = await api<{ message: string }>(`/api/lyrics-sources/${s.id}/test`, { method: "POST", body: { key: keySetting ? String(values[keySetting] ?? "") : "" } });
      setResults((x) => ({ ...x, [s.id]: { ok: true, text: r.message } }));
    } catch (e) {
      setResults((x) => ({ ...x, [s.id]: { ok: false, text: e instanceof Error ? e.message : String(e) } }));
    } finally {
      setBusy(null);
    }
  };
  const resume = async (id: string) => {
    try {
      await api(`/api/lyrics-sources/${id}/resume`, { method: "POST" });
      toast("Fuente reanudada");
      status.reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };
  return (
    <div className="sources">
      <p className="small muted">Se consultan en este orden después de LRCLIB, solo para las canciones sin letra sincronizada. Una letra sincronizada de cualquier fuente tiene prioridad sobre una sin sincronizar. Todas vienen desactivadas.</p>
      {list.map((s, i) => {
        const info = SOURCE_INFO[s.id] ?? { label: s.id, text: "" };
        const st = byId[s.id];
        const keySetting = st?.key_setting;
        const res = results[s.id];
        return (
          <div key={s.id} className={`source-row ${s.enabled ? "" : "is-off"}`}>
            <div className="source-head">
              <label className="source-toggle">
                <input type="checkbox" checked={s.enabled} onChange={(e) => update(list.map((x) => (x.id === s.id ? { ...x, enabled: e.target.checked } : x)))} />
                <strong>{i + 1}. {info.label}</strong>
              </label>
              {st && <span className={`badge ${st.official ? "badge-synced" : "badge-review"}`}>{st.official ? "API oficial" : "No oficial"}</span>}
              <span className="source-move">
                <button type="button" className="btn btn-sm" disabled={i === 0} onClick={() => move(i, -1)} aria-label={`Subir ${info.label}`}>↑</button>
                <button type="button" className="btn btn-sm" disabled={i === list.length - 1} onClick={() => move(i, 1)} aria-label={`Bajar ${info.label}`}>↓</button>
              </span>
            </div>
            <p className="small muted">{info.text}</p>
            {keySetting && (
              <label className="field">
                <span className="field-label">{info.keyLabel}</span>
                <input type="password" autoComplete="new-password" value={String(values[keySetting] ?? "")} placeholder="(sin guardar)"
                  onFocus={(e) => values[keySetting] === SECRET_MASK && e.currentTarget.select()}
                  onChange={(e) => setValues((v) => ({ ...v, [keySetting]: e.target.value }))} />
                {info.keyHint && <span className="field-hint">{info.keyHint} Se guarda en la base de datos de /data y nunca se muestra.</span>}
              </label>
            )}
            {st?.paused && (
              <div className="alert alert-warn small">
                En pausa hasta {fmtWhen(st.paused_until)}: {st.paused}.{" "}
                <button type="button" className="btn-link" onClick={() => resume(s.id)}>Reanudar ahora</button>
              </div>
            )}
            {st && Object.values(st.notes).map((n) => <p key={n} className="small muted">Nota: {n}.</p>)}
            {st && !st.paused && st.last_error && <p className="small muted">Último error: {st.last_error}</p>}
            <div className="actions">
              <button type="button" className="btn btn-sm" disabled={busy === s.id || (st?.key_required && !values[keySetting ?? ""])} onClick={() => test(s)}>
                {busy === s.id ? "Probando…" : "Probar"}
              </button>
            </div>
            {res && <div className={`alert small ${res.ok ? "alert-ok" : "alert-error"}`}>{res.text}</div>}
          </div>
        );
      })}
      <p className="small muted">Si una fuente pide esperar (429), rechaza la clave o falla varias veces seguidas, se pausa sola y se muestra aquí el motivo; mientras tanto se usan las demás. Recuerde guardar los cambios.</p>
    </div>
  );
}

interface DupItem { track_id: number; artist: string | null; title: string | null; lrc_path: string; lines: number; duplicates: number; from_review: boolean }

function DuplicateLrcCard() {
  const [data, setData] = useState<{ checked: number; items: DupItem[] } | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const [ask, setAsk] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const search = async () => {
    setBusy(true);
    setError(null);
    try {
      const d = await api<{ checked: number; items: DupItem[] }>("/api/maintenance/duplicate-lrc");
      setData(d);
      // Por defecto solo se marcan los guardados desde Revisión, que son los que causó el error.
      setSelected(new Set(d.items.filter((x) => x.from_review).map((x) => x.track_id)));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const repair = async () => {
    setBusy(true);
    try {
      const r = await api<{ repaired: number; removed_lines: number; unchanged: number; failed: { track_id: number; error: string }[] }>(
        "/api/maintenance/duplicate-lrc/repair", { method: "POST", body: { track_ids: [...selected] } });
      toast(`${r.repaired} ${r.repaired === 1 ? "archivo reparado" : "archivos reparados"} (${r.removed_lines} líneas repetidas quitadas)`
        + (r.unchanged ? ` · ${r.unchanged} ya no tenían repeticiones` : "") + (r.failed.length ? ` · ${r.failed.length} con error` : ""),
        r.failed.length ? "error" : "ok");
      setAsk(false);
      await search();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    } finally {
      setBusy(false);
    }
  };

  const toggle = (id: number) => setSelected((sel) => { const n = new Set(sel); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const items = data?.items ?? [];
  const all = items.length > 0 && items.every((x) => selected.has(x.track_id));
  const lines = items.filter((x) => selected.has(x.track_id)).reduce((a, x) => a + x.duplicates, 0);

  return (
    <Card title="Reparar .lrc con líneas duplicadas" actions={<button className="btn btn-sm" disabled={busy} onClick={search}>{data ? "Buscar de nuevo" : "Buscar archivos afectados"}</button>}>
      <p className="small muted">
        Hasta la versión 0.4.0, guardar una letra desde Revisión escribía cada línea dos veces. Esta herramienta busca los .lrc de la biblioteca
        con líneas repetidas exactas (mismo tiempo y mismo texto). Buscar no modifica nada; solo se reescriben los archivos que marque y confirme,
        y antes se guarda una copia de cada original en <code>/data/backups/lrc/</code>.
      </p>
      <ErrorBox error={error} />
      {data && (items.length === 0 ? <p className="small">Se revisaron {data.checked} archivos .lrc: ninguno tiene líneas repetidas.</p> : (
        <>
          <p className="small">Se revisaron {data.checked} archivos .lrc; {items.length} tienen líneas repetidas. Vienen marcados los que se guardaron desde Revisión.</p>
          <div className="table-wrap dup-table">
            <table className="table small">
              <thead><tr>
                <th><input type="checkbox" checked={all} aria-label="Marcar todos" onChange={() => setSelected(all ? new Set() : new Set(items.map((x) => x.track_id)))} /></th>
                <th>Archivo</th><th>Líneas</th><th>Repetidas</th><th>Origen</th>
              </tr></thead>
              <tbody>
                {items.map((x) => (
                  <tr key={x.track_id}>
                    <td><input type="checkbox" checked={selected.has(x.track_id)} aria-label={`Marcar ${x.lrc_path}`} onChange={() => toggle(x.track_id)} /></td>
                    <td><div>{[x.artist, x.title].filter(Boolean).join(" — ") || "(sin etiquetas)"}</div><div className="mono muted break">{x.lrc_path}</div></td>
                    <td>{x.lines}</td>
                    <td>{x.duplicates}</td>
                    <td>{x.from_review ? "Guardado desde Revisión" : "Otro origen"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="actions">
            <button className="btn btn-primary" disabled={busy || selected.size === 0} onClick={() => setAsk(true)}>Reparar marcados ({selected.size})</button>
          </div>
        </>
      ))}
      <Modal open={ask} title="Reparar .lrc: confirmar" onClose={() => !busy && setAsk(false)}
        footer={<>
          <button className="btn btn-ghost" disabled={busy} onClick={() => setAsk(false)}>Volver</button>
          <button className="btn btn-primary" disabled={busy} onClick={repair}>Reparar {selected.size} {selected.size === 1 ? "archivo" : "archivos"}</button>
        </>}>
        <p>Se reescribirán <strong>{selected.size}</strong> {selected.size === 1 ? "archivo .lrc" : "archivos .lrc"} quitando {lines} líneas repetidas.</p>
        <p className="small muted">Solo se quitan las líneas idénticas a otra anterior (mismo tiempo y mismo texto); el resto del archivo queda igual. Antes de reescribir se copia cada original en <code>/data/backups/lrc/</code>. El audio nunca se modifica.</p>
      </Modal>
    </Card>
  );
}

interface PubItem { id: number; track_id: number; status: string; message: string | null; trigger: string; updated_at: string; published_at: string | null; artist: string | null; title: string | null }
const PUB_STATUS: Record<string, string> = { pending: "En cola", publishing: "Publicando…", published: "Publicada", skipped: "No enviada", error: "Error" };

function LrclibPublishPanel({ savedEnabled }: { savedEnabled: boolean }) {
  const { data, reload } = usePoll(() => api<{ enabled: boolean; counts: Record<string, number>; items: PubItem[] }>("/api/lrclib-publish"), 10000);
  const [busy, setBusy] = useState(false);
  const [ask, setAsk] = useState(false);

  const queueExisting = async () => {
    setBusy(true);
    try {
      const r = await api<{ queued: number; not_eligible: Record<string, number> }>("/api/lrclib-publish/queue-existing", { method: "POST" });
      const skipped = Object.entries(r.not_eligible).map(([k, n]) => `${n} ${k}`).join("; ");
      toast(`${r.queued} ${r.queued === 1 ? "letra en cola" : "letras en cola"}${skipped ? ` · no elegibles: ${skipped}` : ""}`);
      setAsk(false);
      reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    } finally {
      setBusy(false);
    }
  };
  const remove = async (id: number) => {
    try {
      await api(`/api/lrclib-publish/${id}`, { method: "DELETE" });
      reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };

  const counts = data?.counts ?? {};
  const items = data?.items ?? [];
  return (
    <div className="publish-panel">
      <p className="small muted">
        Antes de enviar se consulta LRCLIB: si ya tiene letra sincronizada para esa canción y duración (±2 s), no se envía, para no reemplazar la de otra persona.
        Se exigen título, artista, álbum y duración. Cada envío requiere resolver una prueba de trabajo (unos segundos a un minuto de CPU, en segundo plano y con prioridad baja).
        Lo publicado queda público en lrclib.net y no se puede retirar desde aquí.
      </p>
      {savedEnabled && (
        <>
          <p className="small">
            {Object.keys(PUB_STATUS).filter((k) => counts[k]).map((k) => `${PUB_STATUS[k]}: ${counts[k]}`).join(" · ") || "Todavía no se ha publicado nada."}
          </p>
          <div className="actions">
            <button className="btn btn-sm" disabled={busy} onClick={() => setAsk(true)}>Publicar las ya guardadas…</button>
          </div>
          {items.length > 0 && (
            <div className="table-wrap dup-table">
              <table className="table small">
                <thead><tr><th>Canción</th><th>Estado</th><th>Cuándo</th><th></th></tr></thead>
                <tbody>
                  {items.map((x) => (
                    <tr key={x.id}>
                      <td>{[x.artist, x.title].filter(Boolean).join(" — ") || `#${x.track_id}`}</td>
                      <td><span className={`badge badge-pub-${x.status}`}>{PUB_STATUS[x.status] ?? x.status}</span>{x.message && x.status !== "published" && <div className="muted">{x.message}</div>}</td>
                      <td>{fmtWhen(x.published_at ?? x.updated_at)}</td>
                      <td>{x.status === "pending" && <button className="btn btn-ghost btn-sm" onClick={() => remove(x.id)}>Quitar</button>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
      {!savedEnabled && <p className="small">Active la opción y guarde los cambios para ver el estado y publicar las letras ya guardadas.</p>}
      <Modal open={ask} title="Publicar en LRCLIB las letras ya guardadas" onClose={() => !busy && setAsk(false)}
        footer={<>
          <button className="btn btn-ghost" disabled={busy} onClick={() => setAsk(false)}>Volver</button>
          <button className="btn btn-primary" disabled={busy} onClick={queueExisting}>Poner en cola</button>
        </>}>
        <p>Se pondrán en cola todas las letras guardadas que generó Orquestarr y cumplen las reglas (aprobadas en Revisión, o guardadas automáticamente con la calidad mínima), salvo las ya enviadas.</p>
        <p className="small muted">Se publican de a una en segundo plano. Las que LRCLIB ya tenga sincronizadas no se envían. Puede quitar de la cola las que aún no se enviaron.</p>
      </Modal>
    </div>
  );
}
