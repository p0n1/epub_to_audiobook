import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { version } from "../package.json";
import { App } from "./App";
import { api } from "./api/client";
import { credentials, quote } from "./fixtures";
import {
  auth,
  click,
  failure,
  inspectBook,
  installGuide,
  json,
  selectOption,
  setupAppTest,
} from "./appTestHelpers";

beforeEach(setupAppTest);

async function openSettings(server: string | undefined, lang = "en") {
  localStorage.setItem("eta_lang", lang);
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.spyOn(api, "credentials").mockResolvedValue(credentials());
  vi.mocked(api.health).mockResolvedValue({
    status: "ok",
    api_version: 1,
    ui_built: true,
    ready: true,
    version: server,
  });
  render(<App />);
  await click(lang === "zh" ? "凭据设置" : "Settings");
  return within(screen.getByRole("dialog"));
}

it.each([
  [version, "v" + version],
  [undefined, "Unavailable"],
  ["source", "Source checkout"],
])("shows versions without a false mismatch for %s", async (server, label) => {
  const dialog = await openSettings(server);
  expect(dialog.getByText("Web version v" + version)).toBeVisible();
  expect(await dialog.findByText("Server version " + label)).toBeVisible();
  expect(dialog.queryByText(/versions differ/)).toBeNull();
  expect(api.health).toHaveBeenCalledTimes(1);
});

it.each(["en", "zh"])("explains a version mismatch in %s", async (lang) => {
  const dialog = await openSettings("0.0.1", lang);
  const label = lang === "zh" ? "服务端版本" : "Server version";
  const hint = lang === "zh" ? /刷新.*源码.*重新构建/ : /Refresh.*source.*rebuild/;
  expect(await dialog.findByText(label + " v0.0.1")).toBeVisible();
  expect(dialog.getByText(hint)).toBeVisible();
});

it("handles invalid and throttled login and rotates CSRF through logout", async () => {
  const loggedOut = { ...auth, authenticated: false, auth_required: true };
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(json(loggedOut))
    .mockResolvedValueOnce(failure(401, "Invalid token"))
    .mockResolvedValueOnce(failure(429, "Slow down"))
    .mockResolvedValueOnce(
      json({ ...auth, auth_required: true, csrf_token: "session" }),
    )
    .mockResolvedValueOnce(json(loggedOut));
  vi.stubGlobal("fetch", fetcher);
  render(<App />);
  for (const text of [
    /Invalid token/,
    /Too many attempts/,
    /Conversion studio/,
  ]) {
    fireEvent.change(await screen.findByLabelText("Access token"), {
      target: { value: "secret-token" },
    });
    await click("Sign in");
    await screen.findByText(text);
  }
  await click("Log out");
  await screen.findByLabelText("Access token");
  expect(fetcher.mock.calls[1][1].headers.get("X-ETA-CSRF")).toBe("bootstrap");
  expect(fetcher.mock.calls[4][1].headers.get("X-ETA-CSRF")).toBe("session");
  expect(JSON.stringify(localStorage)).not.toContain("secret-token");
});

it("returns to sign-in when health reports only public fields after expiry", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status")
    .mockResolvedValueOnce({ ...auth, auth_required: true })
    .mockResolvedValue({ ...auth, auth_required: true, authenticated: false });
  vi.mocked(api.health).mockResolvedValue({
    status: "ok",
    api_version: 1,
    ui_built: true,
  });
  render(<App />);
  await screen.findByLabelText("Access token");
  expect(screen.queryByText("← All jobs")).toBeNull();
});

it("rechecks the session after a protected request returns 401", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.mocked(api.detail).mockRestore();
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(json({ ...auth, auth_required: true }))
      .mockResolvedValueOnce(failure(401, "Authentication required"))
      .mockResolvedValueOnce(
        json({ ...auth, auth_required: true, authenticated: false }),
      ),
  );
  render(<App />);
  await screen.findByLabelText("Access token");
  expect(screen.queryByText("← All jobs")).toBeNull();
});

function checkMenu(labels: string[], selected: string) {
  const menu = within(screen.getByRole("menu"));
  expect(menu.getAllByRole("menuitemradio")).toHaveLength(labels.length);
  for (const name of labels) {
    const item = menu.getByRole("menuitemradio", {
      name,
      checked: name === selected,
    });
    expect(!!item.querySelector(".lucide-check")).toBe(name === selected);
  }
}

it("switches header menus and dismisses them with Escape or an outside press", async () => {
  vi.spyOn(api, "status").mockResolvedValue(auth);
  render(<App />);
  await screen.findByText("Conversion studio");
  const language = screen.getByRole("button", { name: "Interface language" });
  const theme = screen.getByRole("button", { name: "Theme: System" });
  fireEvent.click(language);
  expect(language).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(theme);
  expect(language).toHaveAttribute("aria-expanded", "false");
  checkMenu(["System", "Light", "Dark"], "System");
  fireEvent.click(language);
  expect(theme).toHaveAttribute("aria-expanded", "false");
  checkMenu(["English", "中文"], "English");
  const english = screen.getByRole("menuitemradio", { name: "English" });
  expect(english).toHaveFocus();
  fireEvent.keyDown(english, { key: "ArrowUp" });
  expect(screen.getByRole("menuitemradio", { name: "中文" })).toHaveFocus();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  expect(language).toHaveFocus();
  fireEvent.click(theme);
  fireEvent.pointerDown(document.body);
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
});

it("uses responsive branding and remembers language across remounts", async () => {
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.spyOn(navigator, "language", "get").mockReturnValue("zh-CN");
  const first = render(<App />);
  await screen.findByText("转换工作室");
  expect(screen.getByText("EPUB to Audiobook")).toBeInTheDocument();
  expect(screen.getByText("EtA")).toBeInTheDocument();
  expect(screen.getByTitle("网页版本")).toHaveTextContent("v" + version);
  expect(screen.getByTitle("主题：跟随系统")).toBeInTheDocument();
  await click("主题：跟随系统");
  checkMenu(["跟随系统", "浅色", "深色"], "跟随系统");
  await click("界面语言");
  checkMenu(["English", "中文"], "中文");
  selectOption("English");
  expect(document.documentElement.lang).toBe("en");
  expect(localStorage.getItem("eta_lang")).toBe("en");
  first.unmount();
  const second = render(<App />);
  await screen.findByText("Conversion studio");
  await click("Interface language");
  checkMenu(["English", "中文"], "English");
  selectOption("中文");
  second.unmount();
  render(<App />);
  await screen.findByText("转换工作室");
  expect(localStorage.getItem("eta_lang")).toBe("zh");
});

it("follows system changes and remembers each theme mode across remounts", async () => {
  vi.spyOn(api, "status").mockResolvedValue(auth);
  const media = Object.assign(new EventTarget(), { matches: false });
  const remove = vi.spyOn(media, "removeEventListener");
  const matchMedia = vi.fn(() => media);
  vi.stubGlobal("matchMedia", matchMedia);
  function changeSystem(matches: boolean) {
    act(() => {
      media.matches = matches;
      media.dispatchEvent(new Event("change"));
    });
  }
  function checkTheme(name: string, dark: boolean) {
    const button = screen.getByRole("button", { name });
    expect(button).toHaveAttribute("title", name);
    const icon =
      name === "Theme: System"
        ? "monitor"
        : name === "Theme: Light"
          ? "sun"
          : "moon";
    expect(button.querySelector(".lucide-" + icon)).toBeInTheDocument();
    expect(document.documentElement.classList.contains("dark")).toBe(dark);
    expect(document.querySelector(".app")?.classList.contains("dark")).toBe(
      dark,
    );
  }

  let app = render(<App />);
  await screen.findByText("Conversion studio");
  expect(matchMedia).toHaveBeenCalledWith("(prefers-color-scheme: dark)");
  checkTheme("Theme: System", false);
  changeSystem(true);
  checkTheme("Theme: System", true);

  for (const [current, next, dark] of [
    ["System", "Light", false],
    ["Light", "Dark", true],
    ["Dark", "System", false],
  ] as const) {
    await click("Theme: " + current);
    checkMenu(["System", "Light", "Dark"], current);
    selectOption(next);
    expect(localStorage.getItem("eta_theme")).toBe(next.toLowerCase());
    checkTheme("Theme: " + next, dark);
    app.unmount();
    expect(remove).toHaveBeenCalledWith("change", expect.any(Function));
    app = render(<App />);
    await screen.findByText("Conversion studio");
    checkTheme("Theme: " + next, dark);
    if (next === "Dark") {
      changeSystem(false);
      checkTheme("Theme: Dark", true);
    }
  }
  changeSystem(true);
  checkTheme("Theme: System", true);
});

it.each([
  [false, true, "ffmpeg"],
  [true, false, "ffprobe"],
  [false, false, "ffmpeg, ffprobe"],
] as const)("explains missing tools with ffmpeg=%s and ffprobe=%s", async (ffmpeg, ffprobe, names) => {
  inspectBook();
  vi.mocked(api.health).mockResolvedValue({ ...await api.health(), ffmpeg, ffprobe });
  render(<App />);
  expect(await screen.findByLabelText(/Drop an EPUB/)).toBeEnabled();
  const guide = await screen.findByRole("link", { name: /installation guide/i });
  expect(guide).toHaveAttribute("href", installGuide);
  const notice = guide.closest('[role="status"]');
  expect(notice).toHaveTextContent("Server could not find " + names + ".");
  expect(notice).toHaveTextContent(/upload and preview/i);
  expect(notice).toHaveTextContent("PATH");
  await click("Interface language");
  selectOption("中文");
  expect(notice).toHaveTextContent("服务器未找到 " + names);
  expect(notice).toHaveTextContent("上传和预览");
  expect(guide).toHaveTextContent("安装指南");
});

it.each(["create", "retry"])("explains audio tool 409 on %s even after healthy checks", async (kind) => {
  const retry = kind === "retry";
  history.replaceState(null, "", retry ? "/jobs/a" : "/books/b");
  inspectBook();
  vi.spyOn(api, "retryQuote").mockResolvedValue(quote);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({
    error: {
      code: "audio_tools_unavailable", message: "Unavailable", field: null,
      request_id: "a".repeat(24), retryable: false,
    },
  }, 409)));
  render(<App />);
  if (retry) await click("retry");
  fireEvent.click(await screen.findByLabelText(/I accept/));
  expect(screen.queryByRole("link", { name: /installation guide/i })).toBeNull();
  await click(retry ? "Start retry" : "Create audiobook");
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent(/server.*audio tools/i);
  expect(alert).not.toHaveTextContent(/connection|audio_tools_unavailable/);
  expect(within(alert).getByRole("link")).toHaveAttribute("href", installGuide);
  expect(sessionStorage.getItem("eta_pending_job")).toBeNull();
  await click("Interface language");
  selectOption("中文");
  expect(alert).toHaveTextContent(/服务器.*音频工具/);
  expect(alert).toHaveTextContent("安装指南");
});
