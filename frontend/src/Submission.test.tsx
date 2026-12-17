import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { api, intent } from "./api/client";
import { job, quote } from "./fixtures";
import {
  auth,
  book,
  chapters,
  click,
  failure,
  inspectBook,
  json,
  setupAppTest,
} from "./appTestHelpers";

beforeEach(setupAppTest);

it("rotates the UUID after a successful submission", async () => {
  const send = vi.fn(async (_key: string) => job);
  const submit = intent();
  await submit(send);
  await submit(send);
  expect(send.mock.calls[0][0]).not.toEqual(send.mock.calls[1][0]);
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
