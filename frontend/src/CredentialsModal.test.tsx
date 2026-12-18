import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { api } from "./api/client";
import { credentials, field, provider, quote } from "./fixtures";
import {
  auth,
  book,
  chapters,
  click,
  json,
  selectOption,
  setupAppTest,
} from "./appTestHelpers";

beforeEach(setupAppTest);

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
    await click("Interface language");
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
