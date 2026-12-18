import { useCallback, useEffect, useRef, useState } from "react";
import { api, setCsrf, setUnauthorizedHandler } from "./api";
import { Toaster } from "./components/ui";
import Dashboard from "./pages/Dashboard";
import History from "./pages/History";
import Library from "./pages/Library";
import Login from "./pages/Login";
import Processing from "./pages/Processing";
import Review from "./pages/Review";
import Settings from "./pages/Settings";
import { resolveLang, setLang, t } from "./i18n";

const ROUTES = [
  { path: "dashboard", label: "nav.dashboard", icon: "◉" },
  { path: "library", label: "nav.library", icon: "♫" },
  { path: "processing", label: "nav.processing", icon: "⚙" },
  { path: "review", label: "nav.review", icon: "✎" },
  { path: "history", label: "nav.history", icon: "☰" },
  { path: "settings", label: "nav.settings", icon: "⚑" },
] as const;

type Route = (typeof ROUTES)[number]["path"];

interface AuthStatus {
  setup_required: boolean;
  authenticated: boolean;
  username: string | null;
  csrf_token: string | null;
  ui_language?: string;
}

export function parseHash(): { route: Route; sub: string; query: URLSearchParams } {
  const raw = window.location.hash.replace(/^#\/?/, "");
  const [path, qs] = raw.split("?");
  const [first, ...rest] = path.split("/");
  const route = (ROUTES.find((r) => r.path === first)?.path ?? "dashboard") as Route;
  return { route, sub: rest.join("/"), query: new URLSearchParams(qs ?? "") };
}

// Una página con cambios sin guardar puede impedir la navegación (p. ej. Configuración).
type NavGuard = (next: ReturnType<typeof parseHash>) => boolean;
let navGuard: NavGuard | null = null;
export function setNavGuard(fn: NavGuard | null) {
  navGuard = fn;
}

export function navigate(route: Route, params?: Record<string, string | number>) {
  const qs = params ? "?" + new URLSearchParams(Object.entries(params).map(([k, v]) => [k, String(v)])).toString() : "";
  window.location.hash = `#/${route}${qs}`;
}

export default function App() {
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  const [loc, setLoc] = useState(parseHash());
  const [menuOpen, setMenuOpen] = useState(false);
  const lastHash = useRef(window.location.hash);

  const refreshAuth = useCallback(async () => {
    try {
      const s = await api<AuthStatus>("/api/auth/status");
      setLang(resolveLang(s.ui_language));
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
      if (window.location.hash === lastHash.current) return;
      const next = parseHash();
      if (navGuard && !navGuard(next)) {
        window.location.hash = lastHash.current; // vuelve atrás; el evento siguiente se ignora arriba
        return;
      }
      lastHash.current = window.location.hash;
      setLoc(next);
      setMenuOpen(false);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [refreshAuth]);

  if (auth === null) return <div className="splash">{t("app.loading")}</div>;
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
          <button className="btn btn-ghost menu-toggle" aria-label={t("app.menu")} onClick={() => setMenuOpen((o) => !o)}>☰</button>
        </div>
        <nav>
          {ROUTES.map((r) => (
            <a key={r.path} href={`#/${r.path}`} className={loc.route === r.path ? "active" : ""}>
              <span className="nav-icon" aria-hidden>{r.icon}</span>
              {t(r.label)}
            </a>
          ))}
        </nav>
        <div className="sidebar-footer">
          <span className="muted">{auth.username}</span>
          <button className="btn btn-ghost" onClick={logout}>{t("app.logout")}</button>
        </div>
      </aside>
      <main className="content">
        {loc.route === "dashboard" && <Dashboard />}
        {loc.route === "library" && <Library query={loc.query} />}
        {loc.route === "processing" && <Processing />}
        {loc.route === "review" && <Review query={loc.query} />}
        {loc.route === "history" && <History />}
        {loc.route === "settings" && <Settings section={loc.sub} username={auth.username ?? ""} onPasswordChanged={refreshAuth} />}
      </main>
      <Toaster />
    </div>
  );
}
