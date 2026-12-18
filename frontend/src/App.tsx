import { useEffect, useRef, useState } from "react";
import {
  AudioLines,
  Check,
  type LucideIcon,
  Languages,
  Monitor,
  Moon,
  Sun,
  TriangleAlert,
  LogOut,
  Settings,
} from "lucide-react";
import { version as webVersion } from "../package.json";
import { api, message } from "./api/client";
import type { Auth } from "./api/types";
import { AudioToolsGuide, Link, useRequest } from "./shared";
import { CredentialsModal, type SetupProvider } from "./CredentialsModal";
import { SubmissionGuard } from "./Submission";
import { Studio } from "./Studio";
import { Jobs, JobDetail } from "./Jobs";
import { I18nProvider, type Lang, read, save, useI18n } from "./i18n";

type ThemeMode = "system" | "light" | "dark";

type MenuName = "language" | "theme";

const languages = [
  { value: "en", label: "English" },
  { value: "zh", label: "中文" },
] as const;

function IconMenu<T extends string>({
  label,
  icon: Icon,
  options,
  value,
  onSelect,
  name,
  activeMenu,
  setMenu,
}: {
  label: string;
  icon: LucideIcon;
  options: readonly { value: T; label: string; icon?: LucideIcon }[];
  value: T;
  onSelect: (value: T) => void;
  name: MenuName;
  activeMenu: MenuName | null;
  setMenu: (name: MenuName | null) => void;
}) {
  const open = activeMenu === name;
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    menu.current
      ?.querySelector<HTMLButtonElement>('[aria-checked="true"]')
      ?.focus();
    function dismiss(event: Event) {
      if (!root.current?.contains(event.target as Node)) setMenu(null);
    }
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setMenu(null);
        trigger.current?.focus();
      }
    }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
      document.removeEventListener("keydown", escape);
    };
  }, [open, setMenu]);

  return (
    <div className="icon-menu" ref={root}>
      <button
        ref={trigger}
        type="button"
        title={label}
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setMenu(open ? null : name)}
      >
        <Icon size={18} />
      </button>
      {open && (
        <div
          ref={menu}
          role="menu"
          aria-label={label}
          className="menu-pop"
          onKeyDown={(event) => {
            const items = Array.from(
              event.currentTarget.querySelectorAll("button"),
            );
            const index = items.indexOf(
              document.activeElement as HTMLButtonElement,
            );
            const count = items.length;
            const positions: Record<string, number> = {
              ArrowDown: (index + 1) % count,
              ArrowUp: (index + count - 1) % count,
              Home: 0,
              End: count - 1,
            };
            if (Object.hasOwn(positions, event.key)) {
              event.preventDefault();
              items[positions[event.key]].focus();
            }
          }}
        >
          {options.map(({ value: option, label, icon: ItemIcon }) => (
            <button
              type="button"
              key={option}
              role="menuitemradio"
              aria-checked={option === value}
              tabIndex={-1}
              onClick={() => {
                onSelect(option);
                setMenu(null);
                trigger.current?.focus();
              }}
            >
              {ItemIcon && <ItemIcon size={16} />}
              {label}
              {option === value && <Check size={15} />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export function App() {
  return (
    <I18nProvider>
      <Workspace />
    </I18nProvider>
  );
}
function Workspace() {
  const { lang, setLang, t, error } = useI18n();
  const [settings, openSettings] = useState<SetupProvider | null>();
  const [providersVersion, refreshProviders] = useState(0);
  const [path, setPath] = useState(location.pathname);
  const [, page, id] = path.split("/");
  const [auth, setAuth] = useState<Auth>();
  const [issue, warn] = useState("");
  const [busy, setBusy] = useState(false);
  const [menu, setMenu] = useState<MenuName | null>(null);
  const [theme, setTheme] = useState<ThemeMode>(() => {
    const pref = read("eta_theme");
    return pref === "light" || pref === "dark" ? pref : "system";
  });
  const [media] = useState(() =>
    window.matchMedia?.("(prefers-color-scheme: dark)"),
  );
  const [systemDark, setSystemDark] = useState(!!media?.matches);
  useEffect(() => {
    if (!media) return;
    const sync = () => setSystemDark(media.matches);
    media.addEventListener("change", sync);
    sync();
    return () => media.removeEventListener("change", sync);
  }, [media]);
  const isDark = theme === "dark" || (theme === "system" && systemDark);
  useEffect(() => {
    document.documentElement.classList.toggle("dark", isDark);
  }, [isDark]);
  const themes = [
    { value: "system", icon: Monitor, label: t("System", "跟随系统") },
    { value: "light", icon: Sun, label: t("Light", "浅色") },
    { value: "dark", icon: Moon, label: t("Dark", "深色") },
  ] as const;
  const activeTheme = themes.find((item) => item.value === theme)!;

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
      : "";
  return (
    <div className={isDark ? "app dark" : "app"}>
      <header>
        <div className="bar">
          <strong className="brand">
            <AudioLines size={24} />
            <span className="hidden sm:inline">EPUB to Audiobook</span>
            <span className="sm:hidden">EtA</span>
            <span
              className="hidden md:inline text-xs font-medium tracking-normal text-[var(--muted)]"
              title={t("Web version", "网页版本")}
            >
              v{webVersion}
            </span>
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
            <IconMenu<Lang>
              label={t("Interface language", "界面语言")}
              icon={Languages}
              options={languages}
              value={lang}
              onSelect={setLang}
              name="language"
              activeMenu={menu}
              setMenu={setMenu}
            />
            <IconMenu<ThemeMode>
              label={t("Theme: ", "主题：") + activeTheme.label}
              icon={activeTheme.icon}
              options={themes}
              value={theme}
              name="theme"
              activeMenu={menu}
              setMenu={setMenu}
              onSelect={(next) => {
                save("eta_theme", next);
                setTheme(next);
              }}
            />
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
        ) : (
          <SubmissionGuard>
            {missing.length > 0 && (
              <div role="status" className="partial audio-warning">
                <TriangleAlert size={17} aria-hidden="true" />
                <p>
                  <strong>
                    {t("Server could not find ", "服务器未找到 ")}
                    {missing.join(", ")}{t(".", "。")}
                  </strong>{" "}
                  {t(
                    "Some conversions may fail. You can still upload and preview books. Install FFmpeg on the server, check its PATH and restart the service.",
                    "部分转换可能失败，仍可上传和预览书籍。请在服务器上安装 FFmpeg，检查 PATH 并重启服务。",
                  )}{" "}
                  <AudioToolsGuide />
                </p>
              </div>
            )}
            {page === "jobs" ? (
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
          </SubmissionGuard>
        )}
      </main>
      {signed && settings !== undefined && (
        <CredentialsModal
          initialProvider={settings ?? undefined}
          serverVersion={h?.version}
          onClose={() => openSettings(undefined)}
          onUpdated={() => refreshProviders((n) => n + 1)}
        />
      )}
    </div>
  );
}
