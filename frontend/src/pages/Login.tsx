import { useState, type FormEvent } from "react";
import { api, setCsrf } from "../api";
import { ErrorBox } from "../components/ui";
import { t } from "../i18n";
import { tj } from "../i18n/rich";

export default function Login({ setupRequired, onDone }: { setupRequired: boolean; onDone: () => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (setupRequired && password !== password2) {
      setError(t("login.mismatch"));
      return;
    }
    setBusy(true);
    try {
      const res = setupRequired
        ? await api<{ csrf_token: string }>("/api/auth/setup", { method: "POST", body: { setup_token: token, username, password } })
        : await api<{ csrf_token: string }>("/api/auth/login", { method: "POST", body: { username, password } });
      setCsrf(res.csrf_token);
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-page">
      <form className="login-card" onSubmit={submit}>
        <div className="brand brand-lg">
          <img src="/favicon.svg" alt="" width={40} height={40} />
          <span>Orquestarr</span>
        </div>
        {setupRequired ? (
          <>
            <h1>{t("login.setupTitle")}</h1>
            <p className="muted">
              {tj("login.setupHelp", { logs: <code>docker compose logs orquestarr</code>, file: <code>/data/config/setup.token</code> })}
            </p>
            <label>
              {t("login.setupToken")}
              <input value={token} onChange={(e) => setToken(e.target.value)} autoComplete="one-time-code" required />
            </label>
          </>
        ) : (
          <h1>{t("login.title")}</h1>
        )}
        <label>
          {t("login.username")}
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required autoFocus={!setupRequired} />
        </label>
        <label>
          {t("login.password")}
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete={setupRequired ? "new-password" : "current-password"} required />
        </label>
        {setupRequired && (
          <>
            <label>
              {t("login.repeatPassword")}
              <input type="password" value={password2} onChange={(e) => setPassword2(e.target.value)} autoComplete="new-password" required />
            </label>
            <p className="muted small">{t("login.passwordRules")}</p>
          </>
        )}
        <ErrorBox error={error} />
        <button className="btn btn-primary" disabled={busy} type="submit">
          {busy ? t("login.busy") : setupRequired ? t("login.createAdmin") : t("login.submit")}
        </button>
      </form>
    </div>
  );
}
