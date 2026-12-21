# HTTP API for audiobook jobs

With the UI extra installed, start the server headless from the repository root.
Set a private token in the environment of both server and client.

```sh
export ETA_AUTH_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python -m audiobook_generator.server --host 127.0.0.1 --port 7860
```

Keep the loopback default for local automation. Binding to `0.0.0.0` exposes the
listener on every interface. Use authentication, TLS and restricted network
access, and configure `ETA_ALLOWED_HOSTS` for the external host and port.
Send `Authorization: Bearer <token>` without cookies or an Origin header.
Browser sessions and unauthenticated local writes require a matching Origin
and `X-ETA-CSRF` from `GET /api/auth/status` (`csrf_token`).

## Submit and download

The [Python example](../examples/submit_book.py) uses httpx. Edge sends text
online. For Calibre or an Audiobookshelf watch folder, choose a unique output
path in an existing directory. The script checks the download hash before
replacing that path. Polling stops after 3600 seconds by default. Set
`--poll-timeout` in seconds to change this limit. A timeout stops polling without cancelling the job.
Omit `--output` to leave chapter audio on the server.

```sh
python examples/submit_book.py book.epub --tts edge --output /library/book.m4b
```

For a Chinese book, pass the language and a matching Edge voice together.
This example sends the selected text to the online service.

```sh
python examples/submit_book.py book.epub --tts edge --language zh-CN --voice zh-CN-YunxiNeural
```

You can also call `submit_book` from Python.

```python
import httpx
from examples.submit_book import auth_headers, submit_book

with httpx.Client(base_url="http://127.0.0.1:7860", headers=auth_headers(), trust_env=False, timeout=120) as client:
    job = submit_book(client, "book.epub", output="book.m4b")
    print(job["job_id"], job["status"])
```

## Walk through a submission

Use Bash and jq. Stop on errors. Successful requests return 200 unless noted.

```bash
base=http://127.0.0.1:7860/api
api() {
  printf 'header = "Authorization: Bearer %s"\n' "$ETA_AUTH_TOKEN" |
    curl --fail-with-body -sS -K - "$@"
}
api "$base/health"
api "$base/providers"
book=$(api -F file=@book.epub "$base/books" | jq -er .book_id)  # 201
settings='{"tts":{"id":"edge","options":{}}}'
inspection=$(api --json "$settings" "$base/books/$book/inspect")
jq '.chapters[] | {idx,title,char_count}' <<<"$inspection"
plan=$(jq -cn --argjson s "$settings" --arg id "$(jq -er .inspection_id <<<"$inspection")" \
  '$s + {inspection_id:$id,chapter_indices:[1],output:{output_m4b:true}}')
quote=$(api --json "$plan" "$base/books/$book/quote")
jq '{billable_count,billable_chars,skipped_count,cost_estimate}' <<<"$quote"
```

Use the provider catalog to choose `tts.options` such as `language`,
`voice_name` and `output_format`. For example, use
`{"language":"zh-CN","voice_name":"zh-CN-YunxiNeural"}` for Mandarin with Edge.
Send the same `parse` and `tts` settings through inspection,
quote and creation. Include the inspection ID for a selection of one-based
indices. Omit `chapter_indices` for the whole book.

Set `parse.max_chapter_chars` to an integer from 100 to 1,000,000 to split oversized
EPUB chapters at paragraph boundaries. This is off by default. Split titles
end in `(part N)`, starting at 1. A single long paragraph stays intact even
if it exceeds the limit.

For EPUBs, `parse.caption_mode` accepts `keep` (default) or `remove`.
Both modes exclude recognized illustration captions and credits from chapter titles.
`remove` also omits them from narration, including illustration copyright lines.
Other front and back matter is unaffected by this setting.

The CLI and Studio can choose a Chinese voice automatically. API clients
control this choice themselves. Inspection returns `declared_language`
(normalized EPUB tag), `book_language` (best available hint),
`language_source` (`metadata` or `text`) and `suggested_language`.
`book_language_warning` can flag a conflict between the tag and the
sampled text (`metadata_conflict`) or Chinese and English passages (`mixed`).
For `mixed`, the hint may still contain the declared language. Show the
user a choice even if `suggested_language` is null. These fields can be
null and older servers may omit them.

An Edge or Azure language suggestion is advisory. To accept one, change the language, clear
any incompatible voice or choose a matching one, then inspect and quote
again before submitting.

Review the quote before submitting. Estimated and unknown costs require
explicit `acknowledge_cost:true` on submission (Python flag `--acknowledge-cost`).
The following request accepts only free synthesis.

```bash
key=$(python -c 'import uuid; print(uuid.uuid4().hex)')
body=$(jq -cn --argjson plan "$plan" --arg book "$book" \
  --arg fp "$(jq -er .quote_fingerprint <<<"$quote")" \
  '$plan + {book_id:$book,quote_fingerprint:$fp}')
api -H "Idempotency-Key: $key" --json "$body" "$base/jobs"  # 202
api -H "Idempotency-Key: $key" --json '{}' "$base/jobs/lookup"
```

Save the key and body before POST. After a timeout, lookup returns `job_id`
or null. If found, poll that job. Otherwise replay the identical request
with the same key. Changing the body under an accepted key gives 409 `idempotency_conflict`. On 409 `stale_quote`
(check `error.code`), quote again, review the cost and submit the new
fingerprint with a fresh key. Reinspect if the inspection expired.

## Monitor, download and retry

Job detail includes `diagnostics`. Each entry gives a stable `code`, a
`stage`, a one-based `chapter_idx` (null for a job-wide failure), and a
`retryable` hint. For example, a request that timed out during chapter 2
can produce the following entry.

```json
{"code":"timeout","stage":"synthesis","chapter_idx":2,"retryable":true}
```

Use the [diagnostic guide](troubleshooting.md#a-chapter-failed-or-the-m4b-is-missing)
to choose a recovery step. A retry hint never authorizes spending. Keep
handling the existing `status` and `error_code` fields for historical jobs
and failures without detailed diagnostics.

The job detail retains up to 50 recent diagnostics separately from its
500-entry log view. Check `diagnostics_truncated` and `logs_truncated`
before treating either list as complete. A log entry or SSE `log` event may
carry a `diagnostic` object. Download `GET /api/jobs/{job_id}/logs` for
the retained history. The download marks any pruned history explicitly.

New entries in job history and SSE `log` events include `created_at` in
Unix seconds. Chapter completion, failure and skip entries can also include
`elapsed_seconds` measured by the worker. Both fields can be null or absent
on older entries. Use `seq` for ordering and replay. Synthesis details can include
`level` (`debug`, `info`, `warning` or `error`). It may be null or absent
for lifecycle events and older jobs. Treat `message` as display text.
Use the structured diagnostics and job status to make recovery decisions.
A warning about a retry can appear in a successful job. If the worker
cannot keep up with the log volume, it marks gaps in synthesis details
and continues reporting chapter status and failures.

The job detail and SSE `log` events can also carry two optional objects.
Both may be null or absent on earlier jobs and unrelated entries.

- `progress` contains `chars_per_second` and `eta_seconds` for synthesis.
  Either value can be null while there is insufficient data. Updates arrive
  at chapter boundaries and after successful chunks within long chapters
  for providers that report them. Optional `percent` (0–100) weights progress
  by selected characters, including reused chapters. Reused characters do
  not contribute to speed or ETA. Failed chapters lose their partial credit.
  For older logs without `percent`, use completed and skipped chapter counts.
  Use job status to determine completion, including packaging and publication.
- `waiting` contains `stage` and `elapsed_seconds` for a long operation.
  Use `chapter_idx` to distinguish concurrent workers. A null chapter
  refers to a book-wide operation. Clear a wait on subsequent progress
  for the same chapter or when the job finishes.

Use these fields for custom progress displays. The terminal prints
`seq` to help match stored messages within each job.

- Poll `GET /api/jobs/{job_id}` while `status` is `queued`, `running` or
  `cancelling`. Terminal states are `succeeded`, `partial`, `failed`,
  `cancelled` and `interrupted`.
- Stream SSE with `curl -N` and the bearer header at
  `GET /api/jobs/{job_id}/events`. Resume with `Last-Event-ID` or
  `?after_seq=42`. A cursor at the end of a terminal job returns 204.
  Refetch job detail on a reset event.
- List `GET /api/jobs/{job_id}/artifacts`. Use the `artifact_id` of the
  `m4b` entry with `GET /api/jobs/{job_id}/artifacts/{artifact_id}?download=true`.
  Check `sha256` before publication. The ZIP route is `GET /api/jobs/{job_id}/archive.zip`.
- POST `{"chapter_indices":[1]}` to `/api/jobs/{job_id}/retry/quote` for a
  failed chapter. Retry indices must be a subset of the original selection.
  Send the same selection plus the new `quote_fingerprint` and any required cost acknowledgement to
  `POST /api/jobs/{job_id}/retry` with a fresh `Idempotency-Key` (202).
  Omitting `chapter_indices` or sending `null` restores the original
  selection, even when the parent retried just one chapter. This can
  increase the number of billable chapters. To keep a retry limited to
  chapter 2, send `{"chapter_indices":[2]}` to both endpoints.
  For retry lookup send `{"parent_job_id":"<job_id>"}` and the retry key
  to the lookup route.

### Cancel a job

`POST /api/jobs/{job_id}/cancel` requests cancellation of the identified job and returns the job summary (`200`). The response follows the same job-summary schema as `GET /api/jobs/{job_id}`. Unknown jobs use the API's standard not-found response.

Planning failures may include optional stable `subcode` values `invalid_epub`, `missing_opencc`, `manifest_conflict`, `unsafe_default_output`, `audio_tools_unavailable`, and `unsupported_input`. A `manifest_conflict` may include the optional allowlisted `changed_fields` array. These additive fields do not alter CLI exit codes or older responses.
