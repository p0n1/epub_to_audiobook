import { useEffect, useState } from "react";
import { AudioLines, Moon, Sun } from "lucide-react";
import { api, ApiError, message } from "./api/client";
import type { Auth } from "./api/types";
import { Link, useHealth } from "./shared";
import { Studio } from "./Studio";
import { Jobs, JobDetail } from "./Jobs";

function Workspace({ logout }: { logout?: () => void }) {
  const [path, setPath] = useState(location.pathname);
  const health = useHealth();
  useEffect(() => {
    const update = () => setPath(location.pathname);
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  const [, page, id] = path.split("/");
  const h = health.data;
  useEffect(() => {
    // Health remains public, but only authenticated responses include readiness.
    if (h && h.ready === undefined)
      window.dispatchEvent(new Event("session-expired"));
  }, [h]);
  return (
    <>
      <nav>
        <Link to="/">Studio</Link>
        <Link to="/jobs">
          Jobs{" "}
          <span className="badge">{(h?.active ?? 0) + (h?.queued ?? 0)}</span>
        </Link>
        {logout && <button onClick={logout}>Log out</button>}
      </nav>
      <div className="row health">
        {health.error || h?.ready === false
          ? "Server unavailable"
          : h &&
            (["ffmpeg", "ffprobe", "opencc"] as const).map((k) => (
              <span className={h[k] ? "" : "warning"} key={k}>
                {h[k] ? "✓" : "⚠"} {k}
                {h[k] ? "" : " missing"}
              </span>
            ))}
      </div>
      {page === "jobs" ? (
        id ? (
          <JobDetail key={id} id={id} />
        ) : (
          <Jobs />
        )
      ) : (
        <Studio id={id} opencc={h?.opencc} />
      )}
    </>
  );
}
export function App() {
  const [auth, setAuth] = useState<Auth>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [dark, toggle] = useState(
    () => window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false,
  );
  async function authenticate(action: () => Promise<Auth>) {
    setBusy(true);
    setError("");
    try {
      setAuth(await action());
    } catch (e) {
      setError(
        e instanceof ApiError && e.status === 429
          ? "Too many attempts. Wait a minute and try again."
          : message(e),
      );
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    function bootstrap() {
      setAuth(undefined);
      void authenticate(api.status);
    }
    bootstrap();
    window.addEventListener("session-expired", bootstrap);
    return () => window.removeEventListener("session-expired", bootstrap);
  }, []);
  return (
    <div className={dark ? "app dark" : "app"}>
      <main>
        <header>
          <strong className="row">
            <AudioLines size={28} />
            Folio
          </strong>
          <button aria-label="Toggle theme" onClick={() => toggle(!dark)}>
            {dark ? <Sun /> : <Moon />}
          </button>
        </header>
        {error && <p role="alert">{error}</p>}
        {!auth ? (
          busy ? (
            <p>Connecting…</p>
          ) : (
            <button onClick={() => authenticate(api.status)}>Reconnect</button>
          )
        ) : auth.auth_required && !auth.authenticated ? (
          <form
            className="panel stack max-w-md mx-auto mt-16"
            onSubmit={(e) => {
              e.preventDefault();
              const token = String(new FormData(e.currentTarget).get("token"));
              e.currentTarget.reset();
              void authenticate(() => api.login(token));
            }}
          >
            <h1>Sign in</h1>
            <label>
              Access token
              <input
                type="password"
                name="token"
                required
                autoComplete="off"
                maxLength={4096}
              />
            </label>
            <button className="primary" disabled={busy}>
              Sign in
            </button>
          </form>
        ) : (
          <Workspace
            logout={
              auth.auth_required ? () => authenticate(api.logout) : undefined
            }
          />
        )}
      </main>
    </div>
  );
}
