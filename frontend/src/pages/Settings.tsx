import { useEffect, useState, type FormEvent } from "react";
import { api, setCsrf } from "../api";
import { Card, ErrorBox, Modal, toast, usePoll } from "../components/ui";
import { setNavGuard } from "../App";
import { fmtBytes, fmtWhen } from "../format";
import { fmtNum, t, tDyn, tn, type Key } from "../i18n";
import { tj } from "../i18n/rich";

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

interface CardDef { title: Key; keys: string[]; note?: Key }
interface SectionDef { id: string; label: Key; cards: CardDef[] }

// Secciones de Configuración. Cada ajuste aparece en una sola tarjeta.
export const SECTIONS: SectionDef[] = [
  { id: "general", label: "settings.sec.general", cards: [{ title: "settings.card.interface", keys: ["ui_language", "session_hours"] }] },
  {
    id: "library", label: "settings.sec.library", cards: [
      { title: "settings.card.scan", keys: ["scan_interval_hours", "scan_on_startup", "scan_exclude_patterns", "missing_retention_days"] },
      { title: "settings.card.localLyrics", keys: ["auto_process_new", "read_txt_sidecar", "export_embedded_synced"] },
      { title: "settings.card.writing", keys: ["embed_lyrics_enabled"], note: "settings.note.writing" },
    ],
  },
  {
    id: "sources", label: "settings.sec.sources", cards: [
      { title: "settings.card.lrclib", keys: ["lrclib_enabled", "lrclib_requests_per_minute", "lrclib_min_score"] },
      { title: "settings.card.otherSources", keys: ["lyrics_sources"] },
    ],
  },
  {
    id: "ai", label: "settings.sec.ai", cards: [
      { title: "settings.card.automation", keys: ["auto_align", "auto_transcribe", "auto_save_min_score"] },
      { title: "settings.card.instrumental", keys: ["instrumental_detection", "instrumental_title_words", "instrumental_genres"] },
      { title: "settings.card.models", keys: ["whisper_model", "whisper_compute_type", "whisper_beam_size", "demucs_model", "demucs_for_align", "max_track_minutes"] },
      { title: "settings.card.language", keys: ["preferred_language", "language_rules"], note: "settings.note.rules" },
    ],
  },
  {
    id: "schedule", label: "settings.sec.schedule", cards: [
      { title: "settings.card.schedules", keys: ["ai_schedule", "ai_schedule_manual_bypass", "scan_schedule"] },
      { title: "settings.card.resources", keys: ["cpu_threads", "min_free_memory_mb", "job_max_attempts", "worker_stale_minutes"] },
    ],
  },
  {
    id: "integrations", label: "settings.sec.integrations", cards: [
      { title: "settings.card.importHook", keys: ["import_hook_enabled", "import_path_prefixes"] },
      { title: "settings.card.mediaServer", keys: ["media_server_type", "media_server_url", "media_server_user", "media_server_secret"] },
      { title: "library.pub.title", keys: ["lrclib_publish_enabled", "lrclib_publish_auto", "lrclib_publish_min_score"] },
    ],
  },
  { id: "system", label: "settings.sec.system", cards: [] },
];

const sectionKeys = (s: SectionDef) => s.cards.flatMap((c) => c.keys).concat(s.id === "system" ? ["backup_interval_hours", "backup_keep"] : []);
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

const CHOICES: Record<string, string[]> = {
  whisper_model: ["tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"],
  whisper_compute_type: ["int8", "int8_float32", "float32"],
  demucs_model: ["htdemucs", "htdemucs_ft", "mdx_extra_q"],
  media_server_type: ["none", "navidrome", "jellyfin", "plex"],
  ui_language: ["auto", "es", "en"],
};
const hint = (key: string) => tDyn("settings.hint", key, "");
const choiceLabel = (key: string, c: string) => tDyn(`settings.choice.${key}`, c, c);

export default function Settings({ section, username, onPasswordChanged }: { section: string; username: string; onPasswordChanged: () => void }) {
  const settings = usePoll(() => api<SettingsData>("/api/settings"), null);
  const system = usePoll(() => api<SystemData>("/api/system"), 30000);
  const [values, setValues] = useState<Values>({});
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const current = SECTIONS.find((s) => s.id === section) ?? SECTIONS[0];

  useEffect(() => {
    if (settings.data) setValues(settings.data.values);
  }, [settings.data]);

  const saved = settings.data?.values;
  const dirtyKeys = saved ? Object.keys(values).filter((k) => !same(values[k], saved[k])) : [];
  const dirty = dirtyKeys.length > 0;
  const sectionDirty = (s: SectionDef) => {
    const keys = sectionKeys(s);
    // Las claves de las fuentes adicionales se editan dentro de su propia tarjeta.
    if (s.id === "sources") keys.push("megalobiz_api_key", "musixmatch_api_key");
    return dirtyKeys.some((k) => keys.includes(k));
  };

  // Avisar antes de salir de Configuración (o cerrar la pestaña) con cambios sin guardar.
  useEffect(() => {
    if (!dirty) return;
    const onUnload = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", onUnload);
    setNavGuard((next) => next.route === "settings" || window.confirm(t("settings.leaveConfirm")));
    return () => {
      window.removeEventListener("beforeunload", onUnload);
      setNavGuard(null);
    };
  }, [dirty]);

  const save = async () => {
    setError(null);
    setSaving(true);
    try {
      // Solo se envían los ajustes modificados (el Historial registra exactamente qué cambió).
      const changed = Object.fromEntries(dirtyKeys.map((k) => [k, values[k]]));
      const r = await api<{ values: Values }>("/api/settings", { method: "PUT", body: { values: changed } });
      const langChanged = saved && !same(saved.ui_language, r.values.ui_language);
      setValues(r.values);
      settings.reload();
      toast(t("settings.saved"));
      // El idioma se aplica a toda la interfaz: se recarga la página con el nuevo idioma.
      if (langChanged) {
        setNavGuard(null);
        window.setTimeout(() => window.location.reload(), 300);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const discard = () => {
    if (saved) setValues(saved);
    setError(null);
  };

  const backup = async () => {
    try {
      const r = await api<{ file: string }>("/api/backup", { method: "POST" });
      toast(t("settings.backupCreated", { file: r.file }));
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
      input = <select value={String(v)} onChange={(e) => setValues({ ...values, [key]: e.target.value })}>{CHOICES[key].map((c) => <option key={c} value={c}>{choiceLabel(key, c)}</option>)}</select>;
    } else if (key === "ai_schedule" || key === "scan_schedule") {
      input = <ScheduleEditor value={v as Schedule} onChange={(nv) => setValues({ ...values, [key]: nv })} />;
    } else if (key === "language_rules") {
      input = <RulesEditor value={(v as LanguageRule[]) ?? []} onChange={(nv) => setValues({ ...values, [key]: nv })} />;
    } else if (key === "lyrics_sources") {
      input = <SourcesEditor values={values} setValues={setValues} />;
    } else if (key === "media_server_secret") {
      input = <input type="password" autoComplete="new-password" value={String(v ?? "")} placeholder={t("settings.notSaved")} onFocus={(e) => v === SECRET_MASK && e.currentTarget.select()} onChange={(e) => setValues({ ...values, [key]: e.target.value })} />;
    } else if (Array.isArray(spec.default)) {
      input = <ListInput value={(v as string[] | undefined) ?? []} onChange={(nv) => setValues({ ...values, [key]: nv })} />;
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
        <span className="field-label">{tDyn("settings.field", key, spec.description)}</span>
        {input}
        {hint(key) && <span className="field-hint">{hint(key)}</span>}
      </Wrapper>
    );
  };

  const sys = system.data;
  const body = (
    <>
      {current.cards.map((c) => (
        <Card key={c.title} title={t(c.title)}>
          {c.keys.length > 0 && <div className="form">{c.keys.map(field)}</div>}
          {c.title === "settings.card.writing" && <EmbedPanel savedEnabled={Boolean(saved?.embed_lyrics_enabled)} />}
          {c.title === "settings.card.importHook" && <ImportHookPanel savedEnabled={Boolean(saved?.import_hook_enabled)} />}
          {c.title === "settings.card.mediaServer" && <MediaServerHelp values={values} />}
          {c.title === "library.pub.title" && <LrclibPublishPanel savedEnabled={Boolean(saved?.lrclib_publish_enabled)} />}
          {c.note && <p className="small muted">{t(c.note)}</p>}
        </Card>
      ))}
      {current.id === "general" && <PasswordCard username={username} onChanged={onPasswordChanged} cookieMode={sys?.cookie_secure_mode} />}
      {current.id === "system" && (
        <>
          <Card title={t("settings.sys.paths")}>
            {sys && (
              <>
                <dl className="kv">
                  {Object.entries(sys.paths).map(([k, v]) => (<span key={k} style={{ display: "contents" }}><dt>{tDyn("settings.path", k, k)}</dt><dd className="mono small">{v}</dd></span>))}
                </dl>
                <p className="small muted">{tj("settings.sys.pathsNote", { env: <code>.env</code> })}</p>
                <h3 className="h3">{t("settings.sys.models")}</h3>
                {sys.models.length === 0 ? <p className="muted small">{t("settings.sys.noModels")}</p> : (
                  <ul className="list small">{sys.models.map((m) => <li key={m.name}><b>{m.name}</b> · {fmtBytes(m.size)}</li>)}</ul>
                )}
                <h3 className="h3">{t("settings.sys.limits")}</h3>
                <p className="small">{t("settings.sys.memory")}: {sys.worker.memory_limit ? fmtBytes(sys.worker.memory_limit) : t("settings.sys.unknownLimit")} · CPU: {sys.worker.cpu_limit ?? t("settings.sys.unknownLimit")}</p>
              </>
            )}
          </Card>
          <Card title={t("settings.sys.backups")} actions={<button className="btn btn-sm" onClick={backup}>{t("settings.sys.backupNow")}</button>}>
            <div className="form">{["backup_interval_hours", "backup_keep"].map(field)}</div>
            <h3 className="h3">{t("settings.sys.lastBackups")}</h3>
            {sys && (sys.backups.length ? <ul className="list small mono">{sys.backups.slice(0, 10).map((b) => <li key={b}>{b}</li>)}</ul> : <p className="muted small">{t("settings.sys.noBackups")}</p>)}
            <p className="small muted">{t("settings.sys.restore")}</p>
          </Card>
          <DuplicateLrcCard />
        </>
      )}
    </>
  );

  return (
    <div className="page">
      <div className="page-header settings-header">
        <h1>{t("nav.settings")}</h1>
        <div className="actions">
          {dirty && <span className="small unsaved">{t("settings.unsaved")}</span>}
          {dirty && <button className="btn btn-ghost" onClick={discard} disabled={saving}>{t("settings.discard")}</button>}
          <button className="btn btn-primary" onClick={save} disabled={!dirty || saving}>{saving ? t("settings.saving") : t("settings.save")}</button>
        </div>
      </div>
      <ErrorBox error={error || settings.error} />
      <div className="settings-layout">
        <nav className="settings-nav" aria-label={t("settings.sections")}>
          {SECTIONS.map((s) => (
            <a key={s.id} href={`#/settings/${s.id}`} className={s.id === current.id ? "active" : ""} aria-current={s.id === current.id ? "page" : undefined}>
              {t(s.label)}
              {sectionDirty(s) && <span className="dirty-dot" title={t("settings.unsaved")} />}
            </a>
          ))}
        </nav>
        <select className="settings-select" aria-label={t("settings.section")} value={current.id} onChange={(e) => { window.location.hash = `#/settings/${e.target.value}`; }}>
          {SECTIONS.map((s) => <option key={s.id} value={s.id}>{t(s.label)}{sectionDirty(s) ? " •" : ""}</option>)}
        </select>
        <div className="settings-body">
          <h2 className="settings-title">{t(current.label)}</h2>
          {body}
        </div>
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
    if (n1 !== n2) return setError(t("settings.pw.mismatch"));
    try {
      const r = await api<{ csrf_token: string }>("/api/auth/password", { method: "POST", body: { current_password: cur, new_password: n1 } });
      setCsrf(r.csrf_token);
      setCur(""); setN1(""); setN2("");
      toast(t("settings.pw.changed"));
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
    <Card title={t("settings.pw.title")}>
      <p className="small">{t("login.username")}: <b>{username}</b> · {t("settings.pw.cookie")}: <code>{cookieMode ?? "auto"}</code></p>
      <form className="form" onSubmit={submit}>
        <label className="field"><span className="field-label">{t("settings.pw.current")}</span><input type="password" value={cur} onChange={(e) => setCur(e.target.value)} autoComplete="current-password" required /></label>
        <label className="field"><span className="field-label">{t("settings.pw.new")}</span><input type="password" value={n1} onChange={(e) => setN1(e.target.value)} autoComplete="new-password" required /></label>
        <label className="field"><span className="field-label">{t("settings.pw.repeat")}</span><input type="password" value={n2} onChange={(e) => setN2(e.target.value)} autoComplete="new-password" required /></label>
        <ErrorBox error={error} />
        <div className="actions"><button className="btn" type="submit">{t("settings.pw.change")}</button><button className="btn btn-ghost" type="button" onClick={logoutAll}>{t("settings.pw.logoutAll")}</button></div>
      </form>
    </Card>
  );
}

// ---- Editores específicos -------------------------------------------------

const SECRET_MASK = "••••••••";
const DAY_IDX = [0, 1, 2, 3, 4, 5, 6];
const dayShort = (i: number) => tDyn("settings.dayShort", String(i));
const dayName = (i: number) => tDyn("settings.day", String(i));

interface Window { days: number[]; start: string; end: string }
interface Schedule { enabled: boolean; windows: Window[] }
interface LanguageRule { type: "artist" | "folder"; value: string; language: string }

function ScheduleEditor({ value, onChange }: { value: Schedule | undefined; onChange: (v: Schedule) => void }) {
  const sched: Schedule = value ?? { enabled: false, windows: [] };
  const setWin = (i: number, w: Partial<Window>) => onChange({ ...sched, windows: sched.windows.map((x, j) => (j === i ? { ...x, ...w } : x)) });
  return (
    <div className="schedule">
      <label className="check"><input type="checkbox" checked={sched.enabled} onChange={(e) => onChange({ ...sched, enabled: e.target.checked, windows: sched.windows.length ? sched.windows : [{ days: [0, 1, 2, 3, 4, 5, 6], start: "01:00", end: "08:00" }] })} /> {t("settings.sch.limit")}</label>
      {sched.enabled && (
        <>
          {sched.windows.map((w, i) => (
            <div key={i} className="schedule-row">
              <div className="days" role="group" aria-label={t("settings.sch.days")}>
                {DAY_IDX.map((di) => (
                  <button key={di} type="button" title={dayName(di)} aria-pressed={w.days.includes(di)} className={`day ${w.days.includes(di) ? "on" : ""}`}
                    onClick={() => setWin(i, { days: w.days.includes(di) ? w.days.filter((x) => x !== di) : [...w.days, di].sort() })}>{dayShort(di)}</button>
                ))}
              </div>
              <input type="time" value={w.start} onChange={(e) => setWin(i, { start: e.target.value })} aria-label={t("settings.sch.from")} />
              <span className="muted small">{t("settings.sch.to")}</span>
              <input type="time" value={w.end} onChange={(e) => setWin(i, { end: e.target.value })} aria-label={t("settings.sch.until")} />
              {w.end <= w.start && <span className="small muted">{w.end === w.start ? t("settings.sch.allDay") : t("settings.sch.nextDay")}</span>}
              <button type="button" className="btn btn-icon" title={t("settings.sch.remove")} onClick={() => onChange({ ...sched, windows: sched.windows.filter((_, j) => j !== i) })}>✕</button>
            </div>
          ))}
          {sched.windows.length < 14 && <button type="button" className="btn btn-ghost btn-sm" onClick={() => onChange({ ...sched, windows: [...sched.windows, { days: [5, 6], start: "10:00", end: "18:00" }] })}>＋ {t("settings.sch.add")}</button>}
        </>
      )}
    </div>
  );
}

function RulesEditor({ value, onChange }: { value: LanguageRule[]; onChange: (v: LanguageRule[]) => void }) {
  const set = (i: number, r: Partial<LanguageRule>) => onChange(value.map((x, j) => (j === i ? { ...x, ...r } : x)));
  return (
    <div className="rules">
      {value.length === 0 && <p className="small muted">{t("settings.rules.none")}</p>}
      {value.map((r, i) => (
        <div key={i} className="rule-row">
          <select value={r.type} onChange={(e) => set(i, { type: e.target.value as LanguageRule["type"] })} aria-label={t("settings.rules.type")}>
            <option value="artist">{t("library.artist")}</option>
            <option value="folder">{t("settings.rules.folder")}</option>
          </select>
          <input value={r.value} placeholder={r.type === "artist" ? t("settings.rules.artistPh") : t("settings.rules.folderPh")} onChange={(e) => set(i, { value: e.target.value })} aria-label={t("settings.rules.target")} />
          <input className="lang" value={r.language} placeholder="es" maxLength={3} onChange={(e) => set(i, { language: e.target.value.toLowerCase() })} aria-label={t("settings.card.language")} />
          <button type="button" className="btn btn-icon" title={t("settings.rules.remove")} onClick={() => onChange(value.filter((_, j) => j !== i))}>✕</button>
        </div>
      ))}
      <button type="button" className="btn btn-ghost btn-sm" onClick={() => onChange([...value, { type: "artist", value: "", language: "" }])}>＋ {t("settings.rules.add")}</button>
    </div>
  );
}

interface EmbedItem { id: number; track_id: number; status: string; message: string | null; path: string; title: string | null; artist: string | null }
interface EmbedOverview { enabled: boolean; counts: Record<string, number>; items: EmbedItem[] }

function EmbedPanel({ savedEnabled }: { savedEnabled: boolean }) {
  const { data, reload } = usePoll(() => api<EmbedOverview>("/api/embedded-lyrics"), 10000);
  const [busy, setBusy] = useState(false);
  const act = async (fn: () => Promise<string | void>) => {
    setBusy(true);
    try {
      const msg = await fn();
      if (msg) toast(msg);
      reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    } finally {
      setBusy(false);
    }
  };
  const c = data?.counts ?? {};
  const confirmN = c.needs_confirm ?? 0;
  const queueExisting = () => act(async () => {
    if (!confirm(t("settings.emb.queueExistingConfirm"))) return;
    const r = await api<{ queued: number }>("/api/embedded-lyrics/queue-existing", { method: "POST" });
    return t("settings.emb.queued", { n: fmtNum(r.queued) });
  });
  const confirmAll = () => act(async () => {
    if (!confirm(t("settings.emb.confirmAllConfirm", { n: confirmN }))) return;
    const r = await api<{ queued: number }>("/api/embedded-lyrics/confirm-all", { method: "POST" });
    return t("settings.emb.queued", { n: fmtNum(r.queued) });
  });
  const one = (it: EmbedItem) => act(async () => {
    if (it.status === "needs_confirm" && !confirm(t("library.emb.replaceConfirm"))) return;
    await api(`/api/tracks/${it.track_id}/embedded-lyrics`, { method: "POST", body: { action: it.status === "needs_confirm" ? "replace" : "write" } });
    return t("library.emb.queued");
  });
  return (
    <>
      <h3 className="h3">{t("settings.emb.howTitle")}</h3>
      <p className="small muted">{t("settings.emb.how")}</p>
      {!savedEnabled ? <p className="small muted">{t("settings.emb.off")}</p> : data && (
        <>
          <p className="small">{t("settings.emb.counts", { written: fmtNum(c.written ?? 0), pending: fmtNum(c.pending ?? 0), confirm: fmtNum(confirmN), error: fmtNum(c.error ?? 0), skipped: fmtNum(c.skipped ?? 0), restored: fmtNum(c.restored ?? 0) })}</p>
          <div className="actions">
            <button type="button" className="btn btn-sm" disabled={busy} onClick={queueExisting}>{t("settings.emb.queueExisting")}</button>
            {confirmN > 0 && <button type="button" className="btn btn-sm" disabled={busy} onClick={confirmAll}>{t("settings.emb.confirmAll", { n: fmtNum(confirmN) })}</button>}
          </div>
          {data.items.length > 0 && (
            <>
              <h3 className="h3">{t("settings.emb.pendingTitle")}</h3>
              <ul className="list small">
                {data.items.map((it) => (
                  <li key={it.id}>
                    <span className={`badge badge-emb-${it.status}`}>{tDyn("embedStatus", it.status)}</span>{" "}
                    <span className="mono">{it.path}</span>
                    {it.message && <div className="muted">{it.message}</div>}
                    <button type="button" className="btn btn-sm" disabled={busy} onClick={() => one(it)}>{it.status === "needs_confirm" ? t("settings.emb.replace") : t("settings.emb.retry")}</button>
                  </li>
                ))}
              </ul>
            </>
          )}
        </>
      )}
    </>
  );
}

// Lista separada por comas. Se edita como texto libre (para poder escribir la coma) y se
// guarda ya separada; el texto se normaliza al salir del campo.
function ListInput({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const joined = value.join(", ");
  const [text, setText] = useState(joined);
  const [focused, setFocused] = useState(false);
  const parse = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);
  useEffect(() => {
    if (!focused && text !== joined) setText(joined);
  }, [joined, focused]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <input
      value={focused ? text : joined}
      onFocus={() => { setText(joined); setFocused(true); }}
      onBlur={() => setFocused(false)}
      onChange={(e) => { setText(e.target.value); onChange(parse(e.target.value)); }}
    />
  );
}

async function copyText(text: string, input?: HTMLInputElement | null) {
  try {
    if (!navigator.clipboard) throw new Error("no clipboard");
    await navigator.clipboard.writeText(text);
  } catch {
    // Sin HTTPS el portapapeles no está disponible: se intenta con la selección.
    if (input) {
      input.select();
      if (!document.execCommand("copy")) return toast(t("settings.hook.copyFail"), "error");
    } else {
      return toast(t("settings.hook.copyFail"), "error");
    }
  }
  toast(t("settings.hook.copied"));
}

function ImportHookPanel({ savedEnabled }: { savedEnabled: boolean }) {
  const { data, reload } = usePoll(() => api<{ key: string; path: string }>("/api/hooks/import/key"), null);
  const [show, setShow] = useState(false);
  const url = data ? `${window.location.origin}${data.path}` : "";
  let urlInput: HTMLInputElement | null = null;
  let keyInput: HTMLInputElement | null = null;
  const regenerate = async () => {
    if (!confirm(t("settings.hook.confirmRegen"))) return;
    try {
      await api("/api/hooks/import/key", { method: "POST" });
      toast(t("settings.hook.regenerated"));
      reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };
  return (
    <>
      {!savedEnabled && <p className="small muted">{t("settings.hook.off")}</p>}
      <div className="form" style={{ marginTop: "0.75rem" }}>
        <label className="field">
          <span className="field-label">{t("settings.hook.url")}</span>
          <span className="input-row">
            <input readOnly className="mono" value={url} ref={(el) => { urlInput = el; }} onFocus={(e) => e.currentTarget.select()} />
            <button type="button" className="btn btn-sm" onClick={() => copyText(url, urlInput)}>{t("settings.hook.copy")}</button>
          </span>
          <span className="field-hint">{t("settings.hook.urlNote")}</span>
        </label>
        <label className="field">
          <span className="field-label">{t("settings.hook.key")}</span>
          <span className="input-row">
            <input readOnly className="mono" type={show ? "text" : "password"} value={data?.key ?? ""} ref={(el) => { keyInput = el; }} onFocus={(e) => e.currentTarget.select()} />
            <button type="button" className="btn btn-sm" onClick={() => setShow(!show)}>{show ? t("settings.hook.hide") : t("settings.hook.show")}</button>
            <button type="button" className="btn btn-sm" onClick={() => data && copyText(data.key, show ? keyInput : null)}>{t("settings.hook.copy")}</button>
          </span>
        </label>
      </div>
      <div className="actions"><button type="button" className="btn btn-sm btn-ghost" onClick={regenerate}>{t("settings.hook.regenerate")}</button></div>
      <h3 className="h3">{t("settings.hook.lidarrTitle")}</h3>
      <p className="small">{t("settings.hook.lidarr")}</p>
      <h3 className="h3">{t("settings.hook.otherTitle")}</h3>
      <p className="small">{tj("settings.hook.other", { json: <code>{'{"paths": ["/music/Artista/Disco"]}'}</code> })}</p>
    </>
  );
}

function MediaServerHelp({ values }: { values: Values }) {
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  if (values.media_server_type === "none") {
    return <p className="small muted">{t("settings.ms.intro")}</p>;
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
      <div className="actions"><button type="button" className="btn btn-sm" disabled={busy} onClick={test}>{busy ? t("settings.testing") : t("settings.ms.test")}</button></div>
      {result && <div className={`alert small ${result.ok ? "alert-ok" : "alert-error"}`}>{result.text}</div>}
      <p className="small muted">
        {t("settings.ms.note")}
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

const SOURCE_NAMES: Record<string, string> = { megalobiz: "Megalobiz", netease: "NetEase", musixmatch: "Musixmatch" };
const sourceInfo = (id: string) => ({
  label: SOURCE_NAMES[id] ?? id,
  text: tDyn("settings.src.text", id, ""),
  keyLabel: tDyn("settings.src.keyLabel", id, ""),
  keyHint: tDyn("settings.src.keyHint", id, ""),
});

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
      toast(t("settings.src.resumed"));
      status.reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), "error");
    }
  };
  return (
    <div className="sources">
      <p className="small muted">{t("settings.src.intro")}</p>
      {list.map((s, i) => {
        const info = sourceInfo(s.id);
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
              {st && <span className={`badge ${st.official ? "badge-synced" : "badge-review"}`}>{st.official ? t("settings.src.official") : t("settings.src.unofficial")}</span>}
              <span className="source-move">
                <button type="button" className="btn btn-sm" disabled={i === 0} onClick={() => move(i, -1)} aria-label={t("settings.src.up", { name: info.label })}>↑</button>
                <button type="button" className="btn btn-sm" disabled={i === list.length - 1} onClick={() => move(i, 1)} aria-label={t("settings.src.down", { name: info.label })}>↓</button>
              </span>
            </div>
            <p className="small muted">{info.text}</p>
            {keySetting && (
              <label className="field">
                <span className="field-label">{info.keyLabel}</span>
                <input type="password" autoComplete="new-password" value={String(values[keySetting] ?? "")} placeholder={t("settings.notSaved")}
                  onFocus={(e) => values[keySetting] === SECRET_MASK && e.currentTarget.select()}
                  onChange={(e) => setValues((v) => ({ ...v, [keySetting]: e.target.value }))} />
                {info.keyHint && <span className="field-hint">{info.keyHint} {t("settings.secretNote")}</span>}
              </label>
            )}
            {st?.paused && (
              <div className="alert alert-warn small">
                {t("settings.src.pausedUntil", { when: fmtWhen(st.paused_until), reason: st.paused })}{" "}
                <button type="button" className="btn-link" onClick={() => resume(s.id)}>{t("settings.src.resumeNow")}</button>
              </div>
            )}
            {st && Object.values(st.notes).map((n) => <p key={n} className="small muted">{t("settings.src.note", { note: n })}</p>)}
            {st && !st.paused && st.last_error && <p className="small muted">{t("settings.src.lastError", { error: st.last_error })}</p>}
            <div className="actions">
              <button type="button" className="btn btn-sm" disabled={busy === s.id || (st?.key_required && !values[keySetting ?? ""])} onClick={() => test(s)}>
                {busy === s.id ? t("settings.testing") : t("settings.test")}
              </button>
            </div>
            {res && <div className={`alert small ${res.ok ? "alert-ok" : "alert-error"}`}>{res.text}</div>}
          </div>
        );
      })}
      <p className="small muted">{t("settings.src.outro")}</p>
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
      toast(tn("settings.dup.repaired", r.repaired, { lines: r.removed_lines })
        + (r.unchanged ? ` · ${t("settings.dup.unchanged", { n: r.unchanged })}` : "") + (r.failed.length ? ` · ${t("settings.dup.failed", { n: r.failed.length })}` : ""),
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
    <Card title={t("settings.dup.title")} actions={<button className="btn btn-sm" disabled={busy} onClick={search}>{data ? t("review.action.lookup") : t("settings.dup.search")}</button>}>
      <p className="small muted">
        {tj("settings.dup.intro", { dir: <code>/data/backups/lrc/</code> })}
      </p>
      <ErrorBox error={error} />
      {data && (items.length === 0 ? <p className="small">{t("settings.dup.none", { n: data.checked })}</p> : (
        <>
          <p className="small">{t("settings.dup.found", { n: data.checked, found: items.length })}</p>
          <div className="table-wrap dup-table">
            <table className="table small">
              <thead><tr>
                <th><input type="checkbox" checked={all} aria-label={t("settings.dup.markAll")} onChange={() => setSelected(all ? new Set() : new Set(items.map((x) => x.track_id)))} /></th>
                <th>{t("settings.dup.file")}</th><th>{t("settings.dup.lines")}</th><th>{t("settings.dup.repeated")}</th><th>{t("library.source")}</th>
              </tr></thead>
              <tbody>
                {items.map((x) => (
                  <tr key={x.track_id}>
                    <td><input type="checkbox" checked={selected.has(x.track_id)} aria-label={t("settings.dup.mark", { name: x.lrc_path })} onChange={() => toggle(x.track_id)} /></td>
                    <td><div>{[x.artist, x.title].filter(Boolean).join(" — ") || t("settings.dup.noTags")}</div><div className="mono muted break">{x.lrc_path}</div></td>
                    <td>{x.lines}</td>
                    <td>{x.duplicates}</td>
                    <td>{x.from_review ? t("settings.dup.fromReview") : t("settings.dup.other")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="actions">
            <button className="btn btn-primary" disabled={busy || selected.size === 0} onClick={() => setAsk(true)}>{t("settings.dup.repairMarked", { n: selected.size })}</button>
          </div>
        </>
      ))}
      <Modal open={ask} title={t("settings.dup.confirmTitle")} onClose={() => !busy && setAsk(false)}
        footer={<>
          <button className="btn btn-ghost" disabled={busy} onClick={() => setAsk(false)}>{t("common.back")}</button>
          <button className="btn btn-primary" disabled={busy} onClick={repair}>{tn("settings.dup.repairN", selected.size)}</button>
        </>}>
        <p>{tj("settings.dup.confirmText", { n: <strong>{selected.size}</strong>, lines })}</p>
        <p className="small muted">{tj("settings.dup.confirmNote", { dir: <code>/data/backups/lrc/</code> })}</p>
      </Modal>
    </Card>
  );
}

interface PubItem { id: number; track_id: number; status: string; message: string | null; trigger: string; updated_at: string; published_at: string | null; artist: string | null; title: string | null }
const PUB_STATUSES = ["pending", "publishing", "published", "skipped", "error"];

function LrclibPublishPanel({ savedEnabled }: { savedEnabled: boolean }) {
  const { data, reload } = usePoll(() => api<{ enabled: boolean; counts: Record<string, number>; items: PubItem[] }>("/api/lrclib-publish"), 10000);
  const [busy, setBusy] = useState(false);
  const [ask, setAsk] = useState(false);

  const queueExisting = async () => {
    setBusy(true);
    try {
      const r = await api<{ queued: number; not_eligible: Record<string, number> }>("/api/lrclib-publish/queue-existing", { method: "POST" });
      const skipped = Object.entries(r.not_eligible).map(([k, n]) => `${n} ${k}`).join("; ");
      toast(tn("settings.pub.queued", r.queued) + (skipped ? ` · ${t("settings.pub.notEligible", { list: skipped })}` : ""));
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
        {t("settings.pub.intro")}
      </p>
      {savedEnabled && (
        <>
          <p className="small">
            {PUB_STATUSES.filter((k) => counts[k]).map((k) => `${tDyn("pubStatus", k)}: ${counts[k]}`).join(" · ") || t("settings.pub.nothing")}
          </p>
          <div className="actions">
            <button className="btn btn-sm" disabled={busy} onClick={() => setAsk(true)}>{t("settings.pub.existing")}…</button>
          </div>
          {items.length > 0 && (
            <div className="table-wrap dup-table">
              <table className="table small">
                <thead><tr><th>{t("history.track")}</th><th>{t("history.status")}</th><th>{t("settings.pub.when")}</th><th></th></tr></thead>
                <tbody>
                  {items.map((x) => (
                    <tr key={x.id}>
                      <td>{[x.artist, x.title].filter(Boolean).join(" — ") || `#${x.track_id}`}</td>
                      <td><span className={`badge badge-pub-${x.status}`}>{tDyn("pubStatus", x.status)}</span>{x.message && x.status !== "published" && <div className="muted">{x.message}</div>}</td>
                      <td>{fmtWhen(x.published_at ?? x.updated_at)}</td>
                      <td>{x.status === "pending" && <button className="btn btn-ghost btn-sm" onClick={() => remove(x.id)}>{t("library.remove")}</button>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
      {!savedEnabled && <p className="small">{t("settings.pub.enableFirst")}</p>}
      <Modal open={ask} title={t("settings.pub.existingTitle")} onClose={() => !busy && setAsk(false)}
        footer={<>
          <button className="btn btn-ghost" disabled={busy} onClick={() => setAsk(false)}>{t("common.back")}</button>
          <button className="btn btn-primary" disabled={busy} onClick={queueExisting}>{t("settings.pub.queue")}</button>
        </>}>
        <p>{t("settings.pub.existingText")}</p>
        <p className="small muted">{t("settings.pub.existingNote")}</p>
      </Modal>
    </div>
  );
}
