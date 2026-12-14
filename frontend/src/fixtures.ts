import type { OptionField, Provider, Quote, Detail } from "./api/types";

export function field(
  key: string,
  extra: Partial<OptionField> = {},
): OptionField {
  return {
    key,
    label: key,
    description: "",
    type: "string",
    widget: "text",
    required: false,
    default: null,
    enum: null,
    min: null,
    max: null,
    step: null,
    max_length: null,
    choices: null,
    visible_if: {},
    allow_custom: false,
    server_managed: false,
    read_only: false,
    value: null,
    ...extra,
  };
}
export const provider: Provider = {
  id: "synthetic",
  display_name: "Test Narrator",
  available: true,
  reason: null,
  credentials: {},
  capabilities: {},
  formats: [
    {
      value: "mp3",
      extension: "mp3",
      playable: true,
      m4b_eligible: true,
      mime: "audio/mpeg",
    },
  ],
  options_schema: {
    version: 1,
    fields: [field("output_format", { enum: ["mp3", "raw"], default: "mp3" })],
  },
};
export const quote: Quote = {
  billable_chars: 80,
  billable_count: 2,
  total_chars: 80,
  skipped_count: 0,
  selected_count: 2,
  cost_estimate: { kind: "unknown", amount: null, note: "Prices vary" },
};
export const job: Detail = {
  job_id: "a",
  book_id: "b",
  output_id: "o",
  parent_job_id: null,
  status: "partial",
  created_at: 1,
  updated_at: 2,
  last_seq: 3,
  book_ready: false,
  error_code: null,
  events_url: "/api/jobs/a/events",
  detail_url: "/api/jobs/a",
  allowed_actions: ["retry", "delete"],
  output_subdir: "audio",
  phase: "partial",
  counts: { failed: 1, completed: 1 },
  quote,
  chapters: [
    { idx: 1, title: "<img src=x>", status: "completed" },
    { idx: 2, title: "Two", status: "failed" },
  ],
  artifacts: [
    {
      artifact_id: "first",
      filename: "one.wav",
      mime: "audio/wav",
      chapter_idx: 1,
      size_bytes: 36,
      kind: "audio",
      sha256: "sha",
    },
  ],
};
