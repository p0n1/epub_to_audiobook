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

it("groups consecutive chapter titles after filtering but keeps failures identifiable", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue({
    ...job,
    logs: [
      { seq: 1, chapter_idx: 2, message: "chapter_started" },
      { seq: 2, chapter_idx: 2, level: "debug", message: "Splitting" },
      { seq: 3, chapter_idx: 2, level: "info", message: "Edge chunk=1/2" },
      { seq: 4, chapter_idx: 2, level: "warning", message: "Retrying" },
      { seq: 5, chapter_idx: 2, level: "error", message: "No audio" },
      { seq: 6, chapter_idx: 2, message: "chapter_failed" },
      { seq: 7, chapter_idx: 1, message: "chapter_started" },
      { seq: 8, chapter_idx: 2, level: "info", message: "Edge chunk=2/2" },
    ],
  });
  render(<App />);
  const log = await screen.findByRole("log");
  const titles = () => Array.from(log.children, (row) => row.textContent?.includes("Two"));
  fireEvent.click(screen.getByLabelText("Show debug logs"));
  expect(titles()).toEqual([true, false, false, true, true, true, false, true]);
  const search = screen.getByLabelText("Search logs");
  fireEvent.change(search, { target: { value: "Edge" } });
  expect(titles()).toEqual([true, false]);
  fireEvent.change(search, { target: { value: "Two" } });
  expect(log.children).toHaveLength(7);
});

it("shows the local log time and chapter title without copying book metadata", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  const created_at = new Date(2026, 10, 12, 9, 7, 3).getTime() / 1000;
  vi.mocked(api.detail).mockResolvedValue({
    ...job,
    logs: [
      { seq: 4, chapter_idx: 1, level: "warning", message: "code=no_audio", created_at },
      { seq: 5, chapter_idx: 2, message: "chapter_completed", created_at: null, elapsed_seconds: 1.234 },
    ],
  });
  const copy = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText: copy },
    configurable: true,
  });
  render(<App />);
  const log = await screen.findByRole("log");
  expect(log.firstChild).toHaveTextContent("09:07:03");
  expect(log.firstChild).toHaveTextContent("<img src=x>");
  expect(log.querySelector("img")).toBeNull();
  expect(log.lastChild).not.toHaveTextContent("00:00:00");
  expect(log.lastChild).toHaveTextContent("Synthesis completed · 1.234s");
  fireEvent.change(screen.getByLabelText("Search logs"), { target: { value: "img" } });
  expect(log.children).toHaveLength(1);
  await click("Copy logs");
  expect(copy).toHaveBeenCalledWith(expect.stringContaining("09:07:03"));
  expect(copy).not.toHaveBeenCalledWith(expect.stringContaining("<img"));
});

it("filters and copies visible levels without refetching or carrying filters to a retry", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValueOnce({
    ...job,
    child_job_ids: ["b"],
    logs: [
      ...job.logs,
      { seq: 4, chapter_idx: 1, level: "debug", message: "Edge split chunks=2" },
      { seq: 5, chapter_idx: 1, level: "info", message: "Edge chunk=1/2 chars=100" },
      { seq: 6, chapter_idx: 1, level: "warning", message: "Edge retry=1/5 code=no_audio" },
      { seq: 7, chapter_idx: null, level: "error", message: "No audio" },
    ],
  }).mockResolvedValueOnce({ ...job, job_id: "b" });
  const copy = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText: copy },
    configurable: true,
  });
  render(<App />);
  const log = await screen.findByRole("log");
  const toggle = screen.getByLabelText("Show debug logs");
  const search = screen.getByLabelText("Search logs");
  expect(toggle).not.toBeChecked();
  expect(log).not.toHaveTextContent("Edge split");
  expect(log).toHaveTextContent("Preparing audio");
  expect(log).toHaveTextContent("INFO · Chapter 1 · Edge chunk=1/2 chars=100");
  expect(log).toHaveTextContent("ERROR · No audio");
  fireEvent.click(toggle);
  expect(log).toHaveTextContent("DEBUG · Chapter 1 · Edge split chunks=2");
  for (const value of ["warning", "NO_AUDIO", "retry=1"]) {
    fireEvent.change(search, { target: { value } });
    expect(log.children).toHaveLength(1);
    expect(log).toHaveTextContent("WARNING · Chapter 1 · Edge retry=1/5 code=no_audio");
  }
  await click("Copy logs");
  expect(copy).toHaveBeenCalledWith("#6 · WARNING · Chapter 1 · Edge retry=1/5 code=no_audio");
  expect(screen.getByText("Download .log")).toHaveAttribute("href", "/api/jobs/a/logs?download=true");
  expect(api.detail).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("link", { name: "Retry job b" }));
  expect(await screen.findByRole("log")).toHaveTextContent("Preparing audio");
  expect(screen.getByLabelText("Search logs")).toHaveValue("");
  expect(screen.getByLabelText("Show debug logs")).not.toBeChecked();
});

it.each([
  ["audio_tools_unavailable", "Check the FFmpeg installation"],
  ["stale_plan", "Inspect the book again"],
])("preserves the more specific %s guidance in the summary and copied logs", async (code, advice) => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  const diagnostic = { code: "planning_failed", stage: "planning", retryable: false, chapter_idx: null };
  vi.mocked(api.detail).mockResolvedValue({
    ...job,
    status: "failed",
    error_code: code,
    diagnostics: [diagnostic],
    logs: [...job.logs, { seq: 4, chapter_idx: null, message: "failed", diagnostic }],
  });
  const copy = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText: copy },
    configurable: true,
  });
  render(<App />);
  expect(await screen.findByRole("alert")).toHaveTextContent(advice);
  expect(document.body).not.toHaveTextContent("Check the book preview and settings");
  fireEvent.change(screen.getByLabelText("Search logs"), { target: { value: code } });
  const log = screen.getByRole("log");
  expect(log).toHaveTextContent(advice);
  expect(log).toHaveTextContent("planning_failed");
  expect(log).not.toHaveTextContent("Preparing audio");
  await click("Copy logs");
  expect(copy).toHaveBeenCalledWith(log.textContent);
});

it("explains failed chapters and separates paid retry from changing settings", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  const diagnostic = { code: "timeout", stage: "synthesis", retryable: true, chapter_idx: 2 };
  vi.mocked(api.detail).mockResolvedValue({
    ...job,
    error_code: "conversion_partial",
    diagnostics: [diagnostic, { ...diagnostic, chapter_idx: 4 }],
    diagnostics_truncated: true,
    logs_truncated: true,
    logs: [{ seq: 7, chapter_idx: 2, message: "chapter_failed", diagnostic }],
  });
  render(<App />);
  const report = await screen.findByRole("alert");
  expect(report).toHaveTextContent("Speech synthesis · Chapters 2, 4");
  expect(report).toHaveTextContent("The provider timed out");
  expect(report).toHaveTextContent("Only recent failures are shown");
  expect(screen.getByText(/Retry keeps the same settings/)).toHaveTextContent("may incur charges");
  expect(screen.getByText(/Reuse settings to/)).toHaveTextContent("new quote");
  expect(screen.getByText(/Only recent log entries/)).toBeVisible();
  expect(screen.getByRole("log")).toHaveTextContent("timeout");
  expect(screen.getByRole("log")).toHaveTextContent("The provider timed out");
});

it("localizes diagnostics without guessing language or exposing unknown fields", async () => {
  localStorage.setItem("eta_lang", "zh");
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  const diagnostic = { code: "synthesis_failed", stage: "synthesis", retryable: false, chapter_idx: 2 };
  const unsafe = { ...diagnostic, code: "sk-CANARY" };
  vi.mocked(api.detail).mockResolvedValue({
    ...job,
    diagnostics: [
      diagnostic,
      { code: "packaging_failed", stage: "packaging", retryable: false, chapter_idx: null },
      unsafe,
      { ...diagnostic, stage: "sk-CANARY" },
    ],
    logs: [{ seq: 7, chapter_idx: 2, message: "chapter_failed", diagnostic: unsafe }],
  });
  render(<App />);
  const report = await screen.findByRole("alert");
  expect(report).toHaveTextContent("语音合成 · 第 2 章");
  expect(report).toHaveTextContent("具体原因未知");
  expect(report).toHaveTextContent("M4B");
  expect(report).not.toHaveTextContent("语言");
  expect(document.body).not.toHaveTextContent("sk-CANARY");
  expect(screen.getByLabelText("显示调试日志")).not.toBeChecked();
});

it("falls back to the job error when older jobs have no diagnostics", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue({ ...job, error_code: "conversion_partial" });
  render(<App />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Conversion incomplete");
  expect(screen.getByText(/Retry keeps the same settings/)).toBeVisible();
});

it("quotes and submits only listed retry chapters unless the original scope is requested", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue({
    ...job, parent_job_id: "parent", chapters: [job.chapters[1]],
    config: { ...job.config, chapter_indices: [2] },
  });
  const price = vi.spyOn(api, "retryQuote").mockResolvedValue(quote);
  const retry = vi.spyOn(api, "retry").mockResolvedValue({ ...job, job_id: "child" });
  render(<App />);
  await click("retry");
  const start = () => screen.findByRole("button", { name: "Start retry" });
  await start();
  expect(price.mock.calls.at(-1)?.[1]).toEqual({ chapter_indices: [2] });
  fireEvent.click(screen.getByLabelText(/I accept/));
  await click("Restore original job scope");
  expect(await screen.findByText(/may include chapters not listed here/)).toBeVisible();
  expect(await screen.findByRole("button", { name: "Retry original job scope" })).toBeDisabled();
  expect(price.mock.calls.at(-1)?.[1]).toEqual({ chapter_indices: null });
  await click("Select all listed chapters");
  expect(await start()).toBeDisabled();
  expect(price.mock.calls.at(-1)?.[1]).toEqual({ chapter_indices: [2] });
  fireEvent.click(screen.getByLabelText(/I accept/));
  await click("Start retry");
  await waitFor(() => expect(retry).toHaveBeenCalled());
  expect(retry.mock.calls[0][1]).toMatchObject({ chapter_indices: [2] });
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
    { chapter_indices: [1, 2] },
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

function liveLogs() {
  const stream = Object.assign(new EventTarget(), { close: vi.fn() });
  vi.stubGlobal(
    "EventSource",
    class {
      constructor() {
        return stream;
      }
    },
  );
  return stream;
}

const running = {
  ...job,
  status: "running" as const,
  phase: "synthesizing",
  failed_chapters: 0,
  chapters: [job.chapters[0], { idx: 2, title: "Two", status: "started" }],
  logs: [
    { seq: 2, chapter_idx: 1, message: "sample", progress: { chars_per_second: 12.5, eta_seconds: 5 } },
    { seq: 3, chapter_idx: 2, message: "heartbeat", waiting: { stage: "tts_request", elapsed_seconds: 30 } },
  ],
};

it("uses live character progress and falls back to chapter counts for legacy samples", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue(running);
  const stream = liveLogs();
  render(<App />);
  const bar = await screen.findByRole("progressbar");
  const sample = { chars_per_second: 20, eta_seconds: 9 };
  let seq = running.last_seq;
  function update(percent?: number) {
    act(() => {
      stream.dispatchEvent(new MessageEvent("log", {
        data: JSON.stringify({ job_id: "a", seq: ++seq, chapter_idx: 2, message: "sample",
          progress: { ...sample, percent } }),
      }));
    });
  }
  update(12.5);
  expect(bar).toHaveAttribute("value", "12.5");
  expect(bar).toHaveAttribute("max", "100");
  expect(bar.parentElement).toHaveTextContent("12.5%");
  update();
  expect(bar).toHaveAttribute("value", "1");
  expect(bar).toHaveAttribute("max", "2");
  expect(bar.parentElement).toHaveTextContent("50%");
});

it("restores synthesis estimates and scoped waits from history and updates them over SSE", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue(running);
  const stream = liveLogs();
  let seq = running.last_seq;
  function send(type: string, fields: object) {
    act(() => {
      stream.dispatchEvent(new MessageEvent(type, {
        data: JSON.stringify({ job_id: "a", seq: ++seq, ...fields }),
      }));
    });
  }
  render(<App />);
  const log = await screen.findByRole("log");
  const summary = screen.getByRole("progressbar").closest("section")!;
  expect(summary).toHaveTextContent("50%");
  expect(summary).toHaveTextContent("12.5 chars/s");
  expect(summary).not.toHaveTextContent("Estimated synthesis remaining");
  expect(summary).toHaveTextContent("Chapter 2 · TTS request · Waiting 30s");
  send("log", { chapter_idx: 1, message: "unknown", progress: { chars_per_second: null, eta_seconds: null } });
  expect(summary).not.toHaveTextContent(/chars\/s|Estimated/);
  expect(summary).toHaveTextContent("Waiting 30s");
  send("log", { chapter_idx: 2, level: "info", message: "next" });
  expect(summary).not.toHaveTextContent("Waiting");
  send("log", { chapter_idx: 2, message: "sample", progress: { chars_per_second: 20, eta_seconds: 9 } });
  expect(summary).toHaveTextContent("20 chars/s");
  expect(summary).toHaveTextContent("Estimated synthesis remaining 9s");
  send("log", { chapter_idx: 2, message: "still", waiting: { stage: "encoding", elapsed_seconds: 60 } });
  expect(summary).toHaveTextContent("Audio encoding · Waiting 1m");
  expect(summary).toHaveTextContent("20 chars/s");
  expect(summary).not.toHaveTextContent("Estimated synthesis remaining");
  send("chapter_skipped", { chapter_idx: 2 });
  expect(summary).toHaveTextContent("100%");
  expect(summary).not.toHaveTextContent(/Estimated|Waiting/);
  send("log", { chapter_idx: null, message: "packing", waiting: { stage: "packaging", elapsed_seconds: 45 } });
  expect(summary).toHaveTextContent("M4B packaging · Waiting 45s");
  send("log", { chapter_idx: null, message: "packed" });
  expect(summary).not.toHaveTextContent("Waiting");
  expect(log).toHaveTextContent("#3 · Chapter 2 · heartbeat");
  expect(log).toHaveTextContent("#9 · packing");
  expect(log.children).toHaveLength(8);
});

it("requires fresh progress after a parallel chapter stops waiting", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue({
    ...running,
    completed_chapters: 0,
    chapters: running.chapters.map(c => ({ ...c, status: "running" })),
    logs: [...running.logs, {
      seq: 4, chapter_idx: 1, message: "parallel sample",
      progress: { chars_per_second: 18, eta_seconds: 4 },
    }],
    last_seq: 4,
  });
  const stream = liveLogs();
  render(<App />);
  await screen.findByRole("log");
  const summary = screen.getByRole("progressbar").closest("section")!;
  expect(summary).toHaveTextContent("18 chars/s");
  expect(summary).toHaveTextContent("Waiting 30s");
  expect(summary).not.toHaveTextContent("Estimated synthesis remaining");
  act(() => {
    stream.dispatchEvent(new MessageEvent("log", {
      data: JSON.stringify({ job_id: "a", seq: 5, chapter_idx: 2, message: "next" }),
    }));
  });
  expect(summary).not.toHaveTextContent(/Waiting|Estimated/);
  expect(summary).toHaveTextContent("18 chars/s");
});

it.each(["refresh", "SSE"])("keeps ETA hidden after a parallel wait leaves the log window on %s", async (mode) => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  const samples = Array.from({ length: 500 }, (_, i) => ({ ...running.logs[0], seq: i + 4 }));
  vi.mocked(api.detail).mockResolvedValue({
    ...running,
    completed_chapters: 0,
    chapters: running.chapters.map(c => ({ ...c, status: mode === "refresh" ? "started" : "running" })),
    logs: mode === "refresh" ? samples : [running.logs[1], ...samples.slice(0, -1)],
    logs_truncated: mode === "refresh",
    last_seq: mode === "refresh" ? 503 : 502,
  });
  const stream = liveLogs();
  const send = (entry: object) => act(() => {
    stream.dispatchEvent(new MessageEvent("log", {
      data: JSON.stringify({ job_id: "a", ...entry }),
    }));
  });
  render(<App />);
  await screen.findByRole("log");
  const summary = screen.getByRole("progressbar").closest("section")!;
  if (mode === "SSE") send(samples[499]);
  expect(summary).toHaveTextContent("12.5 chars/s");
  expect(summary).not.toHaveTextContent("Estimated synthesis remaining");
  send({ ...running.logs[1], seq: 504 });
  expect(summary).toHaveTextContent("Waiting 30s");
  send({ chapter_idx: 2, seq: 505, message: "next" });
  expect(summary).not.toHaveTextContent(/Waiting|Estimated/);
  send({ ...samples[0], seq: 506 });
  expect(summary).toHaveTextContent("Estimated synthesis remaining 5s");
});

it("clears a book wait as soon as the first chapter starts, without interpreting legacy text", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue({
    ...running,
    completed_chapters: 0,
    phase: "parsing",
    chapters: job.chapters.map((c) => ({ ...c, status: "pending" })),
    logs: [
      { seq: 2, chapter_idx: null, message: "Progress chars_per_second=10 eta=55s" },
      { seq: 3, chapter_idx: null, message: "busy", waiting: { stage: "planning", elapsed_seconds: 30 } },
    ],
  });
  const stream = liveLogs();
  render(<App />);
  await screen.findByRole("log");
  expect(document.body).toHaveTextContent("Preparation · Waiting 30s");
  act(() => {
    stream.dispatchEvent(new MessageEvent("chapter_started", {
      data: JSON.stringify({ job_id: "a", seq: 4, chapter_idx: 1 }),
    }));
  });
  expect(document.body).not.toHaveTextContent(/Waiting|Estimated|chars\/s/);
});

it("localizes waits and suppresses stale estimates and waits on terminal refresh", async () => {
  localStorage.setItem("eta_lang", "zh");
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  const weighted = {
    ...running,
    logs: [
      { ...running.logs[0], progress: { chars_per_second: 12.5, eta_seconds: 5, percent: 23.4 } },
      running.logs[1],
    ],
  };
  vi.mocked(api.detail).mockResolvedValueOnce(weighted).mockResolvedValue({ ...weighted, status: "failed" });
  const stream = liveLogs();
  render(<App />);
  await screen.findByRole("log");
  expect(screen.getByRole("progressbar")).toHaveAttribute("value", "23.4");
  expect(document.body).toHaveTextContent("12.5 字符/秒");
  expect(document.body).not.toHaveTextContent("预计剩余合成时间");
  expect(document.body).toHaveTextContent("第 2 章 · 语音合成请求 · 已等待 30 秒");
  await act(async () => {
    stream.dispatchEvent(new MessageEvent("job_status", {
      data: JSON.stringify({ job_id: "a", seq: 4, status: "failed" }),
    }));
  });
  expect(screen.getByRole("progressbar").parentElement).toHaveTextContent("50%");
  expect(document.body).not.toHaveTextContent(/预计剩余|已等待/);
  expect(screen.getByRole("log")).toHaveTextContent("#3");
});

it("bounds live logs, renders messages as text and disconnects on route changes", async () => {
  history.replaceState(null, "", "/jobs/a");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.detail).mockResolvedValue({
    ...job,
    status: "running",
    allowed_actions: ["cancel"],
  });
  const stream = liveLogs();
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
  expect(screen.getByText(/Only recent log entries/)).toBeVisible();
  act(() => {
    stream.dispatchEvent(new MessageEvent("log", {
      data: JSON.stringify({
        job_id: "a", seq: 505, message: "chapter_failed", chapter_idx: 2,
        diagnostic: { code: "no_audio", stage: "synthesis", retryable: false, chapter_idx: 2 },
      }),
    }));
  });
  expect(log).toHaveTextContent("The provider returned no audio");
  expect(screen.getByRole("alert")).toHaveTextContent("Speech synthesis · Chapter 2");
  act(() => {
    stream.dispatchEvent(new MessageEvent("log", {
      data: JSON.stringify({
        job_id: "a", seq: 506, message: "FFmpeg encode", chapter_idx: 3, level: "debug",
      }),
    }));
  });
  expect(log).not.toHaveTextContent("FFmpeg encode");
  fireEvent.click(screen.getByLabelText("Show debug logs"));
  expect(log.lastChild).toHaveTextContent("DEBUG · Chapter 3 · FFmpeg encode");
  expect(screen.queryByText(/Retry keeps the same settings/)).toBeNull();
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
  expect(screen.getByText("Max chapter characters").nextElementSibling).toHaveTextContent("12000");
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
  expect(screen.getByLabelText("Max chapter characters")).toHaveValue(12000);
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
