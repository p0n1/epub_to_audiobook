import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { api } from "./api/client";
import type { Inspection } from "./api/types";
import { field, job, provider, quote } from "./fixtures";
import {
  auth,
  book,
  chapters,
  click,
  failure,
  inspectBook,
  json,
  selectOption,
  setupAppTest,
} from "./appTestHelpers";

beforeEach(setupAppTest);

it("prefers available Edge on first use and reset, but remembers a paid provider choice", async () => {
  vi.spyOn(api, "status").mockResolvedValue(auth);
  vi.mocked(api.providers).mockResolvedValue({
    version: 1,
    providers: [
      { ...provider, id: "azure", display_name: "Azure" },
      { ...provider, id: "edge", display_name: "Edge" },
    ],
  });
  const first = render(<App />);
  expect(await screen.findByText("Edge")).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(screen.getByText("Azure"));
  first.unmount();
  render(<App />);
  expect(await screen.findByText("Azure")).toHaveAttribute("aria-pressed", "true");
  await click("Reset defaults");
  expect(screen.getByText("Edge")).toHaveAttribute("aria-pressed", "true");
});

function narration(id = "edge", language = "zh", suggestion = "zh-CN", hint: Partial<Inspection> = {}) {
  history.replaceState(null, "", "/books/b");
  vi.spyOn(api, "status").mockResolvedValue(auth);
  const fields = [
    field("language", { default: "en-US", enum: ["en-US", "zh-CN", "zh-TW", "ja-JP"] }),
    field("voice_name", { label: "Voice name", choices: { source: "voices", depends_on: ["language"] } }),
  ];
  vi.mocked(api.providers).mockResolvedValue({
    version: 1,
    providers: [{ ...provider, id, options_schema: { version: 1, fields } }],
  });
  vi.spyOn(api, "choices").mockImplementation(async (_, _source, params) => {
    const value = ({
      "zh-CN": "zh-CN-YunxiNeural",
      "zh-TW": "zh-TW-HsiaoChenNeural",
    })[params.get("language")!] ?? "en-US-GuyNeural";
    const items = [{ value, label: value }];
    if (params.get("language") === "en-US")
      items.push({ value: "en-US-JennyNeural", label: "Jenny" });
    return { items, default: value, source: "catalog", warning_code: null, revision: "1" };
  });
  const inspect = vi.spyOn(api, "inspect").mockImplementation(async (_, { tts }) => ({
    ...book, ...quote, chapters, total_chapters: 3, inspection_id: String(tts.options.language),
    book_language: language, language_source: "metadata" as const,
    suggested_language: tts.options.language === "en-US" ? suggestion : null,
    ...hint,
  }));
  const price = vi.spyOn(api, "quote").mockResolvedValue(quote);
  const create = vi.spyOn(api, "create").mockResolvedValue(job);
  return { inspect, price, create };
}

it.each(["edge", "azure"])("matches a Chinese book once on %s and permits returning to English", async (id) => {
  const { inspect, create } = narration(id);
  localStorage.setItem("eta_studio_prefs_v1", JSON.stringify({
    tts: { id, options: { language: "en-US", voice_name: "en-US-GuyNeural" } },
  }));
  const view = render(<App />);
  const accept = await screen.findByLabelText(/I accept/, {}, { timeout: 2500 });
  expect(screen.getByText(/Automatically selected zh-CN/)).toBeVisible();
  expect(screen.getByLabelText("Voice name")).toHaveValue("zh-CN-YunxiNeural");
  expect(inspect.mock.calls.map(([, req]) => req.tts.options.language)).toEqual(["en-US", "zh-CN"]);
  expect(localStorage.getItem("eta_studio_prefs_v1")).not.toContain("zh-CN");
  fireEvent.click(accept);
  await click("Switch narration to en-US");
  expect(screen.queryByText("Create audiobook")).toBeNull();
  expect(await screen.findByText("Create audiobook")).toBeDisabled();
  expect(screen.getByLabelText("Narration language")).toHaveValue("en-US");
  expect(screen.getByLabelText("Voice name")).toHaveValue("en-US-GuyNeural");
  expect(screen.getByText("Switch narration to zh-CN")).toBeVisible();
  view.unmount();
  render(<App />);
  expect(await screen.findByText("Switch narration to zh-CN")).toBeVisible();
  expect(inspect).toHaveBeenCalledTimes(4);
  expect(create).not.toHaveBeenCalled();
});

it("keeps non-Chinese suggestions advisory", async () => {
  narration("edge", "ja", "ja-JP");
  render(<App />);
  expect(await screen.findByText("Switch narration to ja-JP")).toBeVisible();
  expect(screen.getByLabelText("Narration language")).toHaveValue("en-US");
});

it("keeps the voice and omits suggestions for mixed Chinese and English text", async () => {
  const { inspect } = narration("edge", "zh", "zh-CN", { book_language_warning: "mixed" });
  render(<App />);
  expect(await screen.findByText(/mixes Chinese and English/)).toBeVisible();
  expect(screen.getByLabelText("Narration language")).toHaveValue("en-US");
  expect(screen.queryByText(/Switch narration|Automatically selected|Book language/)).toBeNull();
  expect(inspect).toHaveBeenCalledTimes(1);
  await click("Interface language");
  selectOption("中文");
  expect(screen.getByText(/中英混排/)).toBeVisible();
});

const conflict = {
  declared_language: "en",
  book_language_warning: "metadata_conflict",
  language_source: "text",
} as const;

it("explains a metadata conflict once after matching Chinese text and refreshing the quote", async () => {
  const { inspect, create } = narration("edge", "zh", "zh-CN", conflict);
  inspect.mockResolvedValueOnce({
    ...book, ...quote, chapters, total_chapters: 3, inspection_id: "original", book_language: "en",
  });
  render(<App />);
  fireEvent.click(await screen.findByLabelText(/I accept/));
  expect(screen.getByText("Create audiobook")).toBeEnabled();
  fireEvent.change(screen.getByLabelText("Footnotes"), { target: { value: "remove" } });
  expect(screen.queryByText("Create audiobook")).toBeNull();
  expect(await screen.findByLabelText(/I accept/, {}, { timeout: 2500 })).not.toBeChecked();
  expect(screen.getByText("Create audiobook")).toBeDisabled();
  expect(screen.getByText(/EPUB metadata says en/)).toHaveTextContent("Automatically selected zh-CN");
  expect(screen.queryByText(/Switch narration|may not match|Book language/)).toBeNull();
  expect(screen.getByLabelText("Voice name")).toHaveValue("zh-CN-YunxiNeural");
  await click("Undo automatic choice");
  expect(await screen.findByText("Switch narration to zh-CN")).toBeVisible();
  expect(screen.getByLabelText("Voice name")).toHaveValue("en-US-GuyNeural");
  expect(inspect.mock.calls.map(([, req]) => req.tts.options.language))
    .toEqual(["en-US", "en-US", "zh-CN", "en-US"]);
  expect(create).not.toHaveBeenCalled();
});

it("matches Traditional Chinese text when metadata is generic zh", async () => {
  narration("azure", "zh-Hant", "zh-TW", { declared_language: "zh", language_source: "text" });
  render(<App />);
  expect(await screen.findByText(/Book language · zh-Hant · Estimated from text/, {}, { timeout: 2500 })).toBeVisible();
  expect(screen.getByText(/Automatically selected zh-TW/)).toBeVisible();
  expect(screen.getByLabelText("Voice name")).toHaveValue("zh-TW-HsiaoChenNeural");
});

it.each(["unknown", "mixed"])("drops automatic narration when edited text becomes %s", async (reason) => {
  const { inspect, create } = narration();
  const original = inspect.getMockImplementation()!;
  inspect.mockImplementation(async (...args) => {
    const info = await original(...args);
    if (args[1].parse.footnote_mode !== "remove") return info;
    return reason === "mixed"
      ? { ...info, book_language_warning: "mixed", suggested_language: null }
      : { ...info, book_language: null, language_source: null, suggested_language: null };
  });
  render(<App />);
  fireEvent.click(await screen.findByLabelText(/I accept/, {}, { timeout: 2500 }));
  expect(screen.getByLabelText("Voice name")).toHaveValue("zh-CN-YunxiNeural");
  const notes = screen.getByLabelText("Footnotes");
  fireEvent.change(notes, { target: { value: "remove" } });
  expect(screen.queryByText("Create audiobook")).toBeNull();
  expect(await screen.findByLabelText(/I accept/, {}, { timeout: 2500 })).not.toBeChecked();
  expect(screen.getByLabelText("Voice name")).toHaveValue("en-US-GuyNeural");
  if (reason === "mixed") expect(screen.getByText(/mixes Chinese and English/)).toBeVisible();
  expect(screen.queryByText(/Automatically selected/)).toBeNull();
  fireEvent.change(notes, { target: { value: "keep" } });
  expect(await screen.findByText(/Automatically selected zh-CN/, {}, { timeout: 2500 })).toBeVisible();
  expect(inspect.mock.calls.map(([, req]) => req.tts.options.language))
    .toEqual(["en-US", "zh-CN", "en-US", "en-US", "zh-CN"]);
  expect(create).not.toHaveBeenCalled();
});

it("keeps an undo action without looping when changing the voice alone removes language evidence", async () => {
  const { inspect } = narration();
  const original = inspect.getMockImplementation()!;
  inspect.mockImplementation(async (...args) => {
    const info = await original(...args);
    return args[1].tts.options.language === "zh-CN" ? { ...info, book_language: null } : info;
  });
  render(<App />);
  expect(await screen.findByText(/earlier inspection/i, {}, { timeout: 2500 })).toBeVisible();
  expect(screen.getByLabelText("Voice name")).toHaveValue("zh-CN-YunxiNeural");
  await click("Undo automatic choice");
  expect(await screen.findByText("Switch narration to zh-CN")).toBeVisible();
  expect(screen.getByLabelText("Voice name")).toHaveValue("en-US-GuyNeural");
  expect(inspect.mock.calls.map(([, req]) => req.tts.options.language)).toEqual(["en-US", "zh-CN", "en-US"]);
});

it("rematches a different Chinese script after parsing changes, but keeps manual choices", async () => {
  const { inspect } = narration();
  const original = inspect.getMockImplementation()!;
  inspect.mockImplementation(async (...args) => {
    const info = await original(...args);
    return args[1].parse.footnote_mode === "keep" ? info : {
      ...info, book_language: "zh-Hant", suggested_language: info.suggested_language && "zh-TW",
    };
  });
  render(<App />);
  await screen.findByText(/Automatically selected zh-CN/, {}, { timeout: 2500 });
  const notes = screen.getByLabelText("Footnotes");
  fireEvent.change(notes, { target: { value: "inline" } });
  await screen.findByText(/Automatically selected zh-TW/, {}, { timeout: 2500 });
  expect(screen.getByLabelText("Voice name")).toHaveValue("zh-TW-HsiaoChenNeural");
  await click("Switch narration to en-US");
  await screen.findByText("Switch narration to zh-TW");
  fireEvent.change(screen.getByLabelText("Voice name"), { target: { value: "en-US-JennyNeural" } });
  fireEvent.change(notes, { target: { value: "keep" } });
  await screen.findByText("Switch narration to zh-CN");
  expect(screen.getByLabelText("Voice name")).toHaveValue("en-US-JennyNeural");
  expect(inspect.mock.calls.map(([, req]) => req.tts.options.language))
    .toEqual(["en-US", "zh-CN", "en-US", "zh-TW", "en-US", "en-US"]);
});

it("retries a failed matching voice request without restarting automatic matching", async () => {
  const { inspect } = narration();
  const choices = vi.mocked(api.choices).getMockImplementation()!;
  let attempts = 0;
  vi.mocked(api.choices).mockImplementation(async (...args) => {
    if (args[2].get("language") === "zh-CN" && ++attempts === 1)
      throw failure(503, "discovery_failed");
    return choices(...args);
  });
  render(<App />);
  expect(await screen.findByText("Could not load voices.")).toBeVisible();
  await waitFor(() => expect(screen.queryByText(/Waiting for a matching voice/)).toBeNull());
  expect(inspect).toHaveBeenCalledTimes(1);
  await click("Retry loading voices");
  await screen.findByText("Create audiobook", {}, { timeout: 2000 });
  expect(attempts).toBe(2);
  expect(inspect.mock.calls.at(-1)?.[1].tts.options).toMatchObject({
    language: "zh-CN", voice_name: "zh-CN-YunxiNeural",
  });
});

it("waits for the matching voice, then restores defaults for the next book", async () => {
  const { inspect } = narration();
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  const choices = vi.mocked(api.choices).getMockImplementation()!;
  vi.mocked(api.choices).mockImplementation(async (...args) => {
    if (args[2].get("language") === "zh-CN") await gate;
    return choices(...args);
  });
  render(<App />);
  await waitFor(() => expect(screen.getByLabelText("Narration language")).toHaveValue("zh-CN"));
  await act(() => new Promise<void>((done) => setTimeout(done, 420)));
  expect(inspect).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("Create audiobook")).toBeNull();
  release();
  expect(await screen.findByText("Create audiobook")).toBeDisabled();
  expect(inspect.mock.calls.at(-1)?.[1].tts.options.voice_name).toBe("zh-CN-YunxiNeural");
  fireEvent.click(screen.getByText("Change book"));
  expect(screen.getByLabelText("Narration language")).toHaveValue("en-US");
  await waitFor(() => expect(screen.getByLabelText("Voice name")).toHaveValue("en-US-GuyNeural"));
});

it("preserves a reused English narration setting even when it equals the default", async () => {
  narration("edge", "zh", "zh-CN", conflict);
  history.replaceState(null, "", "/jobs/a");
  vi.mocked(api.detail).mockResolvedValue({
    ...job,
    config: { ...job.config, tts: { id: "edge", options: { language: "en-US" } } },
  });
  render(<App />);
  await click("Reuse settings");
  expect(await screen.findByText("Switch narration to zh-CN")).toBeVisible();
  expect(screen.getByText(/EPUB metadata says en/)).toHaveTextContent("Chinese");
  expect(screen.getByLabelText("Narration language")).toHaveValue("en-US");
});

it("respects a manually chosen voice and requotes the same chapters on switching", async () => {
  const { inspect, price, create } = narration();
  render(<App />);
  const voice = await screen.findByLabelText("Voice name");
  await waitFor(() => expect(voice).toHaveValue("en-US-GuyNeural"));
  fireEvent.change(voice, { target: { value: "en-US-JennyNeural" } });
  fireEvent.click(await screen.findByLabelText("2"));
  expect(screen.getByText(/EPUB metadata/)).toHaveTextContent("zh");
  expect(screen.getByLabelText("Narration language")).toHaveValue("en-US");
  expect(screen.getByRole("button", { name: "Switch narration to zh-CN" })).toBeVisible();
  fireEvent.click(await screen.findByLabelText(/I accept/));
  expect(screen.getByText("Create audiobook")).toBeEnabled();
  await click("Interface language");
  selectOption("中文");
  expect(screen.getByLabelText("朗读语言")).toHaveValue("en-US");
  expect(screen.getByLabelText("声音")).toHaveValue("en-US-JennyNeural");
  expect(inspect).toHaveBeenCalledTimes(1);
  await click("切换朗读语言为 zh-CN");
  expect(screen.queryByText("创建有声书")).toBeNull();
  expect(create).not.toHaveBeenCalled();
  expect(await screen.findByText("创建有声书")).toBeDisabled();
  expect(screen.getByLabelText("声音")).toHaveValue("zh-CN-YunxiNeural");
  expect(screen.getByLabelText("2")).not.toBeChecked();
  expect(screen.queryByText("切换朗读语言为 zh-CN")).toBeNull();
  expect(price.mock.calls.at(-1)?.[1]).toMatchObject({
    chapter_indices: [1, 3], inspection_id: "zh-CN",
    tts: { options: { language: "zh-CN", voice_name: "zh-CN-YunxiNeural" } },
  });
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
  const limit = screen.getByLabelText("Max chapter characters");
  expect(limit).toHaveValue(null);
  for (const value of ["-1", "99", "1000001", "120.5"]) {
    fireEvent.input(limit, { target: { value } });
    expect(screen.getByText(/Enter a whole number/)).toBeInTheDocument();
    expect(screen.queryByText("Create audiobook")).toBeNull();
  }
  fireEvent.input(limit, { target: { value: "" } });
  expect(screen.queryByText(/Enter a whole number/)).toBeNull();
  fireEvent.input(limit, { target: { value: "120" } });
  const captions = screen.getByLabelText("Illustration captions");
  expect(captions).toHaveValue("keep");
  fireEvent.change(captions, { target: { value: "remove" } });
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
    parse: { footnote_mode: "inline", caption_mode: "remove", max_chapter_chars: 120 },
    acknowledge_cost: true,
  });
});

it("blocks incomplete chapter numbers until the input is truly cleared", async () => {
  history.replaceState(null, "", "/books/b");
  inspectBook();
  render(<App />);
  await screen.findByRole("button", { name: "Create audiobook" });
  fireEvent.click(screen.getByText("Text & pronunciation"));
  const limit = screen.getByLabelText<HTMLInputElement>("Max chapter characters");
  // jsdom cannot represent the browser's incomplete number editing buffer.
  const badInput = vi.spyOn(limit.validity, "badInput", "get");
  for (const data of ["-", "1e"]) {
    badInput.mockReturnValue(true);
    fireEvent.input(limit, { data, target: { value: "" } });
    expect(screen.getByText(/Enter a whole number/)).toBeInTheDocument();
    expect(screen.queryByText("Create audiobook")).toBeNull();
    badInput.mockReturnValue(false);
    fireEvent.input(limit, { inputType: "deleteContentBackward" });
    expect(screen.queryByText(/Enter a whole number/)).toBeNull();
  }
  await screen.findByRole("button", { name: "Create audiobook" });
  expect(vi.mocked(api.inspect).mock.calls.at(-1)?.[1].parse.max_chapter_chars).toBeNull();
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
