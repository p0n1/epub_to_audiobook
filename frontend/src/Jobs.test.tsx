import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { Jobs } from "./Jobs";
import { App } from "./App";
import { api } from "./api/client";
import { job, quote } from "./fixtures";
import { auth, click, json, setupAppTest } from "./appTestHelpers";

beforeEach(setupAppTest);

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
