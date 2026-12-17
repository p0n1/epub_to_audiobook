import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { Jobs } from "./Jobs";
import { App } from "./App";
import { api, intent } from "./api/client";
import { credentials, field, job, provider, quote } from "./fixtures";

const auth = {
  authenticated: true,
  auth_required: false,
  csrf_token: "bootstrap",
};
const book = {
  book_id: "b",
  book_title: "Book",
  book_author: "Author",
  size_bytes: 1024,
  sha256: "",
  cover_url: null,
};
const chapters = [1, 2, 3].map((idx) => ({
  idx,
  title: "Title " + idx,
  text_preview: "<b>unsafe</b>",
  char_count: 40,
}));
const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status });
const failure = (status: number, message: string) =>
  json(
    {
      error: {
        code:
          status === 429
            ? "login_throttled"
            : status === 401
              ? "invalid_token"
              : "upload_busy",
        message,
        field: null,
        retryable: status === 503,
        request_id: "1".repeat(24),
      },
    },
    status,
  );
const click = async (name: string) =>
  fireEvent.click(await screen.findByRole("button", { name }));
beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  vi.spyOn(api, "books").mockResolvedValue([]);
  history.replaceState(null, "", "/");
  vi.spyOn(api, "health").mockResolvedValue({
    status: "ok",
    api_version: 1,
    ui_built: true,
    ready: true,
    opencc: true,
    ffmpeg: true,
    ffprobe: true,
  });
  vi.spyOn(api, "providers").mockResolvedValue({
    providers: [provider],
    version: 1,
  });
  vi.spyOn(api, "detail").mockResolvedValue(job);
  vi.spyOn(api, "jobs").mockResolvedValue([job]);
});
it("uploads, re-inspects, quotes disjoint chapters and reuses a key only on transient retry", async () => {
  const creates: RequestInit[] = [];
  let inspections = 0;
  const requests = vi.fn(async (path: string, init: RequestInit) => {
    expect(init.credentials).toBe("same-origin");
    if (path === "/api/auth/status") return json(auth);
    expect(new Headers(init.headers).get("X-ETA-CSRF")).toBe("bootstrap");
    if (path === "/api/books") {
      expect((init.body as FormData).get("file")).toBeInstanceOf(File);
      return json(book, 201);
    }
    if (path.endsWith("/inspect"))
      return json({
        ...book,
        ...quote,
        inspection_id: "i" + ++inspections,
        chapters,
        total_chapters: 3,
      });
    if (path.endsWith("/quote")) return json(quote);
    if (path === "/api/jobs") {
      creates.push(init);
      return creates.length === 1 ? failure(503, "Busy") : json(job, 202);
    }
    throw Error(path);
  });
  vi.stubGlobal("fetch", requests);
  render(<App />);
  const picker = await screen.findByLabelText(/Drop an EPUB/);
  fireEvent.change(picker, {
    target: { files: [new File(["epub"], "test.epub")] },
  });
  fireEvent.click(await screen.findByLabelText("2"));
  expect(location.pathname).toBe("/books/b");
  expect(screen.getAllByText("<b>unsafe</b>")).toHaveLength(3);
  const button = await screen.findByRole("button", {
    name: "Create audiobook",
  });
  expect(button).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/I accept/));
  expect(button).toBeEnabled();
  fireEvent.click(screen.getByText("Text & pronunciation"));
  fireEvent.change(screen.getByLabelText(/Footnotes/), {
    target: { value: "inline" },
  });
  expect(screen.queryByText("Create audiobook")).toBeNull();
  expect(screen.getByText(/Updating inspection/)).toBeInTheDocument();
  const updated = await screen.findByRole("button", {
    name: "Create audiobook",
  });
  expect(updated).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/I accept/));
  fireEvent.click(updated);
  fireEvent.click(updated);
  await screen.findByText(/Server busy/);
  expect(creates).toHaveLength(1);
  await click("Create audiobook");
  await screen.findByText("← All jobs");
  expect(location.pathname).toBe("/jobs/a");
  const keys = creates.map((c) =>
    new Headers(c.headers).get("Idempotency-Key"),
  );
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
  expect(JSON.parse(String(creates[0].body))).toMatchObject({
    chapter_indices: [1, 3],
    quote_fingerprint: quote.quote_fingerprint,
    inspection_id: "i2",
    parse: { footnote_mode: "inline" },
    acknowledge_cost: true,
  });
});
it("rotates the UUID after a successful submission", async () => {
  const send = vi.fn(async (_key: string) => job);
  const submit = intent();
  await submit(send);
  await submit(send);
  expect(send.mock.calls[0][0]).not.toEqual(send.mock.calls[1][0]);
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
it("binds same-origin audio, escapes chapter titles and confirms paid failed-only retry", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  const estimate = {
    ...quote,
    cost_estimate: {
      ...quote.cost_estimate,
      kind: "estimated" as const,
      amount: 0.12,
    },
  };
  const price = vi.spyOn(api, "retryQuote").mockResolvedValue(estimate);
  const retry = vi
    .spyOn(api, "retry")
    .mockResolvedValue({ ...job, job_id: "child" });
  render(<App />);
  await screen.findByText(/1 · <img src=x>/);
  expect(document.querySelector("img")).toBeNull();
  expect(document.querySelector("audio")).toHaveAttribute(
    "src",
    "/api/jobs/a/artifacts/first",
  );
  expect(screen.getAllByLabelText("Download one.wav")[0]).toHaveAttribute(
    "href",
    "/api/jobs/a/artifacts/first?download=1",
  );
  await click("retry");
  await screen.findByText(/estimated/);
  expect(price).toHaveBeenCalledWith(
    "a",
    { chapter_indices: null },
    expect.any(AbortSignal),
  );
  expect(screen.getByText(/2 billable chapters/)).toBeInTheDocument();
  price.mockResolvedValue({ ...estimate, billable_count: 1 });
  await click("Failed only");
  await screen.findByText(/1 billable chapter ·/);
  expect(
    await screen.findByRole("button", { name: "Start retry" }),
  ).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/I accept/));
  await click("Start retry");
  await waitFor(() => expect(location.pathname).toBe("/jobs/child"));
  expect(retry).toHaveBeenCalledWith(
    "a",
    { chapter_indices: [2], acknowledge_cost: true, quote_fingerprint: quote.quote_fingerprint },
    expect.any(String),
  );
});
it("cancels active jobs and handles a file deletion conflict", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValueOnce({
    ...job,
    status: "running",
    allowed_actions: ["cancel"],
  });
  const cancel = vi.spyOn(api, "cancel").mockResolvedValue(job);
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(
      json({ error: { code: "output_shared", message: "Conflict" } }, 409),
    )
    .mockResolvedValueOnce(new Response(null, { status: 204 }));
  vi.stubGlobal("fetch", fetcher);
  const view = render(<App />);
  await click("cancel");
  expect(cancel).toHaveBeenCalledWith("a");
  view.unmount();
  render(<App />);
  await click("delete");
  fireEvent.click(screen.getByLabelText(/permanently delete/));
  await click("Permanently delete record and files");
  await screen.findByText(/Files are shared/);
  expect(fetcher.mock.calls[0][0]).toBe("/api/jobs/a?delete_files=true");
  await click("delete");
  await click("delete");
  expect(screen.getByLabelText(/permanently delete/)).not.toBeChecked();
  await click("Delete record only");
  await waitFor(() => expect(location.pathname).toBe("/jobs"));
  expect(fetcher.mock.calls[1][1].method).toBe("DELETE");
  expect(fetcher.mock.calls[1][0]).toBe("/api/jobs/a?delete_files=false");
});

it("bounds live logs, renders messages as text and disconnects on route changes", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue({
    ...job,
    status: "running",
    allowed_actions: ["cancel"],
  });
  const stream = Object.assign(new EventTarget(), { close: vi.fn() });
  vi.stubGlobal(
    "EventSource",
    class {
      constructor() {
        return stream;
      }
    },
  );
  render(<App />);
  const log = await screen.findByRole("log");
  expect(log).toHaveTextContent("Preparing audio");
  act(() => {
    for (const seq of [3, 4, 4])
      stream.dispatchEvent(
        new MessageEvent("log", {
          data: JSON.stringify({
            job_id: "a",
            seq,
            message: "Merged once",
            chapter_idx: null,
          }),
        }),
      );
  });
  expect(log.children).toHaveLength(3);
  expect(log).toHaveTextContent("Merged once");
  act(() => {
    for (let seq = 4; seq <= 504; seq++) {
      stream.dispatchEvent(
        new MessageEvent("log", {
          data: JSON.stringify({
            job_id: "a",
            seq,
            message: "<img src=x>",
            chapter_idx: 1,
          }),
        }),
      );
    }
  });
  expect(log.children).toHaveLength(500);
  expect(log.firstChild).toHaveTextContent("#5 · Chapter 1 · <img src=x>");
  expect(log.querySelector("img")).toBeNull();
  fireEvent.click(screen.getByText("← All jobs"));
  expect(stream.close).toHaveBeenCalledOnce();
});

it("quotes a custom range without acknowledgement when free and enforces M4B eligibility", async () => {
  history.replaceState(null, "", "/books/b");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.spyOn(api, "inspect").mockResolvedValue({
    ...book,
    ...quote,
    chapters,
    total_chapters: 3,
    inspection_id: "i",
  });
  const price = vi.spyOn(api, "quote").mockResolvedValue({
    ...quote,
    cost_estimate: { kind: "free", amount: null, note: "" },
  });
  render(<App />);
  const range = await screen.findByLabelText("Chapter range");
  fireEvent.change(range, { target: { value: "1, 3" } });
  await click("Apply range");
  expect(
    await screen.findByRole("button", { name: "Create audiobook" }),
  ).toBeEnabled();
  expect(screen.getByText("80 characters to synthesize")).toBeInTheDocument();
  expect(price.mock.calls.at(-1)?.[1].chapter_indices).toEqual([1, 3]);
  expect(screen.queryByLabelText(/I accept/)).toBeNull();
  fireEvent.click(screen.getByText("Output settings"));
  fireEvent.click(screen.getByLabelText("Create M4B"));
  fireEvent.change(screen.getByLabelText(/M4B bitrate/), {
    target: { value: "" },
  });
  fireEvent.change(screen.getByLabelText("output_format"), {
    target: { value: "raw" },
  });
  expect(screen.getByLabelText("Create M4B")).toBeDisabled();
  expect(screen.getByLabelText("Create M4B")).not.toBeChecked();
  await screen.findByRole("button", { name: "Create audiobook" });
  expect(price.mock.calls.at(-1)?.[1].output).toMatchObject({
    output_m4b: false,
    m4b_bitrate: "64k",
  });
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

it("uses a stable UUID on transient retry without crypto.randomUUID", async () => {
  vi.stubGlobal("crypto", {
    getRandomValues: crypto.getRandomValues.bind(crypto),
  });
  const submit = intent();
  const send = vi
    .fn(async (_key: string) => job)
    .mockRejectedValueOnce(Error("offline"));
  await expect(submit(send)).rejects.toThrow("offline");
  await submit(send);
  expect(send.mock.calls[0][0]).toMatch(
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
  );
  expect(send.mock.calls[1][0]).toBe(send.mock.calls[0][0]);
});

it("starts playback with the new track already bound", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue({
    ...job,
    artifacts: [
      ...job.artifacts,
      {
        ...job.artifacts[0],
        artifact_id: "second",
        chapter_idx: 2,
        filename: "two.wav",
      },
    ],
  });
  const played: (string | null)[] = [];
  vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(
    async function (this: HTMLMediaElement) {
      played.push(this.getAttribute("src"));
    },
  );
  render(<App />);
  await click("Next track");
  await click("Previous track");
  expect(played).toEqual([
    "/api/jobs/a/artifacts/second",
    "/api/jobs/a/artifacts/first",
  ]);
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

function selectOption(name: string) {
  fireEvent.click(screen.getByRole("menuitemradio", { name }));
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
}

it("switches header menus and dismisses them with Escape or an outside press", async () => {
  vi.spyOn(api, "status").mockResolvedValue(auth);
  render(<App />);
  await screen.findByText("Conversion studio");
  const language = screen.getByRole("button", { name: "Language" });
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
  expect(document.querySelector(".brand")?.textContent).toBe(
    "EPUB to AudiobookEtA",
  );
  expect(screen.getByTitle("主题：跟随系统")).toBeInTheDocument();
  await click("主题：跟随系统");
  checkMenu(["跟随系统", "浅色", "深色"], "跟随系统");
  await click("语言");
  checkMenu(["English", "中文"], "中文");
  selectOption("English");
  expect(document.documentElement.lang).toBe("en");
  expect(localStorage.getItem("eta_lang")).toBe("en");
  first.unmount();
  const second = render(<App />);
  await screen.findByText("Conversion studio");
  await click("Language");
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

it("loads recent books from the API and inspects a selection without uploading", async () => {
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.books).mockRestore();
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(json([{ ...book, created_at: 1 }]));
  vi.stubGlobal("fetch", fetcher);
  const inspect = vi.spyOn(api, "inspect").mockResolvedValue({
    ...book,
    ...quote,
    chapters,
    total_chapters: 3,
    inspection_id: "i",
  });
  render(<App />);
  await screen.findByText("Recent books");
  expect(fetcher).toHaveBeenCalledWith(
    "/api/books",
    expect.objectContaining({ method: "GET" }),
  );
  fireEvent.click(screen.getByText("Book"));
  expect(location.pathname).toBe("/books/b");
  await screen.findByText("Title 1");
  expect(inspect).toHaveBeenCalledWith(
    "b",
    expect.objectContaining({
      tts: { id: provider.id, options: { output_format: "mp3" } },
    }),
    expect.any(AbortSignal),
  );
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it("restores schema-validated settings and resets the Studio", async () => {
  vi.spyOn(api, "status").mockResolvedValue(auth);
  localStorage.setItem(
    "eta_studio_prefs_v1",
    JSON.stringify({
      ...job.config,
      tts: {
        id: provider.id,
        options: { obsolete: "old", output_format: "invalid" },
      },
    }),
  );
  const first = render(<App />);
  const format = await screen.findByLabelText("output_format");
  expect(format).toHaveValue("mp3");
  fireEvent.change(format, { target: { value: "raw" } });
  fireEvent.change(screen.getByLabelText("Workers"), {
    target: { value: "4" },
  });
  fireEvent.click(screen.getByLabelText("Save text"));
  expect(
    JSON.parse(localStorage.getItem("eta_studio_prefs_v1")!).tts.options,
  ).toEqual({ output_format: "raw" });
  first.unmount();
  render(<App />);
  expect(await screen.findByLabelText("output_format")).toHaveValue("raw");
  expect(screen.getByLabelText("Workers")).toHaveValue(4);
  expect(screen.getByLabelText("Save text")).toBeChecked();
  await click("Reset defaults");
  expect(screen.getByLabelText("Workers")).toHaveValue(1);
  expect(screen.getByLabelText("Save text")).not.toBeChecked();
  expect(screen.getByLabelText("output_format")).toHaveValue("mp3");
});

it.each(["automatic", "manual"])(
  "recovers from a jobs error on %s retry and stops polling terminal jobs",
  async (mode) => {
    vi.useFakeTimers();
    try {
      vi.mocked(api.jobs).mockRejectedValueOnce(new Error("Offline"));
      render(<Jobs />);
      const advance = async (ms: number) => {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(ms);
        });
      };
      await advance(0);
      expect(screen.getByRole("alert")).toBeVisible();
      if (mode === "manual") {
        fireEvent.click(screen.getByRole("button", { name: "Retry" }));
        await advance(0);
      } else {
        await advance(4999);
        expect(api.jobs).toHaveBeenCalledTimes(1);
        await advance(1);
      }
      expect(api.jobs).toHaveBeenCalledTimes(2);
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.getByText(job.book_title)).toBeVisible();
      await advance(15000);
      expect(api.jobs).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  },
);

it("polls active jobs every five seconds and stops on terminal results", async () => {
  vi.useFakeTimers();
  try {
    vi.mocked(api.jobs)
      .mockResolvedValueOnce([{ ...job, status: "running" }])
      .mockResolvedValueOnce([{ ...job, status: "running" }])
      .mockResolvedValue([job]);
    render(<Jobs />);
    const advance = async (ms: number) => {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    };
    await advance(4999);
    expect(api.jobs).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(api.jobs).toHaveBeenCalledTimes(2);
    await advance(5000);
    expect(api.jobs).toHaveBeenCalledTimes(3);
    await advance(15000);
    expect(api.jobs).toHaveBeenCalledTimes(3);
    expect(screen.getByText(job.book_title)).toBeInTheDocument();
  } finally {
    vi.useRealTimers();
  }
});

it("shows rich job cards with searchable metadata and skipped progress", async () => {
  history.replaceState(null, "", "/jobs");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.jobs).mockResolvedValue([
    { ...job, skipped_chapters: 1, total_chapters: 3 },
  ]);
  render(<App />);
  expect(
    await screen.findByRole("link", { name: job.book_title }),
  ).toHaveAttribute("href", "/jobs/a");
  expect(screen.getByText("synthetic · River · Wave")).toBeVisible();
  expect(screen.getByText("2 / 3")).toBeVisible();
  expect(screen.getByRole("progressbar")).toHaveAttribute("value", "2");
  const search = screen.getByLabelText("Search jobs");
  fireEvent.change(search, { target: { value: "missing" } });
  expect(screen.queryByRole("article")).toBeNull();
  for (const value of ["woolf", "RIVER", "waves", "audio", "synthetic"]) {
    fireEvent.change(search, { target: { value } });
    expect(screen.getByRole("article")).toBeVisible();
  }
});

it("displays a terminal snapshot and persisted logs, filters, copies and reuses settings", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  const copy = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText: copy },
    configurable: true,
  });
  render(<App />);
  await screen.findByText("Configuration snapshot");
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
    job.book_title,
  );
  expect(screen.getByText("abc == def")).toBeInTheDocument();
  const log = screen.getByRole("log");
  expect(log).toHaveTextContent("Preparing audio");
  expect(screen.getByText("Download .log")).toHaveAttribute(
    "href",
    "/api/jobs/a/logs?download=true",
  );
  fireEvent.change(screen.getByLabelText("Search logs"), {
    target: { value: "FIRST" },
  });
  expect(log).not.toHaveTextContent("Preparing audio");
  expect(log).toHaveTextContent("Rendering first chapter");
  await click("Copy logs");
  expect(copy).toHaveBeenCalledWith("#3 · Chapter 1 · Rendering first chapter");
  await screen.findByText("Copied");
  await click("Reuse settings");
  await screen.findByText(/Settings reused/);
  expect(location.pathname).toBe("/books/b");
  expect(screen.getByLabelText(/Footnotes/)).toHaveValue("inline");
  expect(screen.getByLabelText("Workers")).toHaveValue(3);
  expect(screen.getByLabelText("Create M4B")).toBeChecked();
  await click("Dismiss");
  expect(screen.queryByText(/Settings reused/)).toBeNull();
});

it("counts replacement rules using the EPUB parser's delimiter and comment rules", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue({
    ...job,
    config: {
      ...job.config,
      parse: {
        ...job.config.parse,
        search_and_replace_text: "#a==b\nignored\n==empty\na==b\n #==c",
      },
    },
  });
  render(<App />);
  const label = await screen.findByText("Replacement rules");
  expect(label.nextElementSibling).toHaveTextContent(/^2$/);
});

it.each([
  ["azure", "MS_TTS_KEY", "Azure"],
  ["gemini", "GEMINI_API_KEY", "Gemini"],
  ["openai", "OPENAI_API_KEY", "OpenAI"],
] as const)(
  "configures %s in Studio, inspects the open book and clears the key",
  async (id, key, name) => {
    history.replaceState(null, "", "/books/b");
    const status = credentials();
    const configured = status.providers[id];
    const writes = vi.spyOn(Storage.prototype, "setItem");
    const secret = "test-private-value";
    const path = "/api/settings/credentials";
    const requests = vi.fn(async (url: string, init: RequestInit) => {
      if (url === "/api/auth/status") return json(auth);
      if (url === path && init.method === "GET") return json(status);
      if (url === path && init.method === "PUT") {
        configured.configured = true;
        configured.source = "stored";
        for (const f of Object.values(configured.fields)) {
          f.configured = true;
          f.source = "stored";
          if (!f.secret) f.value = "eastus";
        }
        return json(status);
      }
      if (url === path + "/" + id && init.method === "DELETE") {
        configured.configured = false;
        return json(credentials());
      }
      if (url.endsWith("/inspect"))
        return json({
          ...book,
          ...quote,
          inspection_id: "new",
          chapters,
          total_chapters: 3,
        });
      if (url.endsWith("/quote")) return json(quote);
      throw Error(url);
    });
    vi.stubGlobal("fetch", requests);
    vi.mocked(api.providers).mockImplementation(async () => ({
      version: 1,
      providers: [
        provider,
        {
          ...provider,
          id,
          display_name: name,
          available: configured.configured,
          options_schema: {
            version: 1,
            fields: configured.configured
              ? [
                  field("voice_name", {
                    choices: { source: "voices", depends_on: [] },
                  }),
                ]
              : [],
          },
        },
      ],
    }));
    vi.spyOn(api, "choices").mockResolvedValue({
      items: [{ value: "River", label: "River" }],
      default: "River",
      source: "live",
      warning_code: null,
      revision: "1",
    });
    render(<App />);
    await click(name);
    await click("Configure API Key");
    const input = await screen.findByLabelText(key);
    expect(input).toHaveFocus();
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAttribute("autocomplete", "off");
    fireEvent.change(input, { target: { value: secret } });
    const values: Record<string, string> = { [key]: secret };
    if (id === "azure") {
      values.MS_TTS_REGION = "eastus";
      fireEvent.change(screen.getByLabelText("MS_TTS_REGION"), {
        target: { value: "eastus" },
      });
    }
    const card = within(screen.getByRole("region", { name }));
    fireEvent.click(card.getByRole("button", { name: "Save" }));
    await card.findByText("Saved");
    expect(input).toHaveValue("");
    expect(input).toHaveAttribute("placeholder", "•••••••• (configured)");
    const put = requests.mock.calls.find(([, init]) => init.method === "PUT")!;
    expect(put[0]).toBe(path);
    expect(new Headers(put[1].headers).get("X-ETA-CSRF")).toBe("bootstrap");
    expect(JSON.parse(String(put[1].body))).toEqual({ provider: id, values });
    await screen.findByText("River");
    expect(screen.getByRole("button", { name })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await screen.findByLabelText("2");
    const inspection = requests.mock.calls
      .filter(([url]) => url.endsWith("/inspect"))
      .at(-1)!;
    expect(JSON.parse(String(inspection[1].body)).tts).toEqual({
      id,
      options: { voice_name: "River" },
    });
    fireEvent.click(card.getByRole("button", { name: "Clear saved key" }));
    await screen.findByText("Configure API Key");
    expect(screen.getByText("Change book")).toBeInTheDocument();
    expect(screen.queryByLabelText("Chapter range")).toBeNull();
    expect(screen.queryByText("Create audiobook")).toBeNull();
    const del = requests.mock.calls.find(
      ([, init]) => init.method === "DELETE",
    )!;
    expect(del[0]).toBe(path + "/" + id);
    expect(new Headers(del[1].headers).get("X-ETA-CSRF")).toBe("bootstrap");
    expect(api.providers).toHaveBeenCalledTimes(3);
    expect(JSON.stringify(writes.mock.calls)).not.toContain(secret);
    expect(requests.mock.calls.map(([url]) => url).join()).not.toContain(
      secret,
    );
  },
);

it("opens header Settings, respects environment fields and clears drafts on Escape or backdrop", async () => {
  const status = credentials();
  const { azure, gemini, openai } = status.providers;
  azure.fields.MS_TTS_REGION = {
    secret: false,
    configured: true,
    source: "env",
    value: "eastasia",
  };
  azure.source = "env";
  gemini.env_alias_configured = true;
  openai.fields.OPENAI_API_KEY = {
    secret: true,
    configured: true,
    source: "env",
    value: null,
  };
  openai.configured = true;
  openai.source = "env";
  vi.stubGlobal("fetch", async () => json(auth));
  vi.spyOn(api, "credentials").mockResolvedValue(status);
  const save = vi.spyOn(api, "saveCredentials").mockResolvedValue(status);
  render(<App />);
  await click("Settings");
  const region = await screen.findByLabelText("MS_TTS_REGION");
  expect(region).toBeDisabled();
  expect(region).toHaveValue("eastasia");
  expect(screen.getByText(/GOOGLE_API_KEY/)).toBeInTheDocument();
  expect(screen.getByLabelText("GEMINI_API_KEY")).toBeDisabled();
  expect(screen.getByLabelText("OPENAI_API_KEY")).toBeDisabled();
  const key = screen.getByLabelText("MS_TTS_KEY");
  fireEvent.change(key, { target: { value: "new-key" } });
  fireEvent.click(
    within(screen.getByRole("region", { name: "Azure" })).getByText("Save"),
  );
  await screen.findByText("Saved");
  expect(save).toHaveBeenCalledWith({
    provider: "azure",
    values: { MS_TTS_KEY: "new-key" },
  });
  fireEvent.change(key, { target: { value: "draft" } });
  fireEvent.keyDown(key, { key: "Escape" });
  expect(key).toHaveValue("");
  expect(screen.queryByRole("dialog")).toBeNull();
  await click("Settings");
  expect(await screen.findByLabelText("MS_TTS_KEY")).toHaveValue("");
  fireEvent.click(screen.getByRole("dialog"));
  expect(screen.queryByRole("dialog")).toBeNull();
});

it.each([
  ["non_loopback_without_auth", /ETA_AUTH_TOKEN/],
  ["disabled_by_policy", /ETA_UI_CREDENTIALS=0/],
] as const)(
  "shows the %s policy and localized setup in Chinese",
  async (reason, notice) => {
    vi.stubGlobal("fetch", async () => json(auth));
    vi.spyOn(api, "credentials").mockResolvedValue({
      ...credentials(),
      editable: false,
      readonly_reason: reason,
    });
    vi.mocked(api.providers).mockResolvedValue({
      version: 1,
      providers: [{ ...provider, id: "azure", available: false }],
    });
    render(<App />);
    await click("Language");
    selectOption("中文");
    expect(await screen.findByText("环境变量示例")).toBeInTheDocument();
    await click("配置密钥");
    const modal = within(
      await screen.findByRole("dialog", { name: "凭据设置" }),
    );
    expect(await modal.findByText(notice)).toBeInTheDocument();
    expect(modal.getByText("云服务 API 密钥")).toBeInTheDocument();
    for (const key of [
      "MS_TTS_KEY",
      "MS_TTS_REGION",
      "GEMINI_API_KEY",
      "OPENAI_API_KEY",
    ])
      expect(modal.getByLabelText(key)).toBeDisabled();
    for (const button of modal.getAllByText("保存"))
      expect(button).toBeDisabled();
  },
);

it("copies Piper setup examples and reports clipboard failures", async () => {
  vi.stubGlobal("fetch", async () => json(auth));
  vi.mocked(api.providers).mockResolvedValue({
    version: 1,
    providers: [{ ...provider, id: "piper", available: false }],
  });
  const writeText = vi
    .fn()
    .mockResolvedValueOnce(undefined)
    .mockRejectedValueOnce(new Error());
  vi.stubGlobal("navigator", { language: "en", clipboard: { writeText } });
  render(<App />);
  const [wyoming, local] = await screen.findAllByText("Copy");
  fireEvent.click(wyoming);
  await screen.findByText("Copied");
  expect(writeText).toHaveBeenCalledWith("export PIPER_HOST=piper");
  fireEvent.click(local);
  await screen.findByText(/copy it manually/);
  expect(writeText).toHaveBeenCalledWith(
    expect.stringContaining("PIPER_MODEL_DIR"),
  );
});

it("lets the user correct an invalid region without refreshing the catalog", async () => {
  vi.stubGlobal("fetch", async (url: string) => {
    if (url === "/api/auth/status") return json(auth);
    return json({ error: { code: "invalid_region", message: "invalid" } }, 422);
  });
  vi.spyOn(api, "credentials").mockResolvedValue(credentials());
  render(<App />);
  await click("Settings");
  const key = await screen.findByLabelText("MS_TTS_KEY");
  fireEvent.change(key, { target: { value: "draft" } });
  fireEvent.change(screen.getByLabelText("MS_TTS_REGION"), {
    target: { value: "east us" },
  });
  fireEvent.click(
    within(screen.getByRole("region", { name: "Azure" })).getByText("Save"),
  );
  await screen.findByText(/Enter an Azure region code/);
  expect(key).toHaveValue("draft");
  expect(api.providers).toHaveBeenCalledTimes(1);
  await click("Close");
  expect(key).toHaveValue("");
});

function inspectBook() {
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.spyOn(api, "inspect").mockResolvedValue({
    ...book,
    ...quote,
    chapters,
    total_chapters: 3,
    inspection_id: "i",
  });
  return vi.spyOn(api, "quote").mockResolvedValue(quote);
}

it("uses the inspection quote for default output and all chapters", async () => {
  history.replaceState(null, "", "/books/b");
  const price = inspectBook();
  const create = vi.spyOn(api, "create").mockResolvedValue(job);
  vi.mocked(api.inspect).mockResolvedValue({
    ...book,
    ...quote,
    chapters,
    total_chapters: 3,
    inspection_id: "i",
    selected_count: 3,
    billable_count: 3,
    total_chars: 120,
    billable_chars: 120,
  });
  render(<App />);
  await screen.findByLabelText("Chapter range");
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 300));
  });
  expect(api.inspect).toHaveBeenCalledTimes(1);
  expect(price).not.toHaveBeenCalled();
  expect(screen.getByText(/120 of 120 characters billable/)).toBeInTheDocument();
  expect(screen.getByText("Prices vary")).toBeInTheDocument();
  expect(screen.getByText("Create audiobook")).toBeDisabled();

  fireEvent.click(screen.getByText("Output settings"));
  const save = screen.getByLabelText("Save text");
  fireEvent.click(save);
  await waitFor(() => expect(price).toHaveBeenCalledTimes(1));
  expect(price.mock.calls[0][1].output.output_text).toBe(true);
  fireEvent.click(save);
  fireEvent.click(screen.getByLabelText("2"));
  await waitFor(() => expect(price).toHaveBeenCalledTimes(2));
  expect(price.mock.calls[1][1].chapter_indices).toEqual([1, 3]);
  fireEvent.click(screen.getByLabelText("2"));
  expect(screen.getByText(/120 of 120 characters billable/)).toBeInTheDocument();
  fireEvent.click(screen.getByLabelText(/I accept/));
  await click("Create audiobook");
  expect(create.mock.calls[0][0]).toMatchObject({
    inspection_id: "i",
    chapter_indices: [1, 2, 3],
    acknowledge_cost: true,
  });
});

it("requires reselection when parsing shifts A/B/C to B/C", async () => {
  history.replaceState(null, "", "/books/b");
  inspectBook();
  const table = (titles: string[], inspection_id: string) => ({
    ...book,
    ...quote,
    inspection_id,
    total_chapters: titles.length,
    chapters: titles.map((title, i) => ({ ...chapters[i], title })),
  });
  vi.mocked(api.inspect)
    .mockResolvedValueOnce(table(["A", "B", "C"], "before"))
    .mockResolvedValueOnce(table(["B", "C"], "after"));
  const post = vi.spyOn(api, "create").mockResolvedValue(job);
  render(<App />);
  const range = await screen.findByLabelText("Chapter range");
  fireEvent.change(range, { target: { value: "2" } });
  await click("Apply range");
  expect(screen.getByLabelText("2")).toBeChecked();
  fireEvent.click(await screen.findByLabelText(/I accept/));
  fireEvent.click(screen.getByText("Text & pronunciation"));
  fireEvent.change(screen.getByLabelText(/Footnotes/), {
    target: { value: "inline" },
  });
  await screen.findByText(/Please reselect chapters/);
  expect(screen.getByLabelText("Chapter range")).toHaveValue("");
  expect(screen.getByLabelText("1")).not.toBeChecked();
  expect(screen.getByLabelText("2")).not.toBeChecked();
  expect(screen.queryByText("Create audiobook")).toBeNull();
  fireEvent.submit(screen.getByLabelText("1").closest("form")!);
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByLabelText("1"));
  fireEvent.click(await screen.findByLabelText(/I accept/));
  await click("Create audiobook");
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  expect(post.mock.calls[0][0]).toMatchObject({
    inspection_id: "after",
    chapter_indices: [1],
  });
});

it("blocks an accepted whole-book quote while a valid range is unapplied", async () => {
  inspectBook();
  vi.spyOn(api, "upload").mockResolvedValue(book);
  const post = vi.spyOn(api, "create").mockResolvedValue(job);
  render(<App />);
  fireEvent.change(await screen.findByLabelText(/Drop an EPUB/), {
    target: { files: [new File(["epub"], "test.epub")] },
  });
  fireEvent.click(await screen.findByLabelText(/I accept/));
  const submit = screen.getByText("Create audiobook");
  expect(submit).toBeEnabled();
  const range = screen.getByLabelText("Chapter range");
  fireEvent.change(range, { target: { value: "1-2" } });
  fireEvent.submit(range.closest("form")!);
  fireEvent.click(submit);
  expect(post).not.toHaveBeenCalled();
  expect(screen.queryByText("Create audiobook")).toBeNull();
  expect(screen.queryByLabelText(/I accept/)).toBeNull();
  expect(screen.getByText(/Apply range.*Enter/)).toBeInTheDocument();
  expect(range).toHaveAttribute("aria-invalid", "false");
});

it.each(["Apply range", "Enter"])(
  "quotes and submits only the chapters applied with %s",
  async (action) => {
    history.replaceState(null, "", "/books/b");
    const price = inspectBook();
    const post = vi.spyOn(api, "create").mockResolvedValue(job);
    render(<App />);
    const range = await screen.findByLabelText("Chapter range");
    fireEvent.change(range, { target: { value: "1-2" } });
    if (action === "Enter")
      expect(fireEvent.keyDown(range, { key: "Enter" })).toBe(false);
    else await click(action);
    expect(screen.getByLabelText("3")).not.toBeChecked();
    fireEvent.click(await screen.findByLabelText(/I accept/));
    expect(price.mock.calls.at(-1)?.[1].chapter_indices).toEqual([1, 2]);
    await click("Create audiobook");
    await screen.findByText("← All jobs");
    expect(post).toHaveBeenCalledOnce();
    expect(post.mock.calls[0][0]).toMatchObject({ chapter_indices: [1, 2] });
  },
);

it("restores confirmation when the draft returns to the applied range", async () => {
  history.replaceState(null, "", "/books/b");
  inspectBook();
  render(<App />);
  const range = await screen.findByLabelText("Chapter range");
  fireEvent.change(range, { target: { value: "1-2" } });
  await click("Apply range");
  fireEvent.click(await screen.findByLabelText(/I accept/));
  fireEvent.change(range, { target: { value: "3" } });
  expect(screen.queryByText("Create audiobook")).toBeNull();
  fireEvent.change(range, { target: { value: " 1-2 " } });
  expect(await screen.findByLabelText(/I accept/)).not.toBeChecked();
  fireEvent.click(screen.getByLabelText(/I accept/));
  expect(screen.getByText("Create audiobook")).toBeEnabled();
});

it("blocks stale submissions and discards consent after every rejected range", async () => {
  history.replaceState(null, "", "/books/b");
  inspectBook();
  const post = vi.spyOn(api, "create").mockResolvedValue(job);
  render(<App />);
  const range = await screen.findByLabelText("Chapter range");
  const apply = (value: string) => {
    fireEvent.change(range, { target: { value } });
    fireEvent.click(screen.getByText("Apply range"));
  };
  apply("1-3");
  fireEvent.click(await screen.findByLabelText(/I accept/));
  const submit = screen.getByText("Create audiobook");
  expect(submit).toBeEnabled();
  for (const value of ["2,", "3-1", "4", "1-4", "garbage", ""]) {
    apply(value);
    expect(range).toHaveAttribute("aria-invalid", "true");
    expect(range).toHaveAccessibleDescription(
      "Enter valid chapter numbers or ranges.",
    );
    expect(screen.getByText(/Fix or clear/)).toBeInTheDocument();
    expect(screen.queryByText("Create audiobook")).toBeNull();
    expect(screen.queryByLabelText(/I accept/)).toBeNull();
    fireEvent.submit(range.closest("form")!);
    fireEvent.click(submit);
    expect(post).not.toHaveBeenCalled();
  }
  apply("2");
  expect(await screen.findByLabelText(/I accept/)).not.toBeChecked();
  expect(screen.getByText("Create audiobook")).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/I accept/));
  apply("2,");
  fireEvent.change(range, { target: { value: "" } });
  expect(await screen.findByLabelText(/I accept/)).not.toBeChecked();
  apply("0");
  fireEvent.click(screen.getByLabelText("1"));
  expect(range).toHaveAttribute("aria-invalid", "false");
  expect(await screen.findByLabelText(/I accept/)).not.toBeChecked();
  apply("3-1");
  await click("Clear");
  expect(range).toHaveValue("");
  expect(screen.getByText(/Select chapters to continue/)).toBeInTheDocument();
  apply("2,");
  await click("Select all");
  expect(screen.queryByText(/Enter valid chapter/)).toBeNull();
  expect(await screen.findByLabelText(/I accept/)).not.toBeChecked();
  expect(post).not.toHaveBeenCalled();
});

it("resets file deletion after collapse and after switching through Retry", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.spyOn(api, "retryQuote").mockResolvedValue(quote);
  const del = vi.spyOn(api, "delete").mockResolvedValue();
  render(<App />);
  await click("delete");
  for (const action of ["delete", "retry"]) {
    fireEvent.click(screen.getByLabelText(/permanently delete/));
    expect(screen.getByText("Permanently delete record and files")).toHaveClass(
      "danger",
    );
    expect(
      screen.getByText(job.output_subdir, { selector: "code" }),
    ).toBeInTheDocument();
    await click(action);
    await click("delete");
    expect(screen.getByLabelText(/permanently delete/)).not.toBeChecked();
  }
  await click("Delete record only");
  expect(del).toHaveBeenCalledWith("a", false);
  await waitFor(() => expect(location.pathname).toBe("/jobs"));
});

it("links existing retries and offers record-only deletion on shared history", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  const shared = {
    ...job,
    parent_job_id: "gone",
    parent_deleted: true,
    child_job_ids: ["later"],
    output_shared: true,
  };
  vi.mocked(api.detail).mockResolvedValue(shared);
  vi.mocked(api.jobs).mockResolvedValue([shared]);
  render(<App />);
  await screen.findByText(/This retry lists only/);
  await click("delete");
  expect(screen.getByText(/shared with retry history/)).toBeInTheDocument();
  expect(screen.queryByLabelText(/permanently delete/)).toBeNull();
  expect(screen.getByText("Delete record only")).toBeEnabled();
  for (const page of ["detail", "list"]) {
    if (page === "list") fireEvent.click(screen.getByText("← All jobs"));
    expect(await screen.findByText("Original job deleted")).toBeInTheDocument();
    expect(document.querySelector('a[href="/jobs/gone"]')).toBeNull();
    expect(
      screen.getByRole("link", { name: "Retry job later" }),
    ).toHaveAttribute("href", "/jobs/later");
  }
});

it.each([
  ["en", "Chapter range", "Apply range", "Change book"],
  ["zh", "章节范围", "应用范围", "更换书籍"],
])(
  "separates the %s range row and book action for mobile layout",
  async (lang, label, apply, change) => {
    localStorage.setItem("eta_lang", lang);
    history.replaceState(null, "", "/books/b");
    inspectBook();
    render(<App />);
    const input = await screen.findByLabelText(label);
    fireEvent.change(input, { target: { value: "1-5, 8, 20-25" } });
    expect(input).toHaveAttribute("type", "text");
    expect(input).toHaveClass("range-input");
    expect(input.parentElement).toHaveClass("range-row");
    expect(within(input.parentElement!).getAllByRole("button")).toEqual([
      screen.getByText(apply),
    ]);
    expect(screen.getByText(change).parentElement).toHaveClass("book-card");
  },
);

it("keeps cover downloads outside thumbnail styling and places playback before safe settings", async () => {
  localStorage.setItem("eta_lang", "zh");
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue({
    ...job,
    status: "succeeded",
    output_m4b: false,
    config: {
      ...job.config,
      output: { ...job.config.output, output_m4b: false },
      tts: {
        ...job.config.tts,
        options: {
          voice_rate: 15,
          voice_pitch: -5,
          voice_volume: 0,
          break_duration: 1250,
          speed: 1.5,
          piper_speaker: 4,
          instructions: "Read calmly",
          api_key: "SECRET",
          piper_token: "SECRET",
          unknown: "SECRET",
        },
      },
    },
    logs: [{ seq: 1, chapter_idx: 2, message: "chapter_completed" }],
    artifacts: [
      ...job.artifacts,
      {
        ...job.artifacts[0],
        artifact_id: "cover",
        kind: "cover",
        filename: "cover.jpg",
        chapter_idx: null,
        size_bytes: 2048,
      },
    ],
  });
  render(<App />);
  const link = await screen.findByLabelText("下载 cover.jpg");
  expect(link).toHaveTextContent("2.0 KB");
  expect(link).toHaveAttribute(
    "href",
    "/api/jobs/a/artifacts/cover?download=1",
  );
  expect(link.parentElement).toHaveClass("item", "artifact-cover");
  expect(link.parentElement).not.toHaveClass("cover", "book-cover");
  expect(document.querySelector(".book-cover")?.contains(link)).toBe(false);
  const snapshot = screen.getByText("配置快照");
  expect(snapshot.parentElement).not.toHaveAttribute("open");
  expect(
    screen.getByText("试听").compareDocumentPosition(snapshot) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  fireEvent.click(snapshot);
  expect(screen.getAllByText("语速")).toHaveLength(2);
  for (const value of [
    "关闭",
    "15%",
    "-5 Hz",
    "0%",
    "1250 ms",
    "1.5×",
    "4",
    "Read calmly",
  ])
    expect(screen.getByText(value)).toBeInTheDocument();
  expect(document.body.textContent).not.toMatch(/SECRET|64k/);
  fireEvent.change(screen.getByLabelText("搜索日志"), {
    target: { value: "chapter_completed" },
  });
  expect(screen.getByRole("log")).toHaveTextContent("章节 2 · 合成完成");
});

it.each([
  [1, 3],
  [1, 4],
])(
  "validates reused chapters %i and %i against the current book",
  async (first, last) => {
    history.replaceState(null, "", "/jobs/a");
    const price = inspectBook();
    vi.mocked(api.detail).mockResolvedValue({
      ...job,
      config: { ...job.config, chapter_indices: [first, last] },
    });
    render(<App />);
    await click("Reuse settings");
    await screen.findByText(/All 3 chapters are selected/);
    expect(screen.getByLabelText("2")).toBeChecked();
    expect(localStorage.getItem("eta_studio_prefs_v1")).not.toMatch(
      /book_id|chapter_indices/,
    );
    if (last === 4) {
      expect(screen.queryByText(/Select previous chapters/)).toBeNull();
      return;
    }
    expect(screen.getByText(/Previous job used: 1, 3/)).toBeInTheDocument();
    await click("Select previous chapters (2)");
    expect(screen.getByLabelText("2")).not.toBeChecked();
    await screen.findByText("Create audiobook");
    expect(price.mock.calls.at(-1)?.[1].chapter_indices).toEqual([1, 3]);
    expect(screen.getByText(/2 of 3 chapters selected/)).toBeInTheDocument();
  },
);

it.each([true, false])(
  "keeps book metadata with an unavailable provider (previously inspected %s)",
  async (loaded) => {
    history.replaceState(null, "", "/books/b");
    inspectBook();
    const unavailable = {
      ...provider,
      id: "piper",
      display_name: "Piper",
      available: false,
    };
    vi.mocked(api.providers).mockResolvedValue({
      providers: loaded ? [provider, unavailable] : [unavailable],
      version: 1,
    });
    if (!loaded)
      vi.mocked(api.books).mockResolvedValue([
        { ...book, created_at: 0, cover_url: "/cover" },
      ]);
    render(<App />);
    if (loaded) {
      await screen.findByText("Create audiobook");
      await click("Piper");
    }
    await screen.findByText(/Configure provider to inspect/);
    expect(await screen.findByText("Book")).toBeInTheDocument();
    expect(screen.getByText("Change book")).toHaveAttribute("href", "/");
    if (!loaded) {
      expect(document.querySelector(".book-cover img")).toHaveAttribute(
        "src",
        "/cover",
      );
      expect(screen.getByText(/Author · 1.0 KB/)).toBeInTheDocument();
      expect(api.inspect).not.toHaveBeenCalled();
    }
    expect(screen.queryByLabelText("Chapter range")).toBeNull();
    expect(screen.queryByText("Create audiobook")).toBeNull();
  },
);

it.each([401, 403])(
  "recovers a paid submission after a 502 and a %i on replay",
  async (status) => {
    history.replaceState(null, "", "/books/b");
    inspectBook();
    vi.mocked(api.status).mockResolvedValueOnce(auth).mockResolvedValue({
      ...auth,
      authenticated: false,
      auth_required: true,
    });
    vi.spyOn(api, "login").mockResolvedValue(auth);
    const lookup = vi
      .spyOn(api, "lookup")
      .mockResolvedValueOnce({ job_id: null })
      .mockResolvedValue({ job_id: "original" });
    const post = vi
      .fn()
      .mockResolvedValueOnce(failure(502, "Gateway error"))
      .mockResolvedValueOnce(
        json({
          error: {
            code: status === 401 ? "invalid_token" : "csrf_failed",
            retryable: false,
          },
        }, status),
      );
    vi.stubGlobal("fetch", post);
    render(<App />);
    fireEvent.click(await screen.findByLabelText(/I accept/));
    await click("Create audiobook");
    await screen.findByText(/No job found yet/);
    const key = post.mock.calls[0][1].headers.get("Idempotency-Key");
    await click("Create audiobook");
    const token = await screen.findByLabelText("Access token");
    expect(post.mock.calls[1][1].headers.get("Idempotency-Key")).toBe(key);
    expect(sessionStorage.getItem("eta_pending_job")).toContain(key);
    fireEvent.change(token, { target: { value: "test" } });
    await click("Sign in");
    await click("Open original job");
    expect(lookup).toHaveBeenLastCalledWith(key, null, expect.any(AbortSignal));
    expect(location.pathname).toBe("/jobs/original");
    expect(post).toHaveBeenCalledTimes(2);
  },
);

it("keeps the same key after a rejected replay until success", async () => {
  const post = vi.fn()
    .mockResolvedValueOnce(failure(502, "Gateway error"))
    .mockResolvedValueOnce(failure(403, "Forbidden"))
    .mockResolvedValueOnce(json(job));
  vi.stubGlobal("fetch", post);
  const submit = intent();
  const send = (key: string) =>
    api.retry("a", { acknowledge_cost: true, chapter_indices: [1] }, key);
  await expect(submit(send)).rejects.toMatchObject({ status: 502 });
  await expect(submit(send)).rejects.toMatchObject({ status: 403 });
  await submit(send);
  const keys = post.mock.calls.map(([, init]) =>
    init.headers.get("Idempotency-Key"),
  );
  expect(keys).toEqual([keys[0], keys[0], keys[0]]);
});

it("allows a new submission after a definitive first rejection", async () => {
  history.replaceState(null, "", "/books/b");
  inspectBook();
  const post = vi.fn()
    .mockResolvedValueOnce(failure(422, "Rejected"))
    .mockResolvedValueOnce(json(job));
  vi.stubGlobal("fetch", post);
  render(<App />);
  fireEvent.click(await screen.findByLabelText(/I accept/));
  await click("Create audiobook");
  await screen.findByText(/Server busy/);
  expect(sessionStorage.getItem("eta_pending_job")).toBeNull();
  await click("Create audiobook");
  await screen.findByText("← All jobs");
  expect(post.mock.calls[1][1].headers.get("Idempotency-Key"))
    .not.toBe(post.mock.calls[0][1].headers.get("Idempotency-Key"));
});

it.each(["create", "retry"] as const)(
  "recovers a paid %s after losing the response and refreshing",
  async (kind) => {
    const retry = kind === "retry";
    history.replaceState(null, "", retry ? "/jobs/a" : "/books/b");
    inspectBook();
    vi.spyOn(api, "retryQuote").mockResolvedValue(quote);
    const post = vi.spyOn(api, kind).mockRejectedValue(Error("lost"));
    const lookup = vi.fn(async (_path: string, _init: RequestInit) =>
      json({ job_id: "original" }),
    );
    vi.stubGlobal("fetch", lookup);
    const first = render(<App />);
    if (retry) await click("retry");
    fireEvent.click(await screen.findByLabelText(/I accept/));
    await click(retry ? "Start retry" : "Create audiobook");
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    const key = post.mock.calls[0].at(-1);
    const parent = retry ? "a" : null;
    expect(sessionStorage.length).toBe(1);
    expect(JSON.parse(sessionStorage.getItem("eta_pending_job")!)).toEqual({
      key, parent, at: expect.any(Number),
    });
    first.unmount();
    vi.mocked(api.inspect).mockResolvedValue({
      ...book, ...quote, chapters, total_chapters: 3, inspection_id: "different",
    });
    lookup.mockClear();
    render(<App />);
    if (!retry) await waitFor(() => expect(api.inspect).toHaveBeenCalledTimes(2));
    await click("Open original job");
    expect(location.pathname).toBe("/jobs/original");
    const [url, init] = lookup.mock.calls[0];
    expect(url).toBe("/api/jobs/lookup");
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ parent_job_id: parent }));
    expect(new Headers(init.headers).get("Idempotency-Key")).toBe(key);
    expect(post).toHaveBeenCalledTimes(1);
    expect(sessionStorage.length).toBe(0);
  },
);

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

it("requires a fresh decision after a miss and ignores stale lookups", async () => {
  history.replaceState(null, "", "/books/b");
  inspectBook();
  const post = vi.spyOn(api, "create").mockRejectedValue(Error("offline"));
  const late = deferred<{ job_id: string }>();
  const lookup = vi.spyOn(api, "lookup")
    .mockResolvedValueOnce({ job_id: null })
    .mockReturnValueOnce(late.promise)
    .mockResolvedValue({ job_id: null });
  render(<App />);
  fireEvent.click(await screen.findByLabelText(/I accept/));
  await click("Create audiobook");
  await screen.findByText(/No job found yet/);
  expect(screen.queryByText("Create audiobook")).toBeNull();
  await click("Check again");
  await waitFor(() => expect(lookup).toHaveBeenCalledTimes(2));
  await click("Start a separate job");
  expect(post).toHaveBeenCalledTimes(1);
  expect(screen.getByText("Create audiobook")).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/I accept/));
  await click("Create audiobook");
  await screen.findByText(/No job found yet/);
  const next = post.mock.calls[1][1];
  expect(next).not.toBe(post.mock.calls[0][1]);
  await act(async () => late.resolve({ job_id: "old" }));
  expect(screen.queryByText("Open original job")).toBeNull();
  expect(sessionStorage.getItem("eta_pending_job")).toContain(next);
});

it("records before sending and a late success cannot erase a newer request", async () => {
  history.replaceState(null, "", "/books/b");
  inspectBook();
  const late = deferred<typeof job>();
  const post = vi.spyOn(api, "create")
    .mockReturnValueOnce(late.promise)
    .mockRejectedValue(Error("lost"));
  vi.spyOn(api, "lookup").mockResolvedValue({ job_id: null });
  const first = render(<App />);
  fireEvent.click(await screen.findByLabelText(/I accept/));
  await click("Create audiobook");
  expect(sessionStorage.getItem("eta_pending_job")).toContain(post.mock.calls[0][1]);
  first.unmount();
  render(<App />);
  await click("Start a separate job");
  fireEvent.click(await screen.findByLabelText(/I accept/));
  await click("Create audiobook");
  await screen.findByText(/No job found yet/);
  await act(async () => late.resolve(job));
  expect(location.pathname).toBe("/books/b");
  expect(sessionStorage.getItem("eta_pending_job")).toContain(post.mock.calls[1][1]);
});

it("does not send when the recovery marker cannot be saved", async () => {
  history.replaceState(null, "", "/books/b");
  inspectBook();
  const post = vi.spyOn(api, "create").mockResolvedValue(job);
  render(<App />);
  fireEvent.click(await screen.findByLabelText(/I accept/));
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("unavailable");
  });
  await click("Create audiobook");
  await screen.findByText(/No request was sent/);
  expect(post).not.toHaveBeenCalled();
});

it("drops expired recovery markers without sending their keys", async () => {
  history.replaceState(null, "", "/books/b");
  inspectBook();
  sessionStorage.setItem("eta_pending_job", JSON.stringify({
    key: crypto.randomUUID(), parent: null, at: Date.now() - 31 * 60 * 1000,
  }));
  const lookup = vi.spyOn(api, "lookup").mockResolvedValue({ job_id: "old" });
  render(<App />);
  expect(await screen.findByLabelText(/I accept/)).not.toBeChecked();
  expect(sessionStorage.length).toBe(0);
  expect(lookup).not.toHaveBeenCalled();
});

it.each([
  [400, () => json({
    error: {
      code: "proxy_error", message: "Bad request", field: null,
      request_id: "proxy-123", retryable: false,
    },
  }, 400)],
  [408, () => failure(408, "Timeout")],
  [403, () => new Response("Forbidden", { status: 403 })],
  [422, () => json({ error: { code: "invalid_request", retryable: false } }, 422)],
] as const)("preserves recovery after an ambiguous first %i", async (_, response) => {
  history.replaceState(null, "", "/books/b");
  inspectBook();
  vi.spyOn(api, "lookup").mockResolvedValue({ job_id: null });
  const post = vi.fn().mockResolvedValueOnce(response()).mockResolvedValueOnce(json(job));
  vi.stubGlobal("fetch", post);
  render(<App />);
  fireEvent.click(await screen.findByLabelText(/I accept/));
  await click("Create audiobook");
  await screen.findByRole("alert");
  const key = post.mock.calls[0][1].headers.get("Idempotency-Key");
  expect(sessionStorage.getItem("eta_pending_job")).toContain(key);
  await click("Create audiobook");
  await screen.findByText("← All jobs");
  expect(post.mock.calls[1][1].headers.get("Idempotency-Key")).toBe(key);
});

it.each(["create", "retry"])("requires a fresh quote and consent after stale %s", async (kind) => {
  const retry = kind === "retry";
  history.replaceState(null, "", retry ? "/jobs/a" : "/books/b");
  inspectBook();
  vi.spyOn(api, "retryQuote").mockResolvedValue(quote);
  const post = vi.fn().mockResolvedValueOnce(json({
    error: { code: "stale_quote", message: "Stale quote", field: null,
      request_id: "a".repeat(24), retryable: false },
  }, 409)).mockResolvedValueOnce(json(job));
  vi.stubGlobal("fetch", post);
  render(<App />);
  if (retry) await click("retry");
  const label = retry ? "Start retry" : "Create audiobook";
  fireEvent.click(await screen.findByLabelText(/I accept/));
  await click(label);
  await screen.findByRole("alert");
  expect(JSON.parse(post.mock.calls[0][1].body).quote_fingerprint).toBe("a".repeat(64));
  expect(screen.queryByText(label)).toBeNull();
  const fresh = { ...quote, quote_fingerprint: "b".repeat(64) };
  vi.mocked(api.retryQuote).mockResolvedValue(fresh);
  vi.mocked(api.inspect).mockResolvedValue({
    ...book, ...fresh, chapters, total_chapters: 3, inspection_id: "i",
  });
  await click("Refresh quote");
  expect(await screen.findByLabelText(/I accept/)).not.toBeChecked();
  expect(screen.getByText(label)).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/I accept/));
  await click(label);
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
  expect(JSON.parse(post.mock.calls[1][1].body).quote_fingerprint).toBe(fresh.quote_fingerprint);
});

const installGuide =
  "https://github.com/p0n1/epub_to_audiobook/blob/main/docs/installation.md#install-ffmpeg";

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
  await click("Language");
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
  await click("Language");
  selectOption("中文");
  expect(alert).toHaveTextContent(/服务器.*音频工具/);
  expect(alert).toHaveTextContent("安装指南");
});
