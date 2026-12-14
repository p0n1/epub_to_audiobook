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
  change("language", "fr");
  change("language", "de");
  expect(options()).toEqual({ language: "de" });
  expect(mock.mock.calls[2][3].aborted).toBe(true);
  await resolve("voiceslanguage=de", "Hans");
  await resolve("voiceslanguage=fr", "Late");
  await resolve("speakersvoice=Hans", 7);
  expect(options()).toEqual({ language: "de", voice: "Hans", speaker: 7 });
  expect(screen.getAllByText("discovery_failed")).toHaveLength(2);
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
  render(<TestForm p={{ ...provider, options_schema: { version: 1, fields } }} />);
  change("speaker", "2");
  change("language", "fr");
  expect(options()).toEqual({ language: "fr", mode: "local", speaker: 0 });
});
