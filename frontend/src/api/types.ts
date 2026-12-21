export interface Problem {
  code: string;
  message: string;
  field: string | null;
  request_id: string;
  retryable: boolean;
}
export interface Auth {
  auth_required: boolean;
  authenticated: boolean;
  csrf_token: string;
}
export interface Health {
  status: string;
  ui_built: boolean;
  api_version: number;
  version?: string;
  ready?: boolean;
  ffmpeg?: boolean;
  ffprobe?: boolean;
  opencc?: boolean;
  active?: number;
  queued?: number;
}
export type Value = string | number | boolean;
export type Options = Record<string, Value>;
export interface OptionField {
  key: string;
  label: string;
  description: string;
  type: "string" | "integer" | "number" | "boolean";
  widget: string;
  required: boolean;
  default: Value | null;
  enum: string[] | null;
  min: number | null;
  max: number | null;
  step: number | null;
  max_length: number | null;
  choices: { source: string; depends_on: string[] } | null;
  visible_if: Record<string, string[]>;
  allow_custom: boolean;
  server_managed: boolean;
  read_only: boolean;
  value: Value | null;
}
export interface Provider {
  id: string;
  display_name: string;
  available: boolean;
  reason: string | null;
  credentials: Record<string, boolean>;
  capabilities: Record<string, unknown>;
  formats: {
    value: string;
    extension: string;
    m4b_eligible: boolean;
    mime: string;
    playable: boolean;
  }[];
  options_schema: { version: 1; fields: OptionField[] };
}
export interface Choices {
  items: { value: string | number; label: string }[];
  default: string | number | null;
  source: "live" | "fallback" | "catalog";
  warning_code: string | null;
  revision: string;
}
export interface ParseOptions {
  title_mode: "auto" | "tag_text" | "first_few";
  newline_mode: "single" | "double" | "none";
  footnote_mode: "keep" | "remove" | "inline";
  max_chapter_chars?: number | null;
  caption_mode: "keep" | "remove";
  zh_convert: "none" | "t2s" | "s2t";
  remove_endnotes: boolean;
  remove_reference_numbers: boolean;
  remove_urls: boolean;
  search_and_replace_text: string;
}
export interface OutputOptions {
  output_m4b: boolean;
  output_text: boolean;
  m4b_bitrate: string;
  filename_template: string | null;
  force_reencode_merge: boolean;
}
export interface InspectRequest {
  parse: ParseOptions;
  tts: { id: string; options: Options };
}
export interface Selection {
  chapter_indices?: number[] | null;
}
export interface QuoteRequest extends InspectRequest, Selection {
  inspection_id?: string | null;
  output: OutputOptions;
}
export interface RetryRequest extends Selection {
  acknowledge_cost: boolean;
  quote_fingerprint?: string;
}
export interface CreateRequest extends QuoteRequest, RetryRequest {
  book_id: string;
  worker_count: number;
  output_subdir: string | null;
}
export interface Book {
  book_id: string;
  book_title: string;
  book_author: string;
  cover_url: string | null;
}
export interface Upload extends Book {
  size_bytes: number;
  sha256: string;
}
export interface Quote {
  quote_fingerprint: string;
  selected_count: number;
  skipped_count: number;
  billable_count: number;
  total_chars: number;
  billable_chars: number;
  cost_estimate: {
    kind: "free" | "estimated" | "unknown";
    amount: number | null;
    note: string;
  };
}
export interface Inspection extends Book, Quote {
  inspection_id: string;
  book_language?: string | null;
  declared_language?: string | null;
  book_language_warning?: "mixed" | "metadata_conflict" | null;
  language_source?: "metadata" | "text" | null;
  suggested_language?: string | null;
  total_chapters: number;
  chapters: {
    idx: number;
    title: string;
    char_count: number;
    text_preview: string;
  }[];
}
export const statuses = [
  "queued",
  "running",
  "cancelling",
  "cancelled",
  "failed",
  "interrupted",
  "partial",
  "succeeded",
] as const;
export type Status = (typeof statuses)[number];
export interface BookSummary extends Book {
  size_bytes: number;
  created_at: number;
}
export interface Job extends Book {
  output_subdir: string;
  tts_id: string;
  voice_name: string | null;
  model_name: string | null;
  output_format: string | null;
  output_m4b: boolean;
  total_chapters: number;
  completed_chapters: number;
  skipped_chapters: number;
  failed_chapters: number;
  job_id: string;
  output_id: string;
  parent_deleted: boolean;
  child_job_ids: string[];
  output_shared: boolean;
  parent_job_id: string | null;
  status: Status;
  created_at: number;
  updated_at: number;
  last_seq: number;
  book_ready: boolean;
  error_code: string | null;
  detail_url: string;
  events_url: string;
}
export interface Artifact {
  artifact_id: string;
  kind: string;
  filename: string;
  size_bytes: number;
  sha256: string;
  mime: string;
  chapter_idx: number | null;
}
export interface JobConfigSnapshot extends InspectRequest {
  output: OutputOptions;
  worker_count: number;
  chapter_indices: number[];
}
export interface Diagnostic {
  code: string;
  stage: string;
  retryable: boolean;
  chapter_idx: number | null;
  subcode?: string | null;
  changed_fields?: string[] | null;
}
export interface LogEntry {
  progress?: { chars_per_second: number | null; eta_seconds: number | null; percent?: number | null } | null;
  waiting?: { stage: string; elapsed_seconds: number } | null;
  seq: number;
  created_at?: number | null;
  elapsed_seconds?: number | null;
  chapter_idx: number | null;
  level?: "debug" | "info" | "warning" | "error" | null;
  message: string;
  diagnostic?: Diagnostic | null;
}
export interface Detail extends Job {
  chapters: { idx: number; title: string; status: string }[];
  artifacts: Artifact[];
  phase: string;
  counts: Record<string, number>;
  allowed_actions: string[];
  config: JobConfigSnapshot;
  logs: LogEntry[];
  logs_truncated?: boolean;
  diagnostics?: Diagnostic[];
  diagnostics_truncated?: boolean;
  quote: Quote;
}
export type JobEvent = { job_id: string; seq: number } & (
  | {
      type: "job_status";
      status: Status;
      book_ready?: boolean;
      error_code?: string | null;
      counts?: Record<string, number>;
    }
  | { type: "started"; chapter_idx: number | null }
  | {
      type:
        | "chapter_started"
        | "chapter_completed"
        | "chapter_skipped"
        | "chapter_failed";
      chapter_idx: number;
    }
  | ({ type: "log" } & LogEntry)
);
export type Reset = { action: "refetch" };

export type CredentialProviderId = "azure" | "gemini" | "openai";

export interface CredentialFieldStatus {
  configured: boolean;
  source: "unset" | "stored" | "env";
  secret: boolean;
  value: string | null;
}

export interface ProviderCredentialStatus {
  configured: boolean;
  source: CredentialFieldStatus["source"] | "mixed";
  env_alias_configured: boolean;
  fields: Record<string, CredentialFieldStatus>;
}

export interface CredentialsStatusResponse {
  editable: boolean;
  readonly_reason: string | null;
  providers: Record<CredentialProviderId, ProviderCredentialStatus>;
}

export interface UpdateCredentialsRequest {
  provider: CredentialProviderId;
  values: Record<string, string>;
}
