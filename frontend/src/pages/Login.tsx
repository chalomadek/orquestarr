import { useState, type FormEvent } from "react";
import { api, setCsrf } from "../api";
import { ErrorBox } from "../components/ui";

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
      setError("Las contraseñas no coinciden");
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
            <h1>Configuración inicial</h1>
            <p className="muted">
              Cree la cuenta de administrador. El token de un solo uso aparece en los registros del contenedor
              (<code>docker compose logs orquestarr</code>) y en <code>/data/config/setup.token</code>.
            </p>
            <label>
              Token de configuración
              <input value={token} onChange={(e) => setToken(e.target.value)} autoComplete="one-time-code" required />
            </label>
          </>
        ) : (
          <h1>Iniciar sesión</h1>
        )}
        <label>
          Usuario
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required autoFocus={!setupRequired} />
        </label>
        <label>
          Contraseña
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete={setupRequired ? "new-password" : "current-password"} required />
        </label>
        {setupRequired && (
          <>
            <label>
              Repetir contraseña
              <input type="password" value={password2} onChange={(e) => setPassword2(e.target.value)} autoComplete="new-password" required />
            </label>
            <p className="muted small">Mínimo 10 caracteres; no debe contener el nombre de usuario.</p>
          </>
        )}
        <ErrorBox error={error} />
        <button className="btn btn-primary" disabled={busy} type="submit">
          {busy ? "Procesando…" : setupRequired ? "Crear administrador" : "Entrar"}
        </button>
      </form>
    </div>
  );
}
