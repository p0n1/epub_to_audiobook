import { useState } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { api } from "./api/client";
import type { Choices, Provider } from "./api/types";
import { field, provider } from "./fixtures";
import { defaults, SchemaForm, submitted } from "./SchemaForm";

function TestForm({ p }: { p: Provider }) {
  const [values, setValues] = useState(() => defaults(p));
  return (
    <>
      <SchemaForm provider={p} values={values} setValues={setValues} />
      <pre data-testid="options">{JSON.stringify(submitted(p, values))}</pre>
    </>
  );
}
const options = () => JSON.parse(screen.getByTestId("options").textContent!);
const change = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
it.each(["openai", "gemini"])("labels %s language as text segmentation", (id) => {
  const fields = [field("language", { default: "en-US" })];
  render(<TestForm p={{ ...provider, id, options_schema: { version: 1, fields } }} />);
  expect(screen.getByLabelText("Text segmentation language")).toHaveValue("en-US");
  expect(screen.queryByText("Narration language")).toBeNull();
});
it("renders an unknown schema, keeps typed values and omits managed and hidden inputs", () => {
  const fields = [
    field("mode", { default: "on", enum: ["on", "off"] }),
    field("notes", { visible_if: { mode: ["on"] }, widget: "textarea" }),
    field("custom", {
      widget: "combobox",
      enum: ["listed"],
      allow_custom: true,
    }),
    field("enabled", { type: "boolean", default: false }),
    field("pitch", { type: "number", widget: "slider", step: 0.1 }),
    field("host", { server_managed: true, value: "<script>bad</script>" }),
    field("version", { read_only: true, value: "v1" }),
  ];
  render(
    <TestForm p={{ ...provider, options_schema: { version: 1, fields } }} />,
  );
  change("notes", "hidden later");
  change("custom", "unlisted");
  change("pitch slider", "1.5");
  fireEvent.click(screen.getByLabelText("enabled"));
  expect(screen.getByText("<script>bad</script>")).toBeVisible();
  expect(options()).toEqual({
    mode: "on",
    custom: "unlisted",
    pitch: 1.5,
    enabled: true,
    notes: "hidden later",
  });
  change("mode", "off");
  expect(screen.queryByLabelText("notes")).toBeNull();
  expect(options()).not.toHaveProperty("notes");
});
it("aborts and rejects superseded cascades, clears descendants and retains numeric IDs", async () => {
  const pending = new Map<string, (choices: Choices) => void>();
  const mock = vi
    .spyOn(api, "choices")
    .mockImplementation(
      (_, source, params) =>
        new Promise((resolve) => pending.set(source + params, resolve)),
    );
  const fields = [
    field("language", { enum: ["en", "fr", "de"], default: "en" }),
    field("voice", { choices: { source: "voices", depends_on: ["language"] } }),
    field("speaker", {
      type: "integer",
      widget: "slider",
      choices: { source: "speakers", depends_on: ["voice"] },
    }),
  ];
  render(
    <TestForm p={{ ...provider, options_schema: { version: 1, fields } }} />,
  );
  async function resolve(key: string, value: string | number) {
    await waitFor(() => expect(pending.has(key)).toBe(true));
    await act(async () =>
      pending.get(key)!({
        items: [{ value, label: String(value) }],
        default: value,
        source: "fallback",
        warning_code: "discovery_failed",
        revision: "1",
      }),
    );
  }
  await resolve("voiceslanguage=en", "Alice");
  await resolve("speakersvoice=Alice", 0);
  expect(options().speaker).toBe(0);
  change("Narration language", "fr");
  change("Narration language", "de");
  expect(options()).toEqual({ language: "de" });
  expect(mock.mock.calls[2][3].aborted).toBe(true);
  await resolve("voiceslanguage=de", "Hans");
  await resolve("voiceslanguage=fr", "Late");
  await resolve("speakersvoice=Hans", 7);
  expect(options()).toEqual({ language: "de", voice: "Hans", speaker: 7 });
  expect(screen.getAllByText(/Using backup choices/)).toHaveLength(2);
  expect(screen.queryByText("Late")).toBeNull();
});

it("restores the numeric default after a reset while a dependency stays hidden", () => {
  const fields = [
    field("language", { enum: ["en", "fr"], default: "en" }),
    field("mode", { default: "local" }),
    field("voice", { visible_if: { mode: ["catalog"] } }),
    field("speaker", {
      type: "integer",
      required: true,
      default: 0,
      widget: "slider",
      choices: { source: "speakers", depends_on: ["language", "voice"] },
    }),
  ];
  render(
    <TestForm p={{ ...provider, options_schema: { version: 1, fields } }} />,
  );
  change("speaker", "2");
  change("Narration language", "fr");
  expect(options()).toEqual({ language: "fr", mode: "local", speaker: 0 });
});

it("keeps custom labels and descriptions in Chinese and excludes sensitive fields from preferences", async () => {
  const { I18nProvider } = await import("./i18n");
  const { remember, restore } = await import("./preferences");
  const { initialParse, initialOutput } = await import("./Settings");
  localStorage.setItem("eta_lang", "zh");
  const p: Provider = {
    ...provider,
    options_schema: {
      version: 1,
      fields: [
        field("custom", { label: "Texture", description: "Custom texture" }),
        field("api_key"),
        field("subscriptionKey"),
        field("auth_key"),
        field("passwd"),
        field("private_token"),
        field("managed", { server_managed: true, value: "test" }),
        field("volume", { type: "integer", min: 0, max: 5, default: 1 }),
      ],
    },
  };
  render(
    <I18nProvider>
      <TestForm p={p} />
    </I18nProvider>,
  );
  expect(screen.getByLabelText("Texture")).toBeVisible();
  expect(screen.getByText("Custom texture")).toBeVisible();
  remember(
    p,
    {
      custom: "soft",
      api_key: "secret",
      subscriptionKey: "secret",
      auth_key: "secret",
      passwd: "secret",
      private_token: "secret",
      managed: "secret",
      volume: 100,
    },
    initialParse,
    initialOutput,
    1,
  );
  expect(localStorage.getItem("eta_studio_prefs_v1")).not.toContain("secret");
  expect(restore([p]).values).toEqual({
    custom: "soft",
    volume: 1,
    managed: "test",
  });
  localStorage.clear();
});

it("never includes secret dependencies in a choice URL", () => {
  const choices = vi.spyOn(api, "choices");
  const fields = [
    field("api_key"),
    field("voice", { choices: { source: "voices", depends_on: ["api_key"] } }),
  ];
  render(
    <TestForm p={{ ...provider, options_schema: { version: 1, fields } }} />,
  );
  change("api_key", "sensitive");
  expect(screen.getByLabelText("api_key")).toHaveAttribute("type", "password");
  expect(choices).not.toHaveBeenCalled();
});

it("keeps manual settings when retrying a failed voice catalog", async () => {
  vi.spyOn(api, "choices")
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue({
      items: [{ value: "Kore", label: "Kore" }],
      default: "Kore",
      source: "catalog",
      warning_code: null,
      revision: "1",
    });
  const fields = [
    field("voice_name", {
      allow_custom: true,
      choices: { source: "voices", depends_on: [] },
    }),
    field("notes"),
  ];
  render(<TestForm p={{ ...provider, options_schema: { version: 1, fields } }} />);
  const retry = await screen.findByRole("button", { name: "Retry loading voices" });
  change("voice_name", "My voice");
  change("notes", "Keep this");
  fireEvent.click(retry);
  await screen.findByText("catalog");
  expect(options()).toEqual({ voice_name: "My voice", notes: "Keep this" });
});

it("shows the full voice catalog, filters edits and accepts custom voices", async () => {
  const voices = [
    "Kore",
    "Puck",
    ...Array.from({ length: 28 }, (_, i) => "Voice " + i),
  ];
  vi.spyOn(api, "choices").mockResolvedValue({
    items: voices.map((value) => ({ value, label: value })),
    default: "Kore",
    source: "catalog",
    warning_code: null,
    revision: "1",
  });
  const fields = [
    field("voice", {
      default: "Kore",
      allow_custom: true,
      choices: { source: "voices", depends_on: [] },
    }),
  ];
  render(
    <TestForm p={{ ...provider, options_schema: { version: 1, fields } }} />,
  );
  const input = screen.getByRole("combobox", { name: "voice" });
  const toggle = screen.getByRole("button", { name: /Toggle voice options/ });
  expect(input).toHaveValue("Kore");
  fireEvent.click(toggle);
  expect(await screen.findAllByRole("option")).toHaveLength(30);
  expect(screen.getByRole("option", { selected: true })).toHaveTextContent(
    "Kore",
  );
  change("voice", "pU");
  expect(screen.getAllByRole("option")).toHaveLength(1);
  fireEvent.click(screen.getByRole("option", { name: "Puck" }));
  expect(options().voice).toBe("Puck");
  expect(screen.queryByRole("listbox")).toBeNull();
  change("voice", "Custom voice");
  expect(screen.queryByRole("option")).toBeNull();
  fireEvent.click(toggle);
  expect(screen.getAllByRole("option")).toHaveLength(30);
  fireEvent.blur(input);
  expect(input).toHaveAttribute("aria-expanded", "false");
  expect(options().voice).toBe("Custom voice");
});

it("navigates model suggestions with the keyboard and dismisses without committing", () => {
  const fields = [
    field("model", {
      default: "flash",
      enum: ["flash", "lite", "preview"],
      allow_custom: true,
      required: true,
      max_length: 128,
    }),
  ];
  render(
    <TestForm p={{ ...provider, options_schema: { version: 1, fields } }} />,
  );
  const input = screen.getByRole("combobox");
  expect(input).toBeRequired();
  expect(input).toHaveAttribute("maxlength", "128");
  const press = (key: string) => fireEvent.keyDown(input, { key });
  vi.spyOn(input, "getBoundingClientRect").mockReturnValue(
    new DOMRect(0, window.innerHeight - 65, 150, 38),
  );
  press("ArrowDown");
  const list = screen.getByRole("listbox");
  expect(list).toHaveClass("combo-list-up");
  expect(list.style.maxHeight).toContain(window.innerHeight - 73 + "px");
  vi.mocked(input.getBoundingClientRect).mockReturnValue(
    new DOMRect(0, 10, 150, 38),
  );
  fireEvent(window, new Event("resize"));
  expect(list).not.toHaveClass("combo-list-up");
  expect(input).toHaveAttribute(
    "aria-activedescendant",
    screen.getByRole("option", { name: "lite" }).id,
  );
  press("Enter");
  expect(options().model).toBe("lite");
  expect(screen.queryByRole("listbox")).toBeNull();
  press("ArrowUp");
  press("Escape");
  expect(options().model).toBe("lite");
  expect(screen.queryByRole("listbox")).toBeNull();
  change("model", "custom");
  change("model", "");
  expect(screen.getAllByRole("option")).toHaveLength(3);
});
