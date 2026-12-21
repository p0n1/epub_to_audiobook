"""Version 1 JSON contracts."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer

from audiobook_generator.config.general_config import normalize_m4b_bitrate


class Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, str_max_length=32768
    )


class Problem(Exception):
    def __init__(self, status, code, field=None):
        self.status = status
        self.code = code
        self.field = field
        super().__init__(code)


class Error(Model):
    code: str
    message: str
    field: str | None
    request_id: str
    retryable: bool


class ErrorResponse(Model):
    error: Error


class LoginRequest(Model):
    token: str = Field(min_length=1, max_length=4096)


class CredentialFieldStatus(Model):
    configured: bool
    source: Literal["unset", "stored", "env"]
    secret: bool
    value: str | None


class ProviderCredentialStatus(Model):
    configured: bool
    source: Literal["unset", "stored", "env", "mixed"]
    env_alias_configured: bool
    fields: dict[str, CredentialFieldStatus]


class CredentialsStatusResponse(Model):
    editable: bool
    readonly_reason: str | None
    providers: dict[str, ProviderCredentialStatus]


class UpdateCredentialsRequest(Model):
    provider: Literal["azure", "gemini", "openai"]
    values: dict[str, str] = Field(min_length=1, max_length=4, repr=False)


class ParseOptions(Model):
    title_mode: Literal["auto", "tag_text", "first_few"] = "auto"
    newline_mode: Literal["single", "double", "none"] = "double"
    footnote_mode: Literal["keep", "remove", "inline"] = "keep"
    max_chapter_chars: int | None = Field(default=None, ge=100, le=1000000)
    caption_mode: Literal["keep", "remove"] = "keep"
    zh_convert: Literal["none", "t2s", "s2t"] = "none"
    remove_endnotes: bool = False
    remove_reference_numbers: bool = False
    remove_urls: bool = False
    search_and_replace_text: str = ""

    @field_validator("search_and_replace_text")
    @classmethod
    def rules(cls, value):
        lines = value.splitlines()
        if len(lines) > 100 or any(len(line) > 1024 for line in lines):
            raise ValueError("Rules exceed limits")
        return "\n".join(lines).rstrip("\n")


class TTS(Model):
    id: Literal["edge", "azure", "openai", "piper", "gemini"] = "edge"
    options: dict[str, str | int | float | bool] = Field(
        default_factory=dict, max_length=24
    )


class OutputOptions(Model):
    output_m4b: bool = False
    output_text: bool = False
    m4b_bitrate: str = "64k"
    filename_template: str | None = Field(None, max_length=200)
    force_reencode_merge: bool = False
    _normalize = field_validator("m4b_bitrate")(normalize_m4b_bitrate)


class InspectRequest(Model):
    parse: ParseOptions = ParseOptions()
    tts: TTS = TTS()


ID = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
Indices = Annotated[
    list[Annotated[int, Field(ge=1, le=5000)]], Field(min_length=1, max_length=5000)
]


class Selection(Model):
    chapter_indices: Indices | None = None

    @field_validator("chapter_indices")
    @classmethod
    def normalize(cls, value):
        return sorted(set(value)) if value else value


class QuoteRequest(InspectRequest, Selection):
    inspection_id: ID | None = None
    output: OutputOptions = OutputOptions()


class CreateJobRequest(QuoteRequest):
    book_id: ID
    output_subdir: str | None = Field(None, max_length=100)
    worker_count: int = Field(1, ge=1)
    acknowledge_cost: bool = False
    quote_fingerprint: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


class JobLookupRequest(Model):
    parent_job_id: ID | None = None


class JobLookupResponse(Model):
    job_id: ID | None


class RetryJobRequest(Selection):
    acknowledge_cost: bool = False
    quote_fingerprint: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


class HealthResponse(Model):
    status: str
    ui_built: bool
    api_version: int = 1
    version: str | None = None
    ready: bool | None = None
    ffmpeg: bool | None = None
    ffprobe: bool | None = None
    opencc: bool | None = None
    active: int | None = None
    queued: int | None = None


class AuthStatusResponse(Model):
    auth_required: bool
    authenticated: bool
    csrf_token: str


class ChoiceSource(Model):
    source: str
    depends_on: list[str]


class OptionField(Model):
    key: str
    label: str
    description: str
    type: Literal["string", "integer", "number", "boolean"]
    widget: str
    required: bool
    default: str | int | float | bool | None
    enum: list[str] | None
    min: int | float | None
    max: int | float | None
    step: int | float | None
    max_length: int | None
    choices: ChoiceSource | None
    visible_if: dict[str, list[str]]
    allow_custom: bool
    server_managed: bool
    read_only: bool
    value: str | int | float | bool | None


class OptionsSchema(Model):
    version: Literal[1]
    fields: list[OptionField]


class FormatInfo(Model):
    value: str
    extension: str
    m4b_eligible: bool
    mime: str
    playable: bool


class ProviderInfo(Model):
    id: str
    display_name: str
    available: bool
    reason: str | None
    credentials: dict[str, bool]
    capabilities: dict
    formats: list[FormatInfo]
    options_schema: OptionsSchema


class ProviderCatalogResponse(Model):
    version: int = 1
    providers: list[ProviderInfo]


class Choice(Model):
    value: str | int
    label: str


class ChoicesResponse(Model):
    items: list[Choice]
    default: str | int | None
    source: Literal["live", "fallback", "catalog"]
    warning_code: str | None = None
    revision: str = "1"


class BookUploadResponse(Model):
    book_id: str
    size_bytes: int
    sha256: str
    book_title: str
    book_author: str
    cover_url: str | None


class BookSummary(Model):
    book_id: str
    book_title: str
    book_author: str
    size_bytes: int
    cover_url: str | None
    created_at: float


class Cost(Model):
    kind: Literal["free", "estimated", "unknown"]
    amount: float | None
    note: str


class Chapter(Model):
    idx: int
    title: str
    char_count: int
    text_preview: str


class QuoteResponse(Model):
    quote_fingerprint: str
    selected_count: int
    skipped_count: int
    billable_count: int
    total_chars: int
    billable_chars: int
    cost_estimate: Cost


class InspectionResponse(QuoteResponse):
    inspection_id: str
    book_id: str
    book_language: str | None
    language_source: Literal["metadata", "text"] | None
    suggested_language: str | None
    declared_language: str | None
    book_language_warning: Literal["mixed", "metadata_conflict"] | None
    book_title: str
    book_author: str
    cover_url: str | None
    chapters: list[Chapter]
    total_chapters: int


class ArtifactInfo(Model):
    artifact_id: str
    kind: str
    filename: str
    size_bytes: int
    sha256: str
    mime: str
    chapter_idx: int | None


class ChapterStatusInfo(Model):
    idx: int
    title: str
    status: str


Status = Literal[
    "queued",
    "running",
    "cancelling",
    "cancelled",
    "failed",
    "interrupted",
    "partial",
    "succeeded",
]
ACTIVE = ("queued", "running", "cancelling")


class JobSummary(Model):
    job_id: str
    book_id: str
    output_id: str
    parent_job_id: str | None
    parent_deleted: bool = False
    child_job_ids: list[str] = Field(default_factory=list)
    output_shared: bool = False
    status: Status
    created_at: float
    updated_at: float
    last_seq: int
    book_ready: bool
    error_code: str | None
    detail_url: str
    events_url: str
    book_title: str
    book_author: str
    cover_url: str | None
    output_subdir: str
    tts_id: str
    voice_name: str | None
    model_name: str | None
    output_format: str | None
    output_m4b: bool
    total_chapters: int
    completed_chapters: int
    skipped_chapters: int
    failed_chapters: int


class JobConfigSnapshot(Model):
    parse: ParseOptions
    tts: TTS
    output: OutputOptions
    worker_count: int
    chapter_indices: list[int]


class Diagnostic(Model):
    code: str
    stage: str
    retryable: bool
    chapter_idx: int | None
    subcode: str | None = None
    changed_fields: list[str] | None = None

    @model_serializer
    def serialize(self):
        value = {"code": self.code, "stage": self.stage, "retryable": self.retryable,
                 "chapter_idx": self.chapter_idx}
        if self.subcode is not None:
            value["subcode"] = self.subcode
        if self.changed_fields is not None:
            value["changed_fields"] = self.changed_fields
        return value


class SynthesisProgress(Model):
    chars_per_second: float | None
    eta_seconds: float | None
    percent: float | None = Field(None, ge=0, le=100, exclude_if=lambda value: value is None)


class SynthesisWait(Model):
    stage: str
    elapsed_seconds: float


class LogEntry(Model):
    progress: SynthesisProgress | None = None
    waiting: SynthesisWait | None = None
    seq: int
    created_at: float | None = None
    elapsed_seconds: float | None = Field(None, ge=0)
    chapter_idx: int | None = None
    message: str
    level: Literal["debug", "info", "warning", "error"] | None = None
    diagnostic: Diagnostic | None = None


class JobDetail(JobSummary):
    chapters: list[ChapterStatusInfo]
    artifacts: list[ArtifactInfo]
    phase: str
    counts: dict[str, int]
    allowed_actions: list[str]
    config: JobConfigSnapshot
    logs: list[LogEntry]
    logs_truncated: bool
    diagnostics: list[Diagnostic]
    diagnostics_truncated: bool
    quote: QuoteResponse
