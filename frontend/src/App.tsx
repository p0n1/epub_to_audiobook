import { useEffect, useState } from "react";
import {
  AudioLines,
  Moon,
  Sun,
  TriangleAlert,
  LogOut,
  Settings,
} from "lucide-react";
import { api, message } from "./api/client";
import type { Auth } from "./api/types";
import { Link, useRequest } from "./shared";
import { CredentialsModal, type SetupProvider } from "./CredentialsModal";
import { Studio } from "./Studio";
import { Jobs, JobDetail } from "./Jobs";
import { I18nProvider, read, save, useI18n } from "./i18n";

export function App() {
  return (
    <I18nProvider>
      <Workspace />
    </I18nProvider>
  );
}
function Workspace() {
  const { lang, toggle, t, error } = useI18n();
  const [settings, openSettings] = useState<SetupProvider | null>();
  const [providersVersion, refreshProviders] = useState(0);
  const [path, setPath] = useState(location.pathname);
  const [, page, id] = path.split("/");
  const [auth, setAuth] = useState<Auth>();
  const [issue, warn] = useState("");
  const [busy, setBusy] = useState(false);
  const [dark, setDark] = useState(() => {
    const pref = read("eta_theme");
    return (
      pref === "dark" ||
      (pref !== "light" &&
        !!window.matchMedia?.("(prefers-color-scheme: dark)").matches)
    );
  });
  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
  }, [dark]);
  async function authenticate(action: () => Promise<Auth>) {
    setBusy(true);
    warn("");
    try {
      setAuth(await action());
    } catch (e) {
      warn(message(e));
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    function bootstrap() {
      openSettings(undefined);
      setAuth(undefined);
      void authenticate(api.status);
    }
    function update() {
      setPath(location.pathname);
    }
    bootstrap();
    window.addEventListener("session-expired", bootstrap);
    window.addEventListener("popstate", update);
    return () => {
      window.removeEventListener("session-expired", bootstrap);
      window.removeEventListener("popstate", update);
    };
  }, []);
  const signed = auth && (!auth.auth_required || auth.authenticated);
  const health = useRequest(signed ? "health" : "", api.health, 0, 10000);
  const h = health.data;
  useEffect(() => {
    if (h && h.ready === undefined)
      window.dispatchEvent(new Event("session-expired"));
  }, [h]);
  const missing = (["ffmpeg", "ffprobe"] as const).filter(
    (k) => h?.[k] === false,
  );
  const warning =
    health.error || h?.ready === false
      ? t("Server unavailable", "服务器不可用")
      : missing.length
        ? t("Missing ", "缺少 ") + missing.join(", ")
        : "";
  return (
    <div className={dark ? "app dark" : "app"}>
      <header>
        <div className="bar">
          <strong className="brand">
            <AudioLines size={24} />
            <span className="hidden sm:inline">EPUB to Audiobook</span>
            <span className="sm:hidden">EtA</span>
          </strong>
          {signed && (
            <nav className={page === "jobs" ? "jobs-tab" : "studio-tab"}>
              <Link to="/">{t("Studio", "工作室")}</Link>
              <Link to="/jobs">
                {t("Jobs", "任务")}{" "}
                <span className="badge">
                  {(h?.active ?? 0) + (h?.queued ?? 0)}
                </span>
              </Link>
            </nav>
          )}
          <div className="tools">
            {warning && (
              <span
                className="badge partial row"
                title={warning}
                aria-label={warning}
              >
                <TriangleAlert size={15} />
                <span className="hidden lg:inline">{warning}</span>
              </span>
            )}
            {signed && (
              <button
                aria-label={t("Settings", "凭据设置")}
                title={t("Settings", "凭据设置")}
                aria-haspopup="dialog"
                onClick={() => openSettings(null)}
              >
                <Settings size={18} />
              </button>
            )}
            <button onClick={toggle}>{lang === "en" ? "中文" : "EN"}</button>
            <button
              aria-label={t("Toggle theme", "切换主题")}
              title={dark ? t("Light", "浅色") : t("Dark", "深色")}
              onClick={() => {
                save("eta_theme", dark ? "light" : "dark");
                setDark(!dark);
              }}
            >
              {dark ? <Sun size={18} /> : <Moon size={18} />}
            </button>
            {signed && auth.auth_required && (
              <button
                disabled={busy}
                aria-label={t("Log out", "退出登录")}
                onClick={() => authenticate(api.logout)}
              >
                <LogOut size={16} />
                <span className="hidden md:inline">
                  {t("Log out", "退出登录")}
                </span>
              </button>
            )}
          </div>
        </div>
      </header>
      <main>
        {issue && <p role="alert">{error(issue)}</p>}
        {!auth ? (
          busy ? (
            <p>{t("Connecting…", "连接中…")}</p>
          ) : (
            <button onClick={() => authenticate(api.status)}>
              {t("Reconnect", "重新连接")}
            </button>
          )
        ) : !signed ? (
          <form
            className="panel stack max-w-md mx-auto mt-16"
            onSubmit={(e) => {
              e.preventDefault();
              const token = String(new FormData(e.currentTarget).get("token"));
              e.currentTarget.reset();
              void authenticate(() => api.login(token));
            }}
          >
            <h1>{t("Sign in", "登录")}</h1>
            <label>
              {t("Access token", "访问令牌")}
              <input
                type="password"
                name="token"
                required
                autoComplete="off"
                maxLength={4096}
              />
            </label>
            <button className="primary" disabled={busy}>
              {t("Sign in", "登录")}
            </button>
          </form>
        ) : page === "jobs" ? (
          id ? (
            <JobDetail key={id} id={id} />
          ) : (
            <Jobs />
          )
        ) : (
          <Studio
            id={id}
            opencc={h?.opencc}
            providersVersion={providersVersion}
            configure={openSettings}
          />
        )}
      </main>
      {signed && settings !== undefined && (
        <CredentialsModal
          initialProvider={settings ?? undefined}
          onClose={() => openSettings(undefined)}
          onUpdated={() => refreshProviders((n) => n + 1)}
        />
      )}
    </div>
  );
}
