import type { JobConfigSnapshot, Options, Provider } from "./api/types";
import { read, save } from "./i18n";
import { initialOutput, initialParse, modes, validChapterLimit } from "./Settings";
import { defaults, submitted, sensitive } from "./SchemaForm";

type Preferences = Omit<JobConfigSnapshot, "chapter_indices"> & {
  manualNarration?: boolean;
};
const key = "eta_studio_prefs_v1";
type Handoff = JobConfigSnapshot & { book_id: string };
let handoff: Handoff | undefined;
export function reuse(config?: Handoff) {
  handoff = config;
}

function safeOptions(provider: Provider, values: Options) {
  const options = submitted(provider, values);
  for (const field of provider.options_schema.fields) {
    if (sensitive(field)) delete options[field.key];
  }
  return options;
}
export function remember(
  provider: Provider,
  values: Options,
  parse: Preferences["parse"],
  output: Preferences["output"],
  worker_count: number,
  manualNarration = false,
) {
  const options = safeOptions(provider, values);
  // Automatic matches belong to the current book, never the next upload.
  if (!manualNarration && (provider.id === "edge" || provider.id === "azure")) {
    delete options.language;
    delete options.voice_name;
  }
  save(
    key,
    JSON.stringify({
      tts: { id: provider.id, options },
      manualNarration,
      parse,
      output,
      worker_count,
    }),
  );
}

export function restore(providers: Provider[], reset = false) {
  let prefs: Partial<Preferences> = {};
  if (!reset) {
    try {
      prefs = handoff ?? JSON.parse(read(key) ?? "{}") ?? {};
    } catch {
      /* Ignore malformed preferences. */
    }
  }
  const match = providers.find((p) => p.available && p.id === prefs.tts?.id);
  const provider = match ??
    providers.find((p) => p.available && p.id === "edge") ??
    providers.find((p) => p.available) ??
    providers[0];
  const values = defaults(provider);
  if (match && prefs.tts?.options) {
    const valid: Options = {};
    for (const f of provider.options_schema.fields) {
      const v = prefs.tts.options[f.key];
      if (typeof v !== (f.type === "integer" ? "number" : f.type)) continue;
      if (typeof v === "number") {
        if (
          !Number.isFinite(v) ||
          (f.type === "integer" && !Number.isSafeInteger(v)) ||
          v < (f.min ?? -Infinity) ||
          v > (f.max ?? Infinity)
        )
          continue;
        if (f.step) {
          const steps = (v - (f.min ?? 0)) / f.step;
          if (Math.abs(steps - Math.round(steps)) > 1e-7) continue;
        }
      }
      if (
        typeof v === "string" &&
        (v.length > (f.max_length ?? 32768) ||
          (!f.allow_custom && f.enum && !f.enum.includes(v)))
      )
        continue;
      valid[f.key] = v;
    }
    Object.assign(values, safeOptions(provider, { ...values, ...valid }));
  }
  const parse = { ...initialParse },
    output = { ...initialOutput };
  for (const k of Object.keys(modes) as (keyof typeof modes)[]) {
    const value = prefs.parse?.[k];
    if (value && (modes[k] as readonly string[]).includes(value))
      Object.assign(parse, { [k]: value });
  }
  for (const k of [
    "remove_endnotes",
    "remove_reference_numbers",
    "remove_urls",
  ] as const) {
    if (typeof prefs.parse?.[k] === "boolean") parse[k] = prefs.parse[k];
  }
  const limit = prefs.parse?.max_chapter_chars;
  if (limit != null && validChapterLimit(limit)) parse.max_chapter_chars = limit;
  const rules = prefs.parse?.search_and_replace_text;
  if (
    typeof rules === "string" &&
    rules.length <= 32768 &&
    rules.split("\n").length <= 100 &&
    rules.split("\n").every((line) => line.length <= 1024)
  )
    parse.search_and_replace_text = rules;
  for (const k of [
    "output_m4b",
    "output_text",
    "force_reencode_merge",
  ] as const) {
    if (typeof prefs.output?.[k] === "boolean") output[k] = prefs.output[k];
  }
  const template = prefs.output?.filename_template,
    rate = prefs.output?.m4b_bitrate;
  if (typeof template === "string" && template.length <= 200)
    output.filename_template = template;
  if (
    typeof rate === "string" &&
    /^\d{2,3}k$/.test(rate) &&
    parseInt(rate) >= 32 &&
    parseInt(rate) <= 320
  )
    output.m4b_bitrate = rate;
  const count = prefs.worker_count;
  // Older clients saved the default English voice even without a user edit.
  const manualNarration = !!match && !!(
    handoff || prefs.manualNarration ||
    (values.language && values.language !== "en-US") ||
    (values.voice_name && values.voice_name !== "en-US-GuyNeural")
  );
  return {
    provider,
    values,
    manualNarration,
    parse,
    output,
    workers: count && Number.isSafeInteger(count) && count > 0 ? count : 1,
    reused: !reset && !!handoff,
    matched: !!match,
    previous: reset ? undefined : handoff,
  };
}
