import { useState, type SubmitEvent } from "react";

import { MOCK_MODE } from "../api";
import type { Role } from "../api/types";
import { useAuth } from "../auth/useAuth";
import { RoleBadges } from "../components/Badges";

const DEMO_USERS: { name: string; roles: Role[] }[] = [
  { name: "emma", roles: ["employee"] },
  { name: "henry", roles: ["employee", "hr"] },
  { name: "fiona", roles: ["employee", "finance"] },
  { name: "eli", roles: ["employee", "engineering"] },
  { name: "xavier", roles: ["employee", "executive"] },
  { name: "ada", roles: ["employee", "admin"] },
  { name: "morgan", roles: ["employee", "finance", "engineering"] },
];

// Local demo convenience only. Mock mode accepts any password.
const PREFILL = import.meta.env.VITE_DEMO_PASSWORD ?? (MOCK_MODE ? "mock" : "");

export function LoginPage() {
  const { login } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState(PREFILL);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function signIn(addr: string, pw: string) {
    setError(null);
    if (!addr || !pw) {
      setError(addr ? "Enter the password to sign in." : "Enter an email address to sign in.");
      return;
    }
    setBusy(true);
    try {
      await login(addr, pw);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Sign-in failed.");
      setBusy(false);
    }
  }

  function onSubmit(e: SubmitEvent) {
    e.preventDefault();
    void signIn(email.trim(), password);
  }

  function pick(name: string) {
    const addr = `${name}@corp.example`;
    setEmail(addr);
    if (password) void signIn(addr, password);
    else document.getElementById("password")?.focus();
  }

  return (
    <main className="login">
      <section className="login-intro">
        <p className="brand-mark" aria-hidden="true">
          Z
        </p>
        <h1>Ask Zentrova</h1>
        <p className="lede">
          Answers from company documents and spreadsheets, with sources. Each person sees only what their roles
          allow, so the same question can get a different answer for different people.
        </p>
        <ul className="login-points">
          <li>Every answer cites the passage or the sheet cells it came from.</li>
          <li>Access is checked inside retrieval, before the model sees any text.</li>
          <li>If nothing you may read answers the question, it says “I don't know”.</li>
        </ul>
      </section>

      <section className="login-card" aria-labelledby="signin-title">
        <h2 id="signin-title">Sign in</h2>
        {MOCK_MODE && <p className="mock-note">Mock mode: fixture data, no backend. Any password works.</p>}

        <fieldset className="demo-users">
          <legend>Demo people</legend>
          <div className="demo-grid">
            {DEMO_USERS.map((u) => (
              <button
                key={u.name}
                type="button"
                className="demo-user"
                aria-pressed={email === `${u.name}@corp.example`}
                onClick={() => {
                  pick(u.name);
                }}
                disabled={busy}
              >
                <span className="demo-name">{u.name}</span>
                <RoleBadges roles={u.roles} />
              </button>
            ))}
          </div>
          <p className="hint">
            {password ? "Pick a person to sign in as them." : "Pick a person, then enter the demo password."}
          </p>
        </fieldset>

        <form onSubmit={onSubmit} noValidate>
          <label htmlFor="email">Email</label>
          <input
            id="email"
            type="email"
            autoComplete="username"
            value={email}
            onChange={(e) => {
              setEmail(e.target.value);
            }}
            placeholder="name@corp.example"
          />
          <label htmlFor="password">Password</label>
          <input
            id="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => {
              setPassword(e.target.value);
            }}
          />
          {error && (
            <p className="form-error" role="alert">
              {error}
            </p>
          )}
          <button type="submit" className="btn primary" disabled={busy}>
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
      </section>
    </main>
  );
}
