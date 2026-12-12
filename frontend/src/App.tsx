import { useCallback, useEffect, useState } from "react";
import { api, setCsrf, setUnauthorizedHandler } from "./api";
import { Toaster } from "./components/ui";
import Dashboard from "./pages/Dashboard";
import History from "./pages/History";
import Library from "./pages/Library";
import Login from "./pages/Login";
import Processing from "./pages/Processing";
import Review from "./pages/Review";
import Settings from "./pages/Settings";

const ROUTES = [
  { path: "dashboard", label: "Panel", icon: "◉" },
  { path: "library", label: "Biblioteca", icon: "♫" },
  { path: "processing", label: "Procesamiento", icon: "⚙" },
  { path: "review", label: "Revisión", icon: "✎" },
  { path: "history", label: "Historial", icon: "☰" },
  { path: "settings", label: "Configuración", icon: "⚑" },
] as const;

type Route = (typeof ROUTES)[number]["path"];

interface AuthStatus {
  setup_required: boolean;
  authenticated: boolean;
  username: string | null;
  csrf_token: string | null;
}

export function parseHash(): { route: Route; query: URLSearchParams } {
  const raw = window.location.hash.replace(/^#\/?/, "");
  const [path, qs] = raw.split("?");
  const route = (ROUTES.find((r) => r.path === path)?.path ?? "dashboard") as Route;
  return { route, query: new URLSearchParams(qs ?? "") };
}

export function navigate(route: Route, params?: Record<string, string | number>) {
  const qs = params ? "?" + new URLSearchParams(Object.entries(params).map(([k, v]) => [k, String(v)])).toString() : "";
  window.location.hash = `#/${route}${qs}`;
}

export default function App() {
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  const [loc, setLoc] = useState(parseHash());
  const [menuOpen, setMenuOpen] = useState(false);

  const refreshAuth = useCallback(async () => {
    try {
      const s = await api<AuthStatus>("/api/auth/status");
      setCsrf(s.csrf_token);
      setAuth(s);
    } catch {
      setAuth({ setup_required: false, authenticated: false, username: null, csrf_token: null });
    }
  }, []);

  useEffect(() => {
    refreshAuth();
    setUnauthorizedHandler(() => setAuth((a) => (a ? { ...a, authenticated: false } : a)));
    const onHash = () => {
      setLoc(parseHash());
      setMenuOpen(false);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [refreshAuth]);

  if (auth === null) return <div className="splash">Cargando Orquestarr…</div>;
  if (!auth.authenticated) {
    return (
      <>
        <Login setupRequired={auth.setup_required} onDone={refreshAuth} />
        <Toaster />
      </>
    );
  }

  const logout = async () => {
    try {
      await api("/api/auth/logout", { method: "POST" });
    } finally {
      setCsrf(null);
      refreshAuth();
    }
  };

  return (
    <div className="layout">
      <aside className={`sidebar ${menuOpen ? "open" : ""}`}>
        <div className="brand">
          <img src="/favicon.svg" alt="" width={28} height={28} />
          <span>Orquestarr</span>
          <button className="btn btn-ghost menu-toggle" aria-label="Menú" onClick={() => setMenuOpen((o) => !o)}>☰</button>
        </div>
        <nav>
          {ROUTES.map((r) => (
            <a key={r.path} href={`#/${r.path}`} className={loc.route === r.path ? "active" : ""}>
              <span className="nav-icon" aria-hidden>{r.icon}</span>
              {r.label}
            </a>
          ))}
        </nav>
        <div className="sidebar-footer">
          <span className="muted">{auth.username}</span>
          <button className="btn btn-ghost" onClick={logout}>Cerrar sesión</button>
        </div>
      </aside>
      <main className="content">
        {loc.route === "dashboard" && <Dashboard />}
        {loc.route === "library" && <Library query={loc.query} />}
        {loc.route === "processing" && <Processing />}
        {loc.route === "review" && <Review query={loc.query} />}
        {loc.route === "history" && <History />}
        {loc.route === "settings" && <Settings username={auth.username ?? ""} onPasswordChanged={refreshAuth} />}
      </main>
      <Toaster />
    </div>
  );
}
