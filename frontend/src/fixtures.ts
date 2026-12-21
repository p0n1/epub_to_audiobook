import { initialOutput, initialParse } from "./Settings";
import type {
  OptionField,
  Provider,
  Quote,
  Detail,
  CredentialsStatusResponse,
} from "./api/types";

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
  quote_fingerprint: "a".repeat(64),
  billable_chars: 80,
  billable_count: 2,
  total_chars: 80,
  skipped_count: 0,
  selected_count: 2,
  cost_estimate: { kind: "unknown", amount: null, note: "Prices vary" },
};
export const job: Detail = {
  book_title: "The Waves",
  book_author: "Virginia Woolf",
  cover_url: null,
  tts_id: "synthetic",
  voice_name: "River",
  model_name: "Wave",
  output_format: "mp3",
  output_m4b: true,
  total_chapters: 2,
  completed_chapters: 1,
  skipped_chapters: 0,
  failed_chapters: 1,
  config: {
    parse: {
      ...initialParse,
      max_chapter_chars: 12000,
      caption_mode: "keep",
      footnote_mode: "inline",
      search_and_replace_text: "abc == def",
    },
    tts: {
      id: "synthetic",
      options: {
        output_format: "mp3",
        voice_name: "River",
        model_name: "Wave",
      },
    },
    output: { ...initialOutput, output_m4b: true },
    worker_count: 3,
    chapter_indices: [1, 2],
  },
  logs: [
    { seq: 2, chapter_idx: null, message: "Preparing audio" },
    { seq: 3, chapter_idx: 1, message: "Rendering first chapter" },
  ],
  job_id: "a",
  book_id: "b",
  output_id: "o",
  parent_deleted: false,
  child_job_ids: [],
  output_shared: false,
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

export function credentials(): CredentialsStatusResponse {
  const unset = {
    configured: false,
    source: "unset" as const,
    env_alias_configured: false,
  };
  const key = {
    configured: false,
    source: "unset" as const,
    secret: true,
    value: null,
  };
  return {
    editable: true,
    readonly_reason: null,
    providers: {
      azure: {
        ...unset,
        fields: {
          MS_TTS_KEY: { ...key },
          MS_TTS_REGION: { ...key, secret: false },
        },
      },
      gemini: { ...unset, fields: { GEMINI_API_KEY: { ...key } } },
      openai: { ...unset, fields: { OPENAI_API_KEY: { ...key } } },
    },
  };
}
