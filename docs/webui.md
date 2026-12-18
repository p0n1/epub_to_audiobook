# WebUI guide

The FastAPI server ships with a React interface. Upload an EPUB, inspect the
chapters, choose a voice and review the cost estimate before starting a job.
You can follow progress in **Jobs**. Once the job ends, you can play or
download the available chapters or download a ZIP archive.

Start the server using the [installation instructions](installation.md). The default address is [http://127.0.0.1:7860](http://127.0.0.1:7860). Use `--host` and `--port` to change it. Stop the server with Ctrl+C.

Run `epub-to-audiobook-ui --version` to check the installed package version
without starting the server. This also works without the optional UI dependencies.

On desktop, the version next to the app name identifies the web interface
loaded by your browser. Open **Settings** on any screen to compare it with
the server version. If they differ, refresh the page. When running from
source, rebuild the web interface with `npm --prefix frontend run build`
after UI changes, even if the version number stayed the same.

## Follow jobs in the terminal

By default the launcher writes the server version, job and chapter
progress, language warnings, failure codes and elapsed time to stderr.
Use the short job ID to follow one conversion when several are running.
For that job, `seq=17` in the terminal and `#17` in **Jobs → Logs**
identify the same stored event. Gaps are normal because status events
and hidden debug lines also take sequence numbers. The terminal only
shows new activity. Open the job to see earlier messages. The terminal
can also show shortened book and chapter titles. If a chapter has no
heading or you select `first_few`, its title may include the opening
words of the chapter. Review terminal output before sharing it, or use
**Copy logs** in Jobs to omit chapter titles.

The job's total time includes time spent waiting in the queue. A separate
estimate in the job details covers the remaining synthesis time. It uses
the average number of characters generated per second since conversion
began. Reusing a chapter advances progress without increasing the character
count. The estimate needs at least one newly generated chapter and excludes
final M4B packaging. Large differences in chapter length and retries can
change it considerably.

After 30 seconds without progress in a step, Jobs shows the waiting
stage and elapsed time and hides the previous time estimate. For example,
one chapter may be waiting for a speech request while another worker
encodes audio. A wait message alone does not mean failure.

If a chapter fails, look for its `stage` and `code`. For example,
`stage=synthesis code=no_audio` means the speech service returned no
audio. Check the selected voice and preview text before retrying.
A language warning alone cannot identify the cause of a failure.

Restart the server with `--log-level debug` for more detail about how jobs
move through the queue. From a [source checkout](installation.md#run-from-source)
with the UI dependencies installed, run

```sh
uv run --no-sync epub-to-audiobook-ui --log-level debug
```

Use `--log-level warning` for quieter output. The default is `info`.
Both the CLI and WebUI also accept `--log` and ignore case in level names.
HTTP access logging stays off even at `debug`. The log level only affects
the terminal. It does not change the job history in the browser.

## Inspect a job's logs

Open **Jobs**, choose a conversion and scroll to **Logs**. Use the local
times and chapter titles to follow a chapter through its retries. Chapter
durations include time spent waiting to retry. A job can succeed after a retry.
For example, this warning means Edge received no audio for the first of
four chunks and scheduled its first retry after one second.

```text
WARNING · Chapter 1 · Edge chunk=1/4 retry=1/5 wait=1s code=no_audio
```

Select **Show debug logs** to see details such as chunk splitting and
merge times. You can do this after conversion, even if the terminal
used the default log level. Search for a chapter, level or code such as
`no_audio`. **Copy logs** copies the filtered lines without chapter titles,
which can contain book text. **Download .log** includes all retained entries
with UTC timestamps, including debug messages. Review the file
before sharing it. Older jobs only contain the details recorded at the time.

If a script starts the server with stderr connected to a pipe, read it
continuously or redirect it to a file. When the terminal falls behind and
the log queue fills, the launcher can drop terminal messages to keep jobs
running. If you see `Terminal dropped`, check the retained job logs.
For automation, use the [job API](api.md#monitor-download-and-retry)
to check the outcome.

## Create a job

In **Studio**, Edge is the first choice for a fresh setup when available.
Studio remembers your provider selection. Upload your book and select
chapters. Check the text preview after changing parsing options. Review
the quote, acknowledge any cost and choose **Create audiobook**. In **Jobs**,
open the job to play or download results. Use **Retry** to review the
remaining work after a failure.

Changing the interface language only changes the controls. With default
Edge or Azure settings, Studio selects a matching voice for recognized
Chinese books and refreshes the quote. You can override the language or
voice. If loading the list fails, choose **Retry loading voices** to try
again without uploading the book a second time. Reusing a job keeps its settings.

If the book is labeled English but the sampled text is clearly Chinese,
Studio explains the conflict. For a generic Chinese label, traditional
characters can lead to a Taiwanese Mandarin voice. When Studio detects
both Chinese and English passages, it keeps your current settings.
Try a short chapter in each language and review the quote after any change.

### Recover from a failed chapter

The server also keeps a rotating
`job.log` under `<data directory>/jobs/<job_id>/`. Keep this directory private.

Open **Jobs** to see which chapters failed and what to check. Use
**Retry** to keep the same settings and review reuse. By default, the
retry covers only the chapters listed in the current job. For example,
if you retried just chapter 2, the next retry starts with chapter 2
selected. **Restore original job scope** can add chapters from the
first job. Check the new quote before accepting any charges.

To try a different voice, choose **Reuse settings**, select a short chapter and check the
new quote. Starting a separate job can incur additional charges.
See [Troubleshooting](troubleshooting.md#a-chapter-failed-or-the-m4b-is-missing)
for failure codes and advice.

### Select chapters

To select nonconsecutive chapters, enter a range such as `1-5, 8` in
**Chapter range**. Clearing the field immediately selects all chapters.
Other edits stay in draft until you choose **Apply range**,
which updates the selection and quote. Check the selected count
before creating the job.

### Recover a submission or refresh a quote

- If creating or retrying a job returns `409 audio_tools_unavailable`,
  the server could not run a required tool. The request did not start a
  new job. [Check FFmpeg on the server](installation.md#install-ffmpeg),
  then review the quote again. You can still upload and preview books.
- If the connection drops while creating or retrying a job, reload the same tab
  within 30 minutes and choose **Open original job**. If the job has yet to
  appear, choose **Check again**. Starting a separate job may incur additional
  charges. The recovery record in tab storage contains only a request ID, the
  parent job ID for retries and a timestamp.
- If the amount of work changes between the quote and submission, choose
  **Refresh quote** and review the updated chapter count and cost before
  confirming again. For example, a damaged audio file can add a chapter to a
  retry. API clients can opt into this check by returning the quote's
  `quote_fingerprint` when creating or retrying a job. On `409 stale_quote`,
  get a new quote and ask for approval again.

## Output and self-hosting

Set `ETA_OUTPUT_ROOT` on the server (default `audiobook_output`). The browser's
`output_subdir` field accepts one new folder name such as `Middlemarch`.
Absolute paths, nested paths and `..` are rejected. Leave it blank to generate
a unique folder name.

- Keep the server on loopback for personal use. Login is disabled by default.
  Set `ETA_AUTH_TOKEN` to a strong shared secret before granting access to
  others. Anyone with access can use the configured TTS accounts.
- Keep `ETA_DATA_DIR` on persistent local storage for SQLite WAL files. It
  defaults to `.eta_server` under the output root. If output goes to a network
  share, configure a separate local data directory.
- Retries with an existing manifest have more time for audio
  checks. The default limit is 10 minutes per planning step, including the
  retry quote. This is ten times `ETA_INSPECT_TIMEOUT` (60 seconds by default),
  capped at the conversion timeout.
- Behind an HTTPS reverse proxy, preserve the Host header and configure
  `ETA_ALLOWED_HOSTS` (for example `books.example.org`) and
  `ETA_ALLOWED_ORIGINS` (for example `https://books.example.org`) as
  comma-separated lists of exact values. Include nonstandard ports.
  Disable buffering for live events and honor `X-Accel-Buffering: no`.
  Enable `ETA_TRUST_PROXY_HEADERS=1` only for a trusted loopback proxy.

## Configure providers on the server

Open **Settings** in the WebUI to save or clear write-only API keys for
Azure, Gemini and official OpenAI. Studio refreshes immediately. The server
stores entries in `ETA_DATA_DIR/credentials.json` (mode `0600` on Unix, restricted access on Windows) and never
returns keys to the browser. Environment variables take precedence. By default,
editing requires a loopback bind or an `ETA_AUTH_TOKEN`. Set
`ETA_UI_CREDENTIALS=0` to disable editing or `ETA_UI_CREDENTIALS=1` to allow
it even without that protection. Anyone with UI access can then change saved keys.

To configure credentials in the server environment, set them before startup.
Azure uses `MS_TTS_KEY` and
`MS_TTS_REGION`. Gemini accepts `GOOGLE_API_KEY` or `GEMINI_API_KEY`.
Use `OPENAI_API_KEY` for the official OpenAI service.

For an OpenAI-compatible service, set `OPENAI_BASE_URL` and
`OPENAI_COMPATIBLE_API_KEY`. To offer multiple destinations, define
`ETA_OPENAI_ENDPOINTS` as a JSON object and supply each endpoint's key in
the named environment variable. The browser selects a server-defined ID.

```bash
export ETA_OPENAI_ENDPOINTS='{"studio":{"url":"https://tts.example.org/v1","key_env":"STUDIO_TTS_KEY"}}'
```

For Piper, set `PIPER_HOST` and optionally `PIPER_PORT` for a Wyoming server.
For Local mode, leave `PIPER_HOST` unset, set `PIPER_PATH` to the executable
and point `PIPER_MODEL_DIR` at the installed `.onnx` models and their
`.onnx.json` files.

To let a trusted WebUI server manage Piper containers, leave both
`PIPER_HOST` and `PIPER_PATH` unset, set `ETA_ALLOW_PIPER_DOCKER=1` and set
`PIPER_DOCKER_IMAGE` to an image pinned by its SHA-256 digest. This requires
Docker daemon access. For a server without that access, run Piper separately
and set `PIPER_HOST`.

## Compatible endpoints on private networks

For a trusted service on a Docker network, define a server profile, for example

```sh
export ETA_OPENAI_ENDPOINTS='{"local-voice":{"url":"http://kokoro:8880/v1","preset":"kokoro","allow_private":true}}'
```

This example assumes a keyless service. Set `key_env` for an authenticated
service and pass the named variable to the server. Keep the official
`OPENAI_API_KEY` separate. The server permits loopback by default.
`allow_private` permits private network access only. Pricing depends on the
endpoint and preset. Review the quote even on a private network.

## Capacity

| Environment variable | Default | Controls |
| --- | ---: | --- |
| `ETA_MAX_UPLOAD_MB` | 200 | Upload size in MB |
| `ETA_MAX_CONCURRENT_JOBS` | 1 | Jobs running at once |
| `ETA_MAX_QUEUED_JOBS` | 50 | Jobs waiting to run |
| `ETA_MAX_WORKER_COUNT` | 8 | Worker limit per job |

See [Docker](docker.md) for container paths and [providers](providers.md)
for model and voice options.
