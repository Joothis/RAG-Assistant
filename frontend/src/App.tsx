import { useEffect, useState, useSyncExternalStore } from "react";

import { MOCK_MODE } from "./api";
import { AuthProvider } from "./auth/AuthProvider";
import { useAuth } from "./auth/useAuth";
import { RoleBadges } from "./components/Badges";
import { AdminPage } from "./pages/AdminPage";
import { ChatPage } from "./pages/ChatPage";
import { DocumentsPage } from "./pages/DocumentsPage";
import { LoginPage } from "./pages/LoginPage";

type Route = "chat" | "documents" | "admin";

function readRoute(): Route {
  const h = window.location.hash.replace(/^#\/?/, "");
  return h === "documents" || h === "admin" ? h : "chat";
}

function subscribeHash(cb: () => void): () => void {
  window.addEventListener("hashchange", cb);
  return () => {
    window.removeEventListener("hashchange", cb);
  };
}

type Theme = "light" | "dark" | null;

function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() => {
    const t = localStorage.getItem("rag.theme");
    return t === "light" || t === "dark" ? t : null;
  });
  useEffect(() => {
    if (theme) {
      document.documentElement.dataset.theme = theme;
      localStorage.setItem("rag.theme", theme);
    } else {
      delete document.documentElement.dataset.theme;
      localStorage.removeItem("rag.theme");
    }
  }, [theme]);
  const toggle = () => {
    setTheme((t) => {
      const dark = t ? t === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
      return dark ? "light" : "dark";
    });
  };
  return [theme, toggle];
}

function Shell() {
  const { me, loading, logout } = useAuth();
  const route = useSyncExternalStore(subscribeHash, readRoute);
  const [, toggleTheme] = useTheme();

  if (loading) {
    return (
      <p className="splash" role="status">
        Loading…
      </p>
    );
  }
  if (!me) return <LoginPage />;

  const isAdmin = me.roles.includes("admin");
  const page = route === "admin" && !isAdmin ? "chat" : route;
  const nav: { id: Route; label: string }[] = [
    { id: "chat", label: "Ask" },
    { id: "documents", label: "Documents" },
    ...(isAdmin ? [{ id: "admin" as const, label: "Admin" }] : []),
  ];

  return (
    <div className="app">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <header className="topbar">
        <a className="brand" href="#/chat">
          <span className="brand-mark small" aria-hidden="true">
            Z
          </span>
          <span className="brand-name">Ask Zentrova</span>
        </a>
        <nav className="nav" aria-label="Main">
          {nav.map((n) => (
            <a key={n.id} href={`#/${n.id}`} aria-current={page === n.id ? "page" : undefined}>
              {n.label}
            </a>
          ))}
        </nav>
        <div className="who">
          {MOCK_MODE && <span className="mock-flag">Mock data</span>}
          <span className="who-name" title={me.email}>
            {me.display_name}
          </span>
          <RoleBadges roles={me.roles} label={`Signed in with roles: ${me.roles.join(", ")}`} />
          <button type="button" className="icon-btn" onClick={toggleTheme} aria-label="Switch light or dark theme" title="Switch theme">
            ◐
          </button>
          <button type="button" className="btn ghost" onClick={logout}>
            Sign out
          </button>
        </div>
      </header>
      <div id="main-content" className="content">
        {page === "chat" && <ChatPage key={me.id} />}
        {page === "documents" && <DocumentsPage key={me.id} />}
        {page === "admin" && <AdminPage key={me.id} />}
      </div>
    </div>
  );
}

export function App() {
  return (
    <AuthProvider>
      <Shell />
    </AuthProvider>
  );
}
