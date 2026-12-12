import { useEffect, useState, type FormEvent } from "react";
import { api, setCsrf } from "../api";
import { Card, ErrorBox, toast, usePoll } from "../components/ui";
import { fmtBytes } from "../format";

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
  { title: "Detección de letras", keys: ["auto_process_new", "lrclib_enabled", "lrclib_min_score", "lrclib_requests_per_minute", "export_embedded_synced"] },
  { title: "Inteligencia artificial", keys: ["auto_align", "auto_transcribe", "preferred_language", "whisper_model", "whisper_compute_type", "whisper_beam_size", "demucs_model", "demucs_for_align", "max_track_minutes"] },
  { title: "Recursos y cola", keys: ["cpu_threads", "min_free_memory_mb", "job_max_attempts", "worker_stale_minutes"] },
  { title: "Calidad y escritura", keys: ["auto_save_min_score"] },
  { title: "Mantenimiento y sesión", keys: ["backup_interval_hours", "backup_keep", "session_hours"] },
];

const CHOICES: Record<string, string[]> = {
  whisper_model: ["tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"],
  whisper_compute_type: ["int8", "int8_float32", "float32"],
  demucs_model: ["htdemucs", "htdemucs_ft", "mdx_extra_q"],
};

const HINTS: Record<string, string> = {
  whisper_model: "small + INT8 es el equilibrio recomendado para un Intel N100. medium/large requieren mucha más memoria y tiempo.",
  demucs_model: "htdemucs_ft es 4 veces más lento (bolsa de 4 modelos).",
  preferred_language: "Ej.: es, en. Vacío = detección automática.",
  cpu_threads: "El límite real de CPU del worker se define en docker-compose (WORKER_CPUS).",
  min_free_memory_mb: "Si hay menos memoria disponible, los trabajos de IA se posponen.",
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
      input = <select value={String(v)} onChange={(e) => setValues({ ...values, [key]: e.target.value })}>{CHOICES[key].map((c) => <option key={c}>{c}</option>)}</select>;
    } else if (Array.isArray(spec.default)) {
      input = <input value={(v as string[] | undefined)?.join(", ") ?? ""} onChange={(e) => setValues({ ...values, [key]: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) })} />;
    } else if (typeof spec.default === "number") {
      input = <input type="number" step={Number.isInteger(spec.default) ? 1 : 0.01} value={String(v ?? "")} onChange={(e) => setValues({ ...values, [key]: e.target.value === "" ? "" : Number(e.target.value) })} />;
    } else {
      input = <input value={String(v ?? "")} onChange={(e) => setValues({ ...values, [key]: e.target.value })} />;
    }
    return (
      <label key={key} className={`field ${typeof spec.default === "boolean" ? "field-check" : ""}`}>
        <span className="field-label">{spec.description}</span>
        {input}
        {HINTS[key] && <span className="field-hint">{HINTS[key]}</span>}
      </label>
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
