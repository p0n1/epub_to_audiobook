# Command-line guide

For a [source checkout](installation.md#run-from-source), first run
`uv sync --locked --extra ui` from the repository root. Then prepend
`uv run --no-sync` to each command.

```text
epub-to-audiobook <input_file> [output_folder] [options]
epub-to-audiobook <input_file> [output_folder] --preview [--json]
```

Edge is the default. It sends text to an online service and needs no API key.
To keep using Azure after upgrading from 0.15, add `--tts azure`, even
if you already set Azure credentials. To keep book text local, configure
[local Piper](providers.md#piper). Use `--help` for all options.

The first command converts the whole book. The second converts one chapter
into a directory of your choice.

```sh
epub-to-audiobook book.epub
epub-to-audiobook book.epub sample --chapter_start 1 --chapter_end 1
```

## Check the environment

With the installed wheel, run either command without a book or API keys.

```sh
epub-to-audiobook --doctor
epub-to-audiobook --doctor --json
```

You can also [check both tools manually](installation.md#install-ffmpeg).
The check runs locally. Exit code `0` means Python meets the minimum
version, `ffmpeg` answered `-version`, and `ffprobe` accepted the required
audio-stream JSON probe against a tiny WAV. Code `1` means a check failed.
With `--json`, both outcomes write one object to stdout. Check `ok`,
`python` (`version`, `minimum`, `ok`), `ffmpeg` and `ffprobe`. Code `2` means
invalid arguments. Older FFmpeg builds missing `packet_side_data`, such as
Ubuntu 22.04's FFmpeg 4.4, automatically use decode merging and still package
M4B output. The check does not test provider access or individual codecs.

You can still preview a book or export its text if either tool is missing.
For conversion, the CLI checks the tools needed by the selected chapters
before asking you to confirm the cost. M4B packaging needs both tools.

## Audio output

Without a second path, `books/story.epub` writes to
`books/story_audiobook/`. Use a separate folder for each book or voice.
If the default path is a symlink or the converter cannot confirm that
it can safely replace an existing file, choose a new folder explicitly.
Use a separate folder for your own audio and notes. The converter can
regenerate previously verified chapter files, including ones you edited
by hand. Use `--skip_existing` to reuse matching chapters on a later run.

A text-only preview leaves no audio manifest. To repeat the export,
choose a new folder or name the existing folder explicitly if you intend
to replace its text files.

The default is one MP3 per chapter. Add `--output_m4b` to create a single `.m4b` audiobook with chapter markers and book metadata. JPEG and PNG covers are embedded unchanged. For WebP and GIF covers, the first frame is converted to JPEG. Use `--m4b_bitrate 96k` to change the default AAC bitrate of 64 kbps (range 32k to 320k). Packaging requires `ffmpeg` and `ffprobe` on your `PATH` and temporary disk space for the decoded audio.

Choose a [provider](providers.md) with `--tts`. To process chapters concurrently,
increase `--worker_count` from 1 within your provider’s rate limits. Start with
one worker when diagnosing failures. For Azure and OpenAI, `--use_pydub_merge`
forces decoding and re-encoding when merging chunks. The default uses FFmpeg
to copy compatible streams.

## Preview and select chapters

Chapter numbers start at 1. Both bounds are inclusive. Omit `--chapter_end`
to continue through the last chapter. Check the preview for front matter
before choosing the range.

Use `--preview` to see chapter titles, character counts and the selected provider’s
cost estimate. All five providers work without API keys, a Piper executable or
a Docker daemon. A plain preview writes no files. Add `--output_text` to
save the chapter texts in the output folder, even when you omit the folder.
Exports separate paragraphs with a blank line. Character counts and cost
estimates use this text, excluding any pause markers added for speech synthesis.

```bash
epub-to-audiobook examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub --preview
epub-to-audiobook book.epub --tts gemini --chapter_start 2 --preview --json
epub-to-audiobook book.epub --preview --output_text
```

For book previews, `--preview --json` writes one JSON object to stdout and sends logs
to stderr without creating a log file. The object includes book metadata, the
selected chapter range, per-chapter counts, total characters and a cost estimate
(`free`, `estimated` or `unknown`). An unknown cost has a null amount.

## Inspect conversion logs

Conversions normally write progress to stderr and a file under `logs/` in
the working directory. Plain previews and `--json` runs keep logs on stderr
only. Look for the selected voice, chapter progress, chunk counts, retry
warnings and elapsed time. Retries inside a provider SDK may be invisible.

Each `Progress` line counts chapters with usable audio, including reused
chapters. Failed chapters leave the percentage below 100%. Speed uses characters
from successfully generated chapters. Reused audio adds no characters.
The estimate covers remaining synthesis and excludes final M4B packaging.
Expect `unknown` until a chapter has produced new audio. A short first
chapter or a retry can make the first estimate noisy.

After 30 seconds without progress in a step, a `Waiting` line identifies
the stage and elapsed time. For example, `stage=tts_request` means the converter
is waiting on the speech provider. Check for a later retry or failure
before restarting a job that may incur charges.

Both commands accept `--log-level` or `--log`. Levels are case-insensitive.
Choose `debug`, `info` (default), `warning`, `error` or `critical`.
For details such as chunk splitting and merge times, try

```sh
epub-to-audiobook book.epub --chapter_end 1 --log-level debug
epub-to-audiobook-ui --log-level debug
```

The CLI masks known credentials and common authentication fields. Logs
can still include titles, paths, endpoint URLs and provider details.
Review them before sharing. The [WebUI log viewer](webui.md#inspect-a-jobs-logs)
shows the same synthesis messages alongside each job's status.

## Automation and exit codes

```sh
epub-to-audiobook --version
epub-to-audiobook --version --json
epub-to-audiobook --list_providers --json
epub-to-audiobook --tts gemini --list_voices --json
epub-to-audiobook book.epub out --tts edge --skip_existing --preview --json
epub-to-audiobook book.epub out --tts edge --skip_existing --output_m4b --json
```

`--version` prints the command name and package version. With `--json`, it
writes one object containing `schema_version` (1) and `version` (a string).
Both forms exit 0 without a book or provider credentials.
Combining `--json` with `--help` or `-h` writes help to stderr and leaves
stdout empty.

Discovery works without a book. Omit `--json` for plain text. Provider entries
include `name`, `label`, `supports_list_voices` and `output_formats`. Use
`output_format_choices` for the values accepted by `--output_format`.
For example, Azure uses an encoding name such as
`audio-24khz-48kbitrate-mono-mp3` for an MP3 file. Voice
discovery with `--json` returns `tts` and `voices`. Each voice includes only string fields
`id` and `name`. Missing or blank names default to the ID. Malformed entries
are skipped. Runtime voice discovery failures exit 1 and write
`{"schema_version":1,"ok":false,"tts":"gemini","error":"voice_discovery_failed"}`
with the requested provider in `tts`. Some endpoints require network access.
Unsupported discovery exits 2 with a diagnostic on stderr.

Discovery, preview and conversion objects use `schema_version: 1`. Preview
includes `language`, `voice_name`, `model_name`, `skipped_count`,
`skipped_chapters`, `billable_count` and `billable_chars`. Add
`--skip_existing` to check reuse in the default or specified folder.
Each chapter's `action` is
`reuse` or `synthesize`. Only billable characters contribute to the estimate.

When you omit both `--language` and `--voice_name`, Edge and Azure choose a
voice for recognized Chinese books. A generic `zh` tag normally selects
`zh-CN`. Clear evidence of traditional characters can refine it to
`zh-Hant` and select `zh-TW`. An explicit region such as `zh-HK` is kept.
Check the preview before converting. A sample can miss a language change
later in the book.

In JSON previews, `declared_language` is the normalized EPUB tag.
`book_language` is the result of checking the book and `language_source`
indicates whether it came from metadata or text. Check `book_language_warning`
before relying on the selection.

- `metadata_conflict` means the text strongly suggests Chinese despite
  an English label. Check the selected voice in `voice_name`.
- `mixed` means the sample contains Chinese and English passages. The
  CLI keeps the current settings (English by default) and makes no
  single-language recommendation. Try a chapter before converting the book.

To resume an older run whose automatic choice has changed, specify the
original language and voice. Use another output folder to try a different voice.

A non-null `suggested_language` is a suggestion for Edge or Azure. Preview the change
with `--language` before converting. When you specify a voice, make sure
it matches the language. For example, try a Mandarin preview with

```sh
epub-to-audiobook book.epub --tts edge --language zh-CN --voice_name zh-CN-YunxiNeural --preview --json
```

Conversion writes one final object to stdout. Read `ok`, `status`, `exit_code`,
`book_title`, `book_author`, `tts`, `output_folder`, `completed_chapters`,
`skipped_chapters`, `failed_chapters` (index arrays), `book_ready`, nullable
paths `manifest` and `m4b`, and `errors`. The manifest path refers only to the current run.
For automated recovery, read `diagnostics` for the failure stage, reason
code, chapter index and retry hint. A job-wide diagnostic has a null
`chapter_idx`. See the [API example](api.md#monitor-download-and-retry)
and [diagnostic guide](troubleshooting.md#a-chapter-failed-or-the-m4b-is-missing).
Progress and confirmation go to stderr.
JSON runs requiring confirmation decline on noninteractive stdin. Use
`--no_prompt` only after approving the cost. Usage errors can leave stdout empty.

| Exit | Conversion status | Meaning |
| --- | --- | --- |
| 0 | completed | Success, including successful discovery, preview or doctor |
| 1 | failed | Runtime failure, failed doctor or all chapters failed |
| 2 | — | Usage error or unsupported voice listing |
| 3 | partial | Some chapters succeeded or were reused and others failed |
| 4 | declined | Cost confirmation declined or unavailable |
| 130 | cancelled | Interrupted or cancelled |

## Text preparation

Set `--max_chapter_chars` to an integer of at least 100 to split oversized
EPUB chapters at paragraph boundaries. This is off by default. Split titles
end in `(part N)`, starting at 1. A single long paragraph stays intact even
if it exceeds the limit.

For EPUBs, `--caption_mode` accepts `keep` (default) or `remove`.
Both modes exclude recognized illustration captions and credits from chapter titles.
`remove` also omits them from narration, including illustration copyright lines.
Other front and back matter is unaffected by this setting.

Use `--footnote_mode inline` to read notes at their citations or `--footnote_mode remove` to omit them. For academic texts, try `--remove_urls`, `--remove_reference_numbers` and `--remove_endnotes` with `--preview --output_text` before synthesis. With the `zh` extra, use `--zh_convert t2s` for simplified Chinese or `--zh_convert s2t` for traditional Chinese.

Use `--newline_mode single`, `double` (default) or `none` for source newlines within a block. HTML headings, blocks and line breaks still create breaks. Azure and Edge support timed pauses. Other voices may interpret punctuation differently.

## Search and replace

Use a search-and-replace file to expand abbreviations or guide pronunciation. Save it as UTF-8 with one Python regex pattern and replacement per line, separated by `==`. Lines beginning with `#` are comments. Rules run in file order within each paragraph. A pattern such as `\s+` cannot remove the pause between paragraphs. The [example rules](../examples/search_and_replace.example.txt) show how to escape punctuation, reuse capture groups, and delete matches.

```bash
epub-to-audiobook examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub output_folder --preview --output_text --search_and_replace_file examples/search_and_replace.example.txt
```

## Chapter titles and filenames

Use `--title_mode tag_text` to prefer document tags or `--title_mode first_few` to use the opening text.

In the default `auto` mode, a unique table of contents label takes priority over a heading, a distinct document title, and the opening text, in that order. Chapter order follows the EPUB spine. Display titles appear in previews, audio tags and M4B chapter lists. Default chapter filenames combine a zero-padded chapter number with the sanitized display title, for example `0001_Chapter_1_Adventurers.mp3`.

Use `--filename_template` to name both audio and text files. The program adds the extension. Include `{idx}` for a chapter number, optionally padded to a width of 1–12 digits. The other fields are `{title}`, `{book_title}` and `{author}`.

```bash
epub-to-audiobook book.epub output_folder --filename_template '{idx:03d} - {title}'
```

Template literals cannot contain path separators, `..` or control characters. The program sanitizes field values before substitution and rejects Windows device names. Names must be unique across the whole book, even for a partial conversion. When resuming, only matching filenames are eligible for reuse.

## Resuming and publishing a book

See an [Audiobookshelf library example](../examples/audiobookshelf.png).

Each conversion atomically updates `.eta_manifest.json` in the output directory. Keep it with the audio. With `--skip_existing`, the converter checks the EPUB, synthesis settings, chapter text, filenames and audio hashes before estimating the remaining cost. Missing or damaged chapters are regenerated. Changing only `--m4b_bitrate` repackages the selected audio. Reused chapters keep their original tags. Omit the flag to regenerate them.

Use a new directory for a different book. A changed voice or model, invalid manifest or unknown schema stops a resume before output is written. In older directories without a manifest, matching playable files can be skipped once with a warning. These chapters remain unverified. Regenerate them without `--skip_existing` before publishing.

The first resume of an older book can take longer because FFmpeg decodes the audio through the end of each chapter. Once the updated manifest records the check, unchanged chapters can be reused by hash.

`status: succeeded` means the selection succeeded. Wait for **`book_ready: true`** before importing a whole book. This requires verified audio for every nonempty chapter and, when requested, a committed full-book M4B. A subset M4B has a chapter range and selection hash in its name. Full books keep the original name. A stale `running` manifest after an interruption can be resumed with `--skip_existing`.

Audiobookshelf can discover files while conversion is running. Generate outside its watched folders on the same filesystem. After checking readiness, rename a new directory into an unused library path or have an importer publish only the final M4B. Avoid importing both chapters and a whole-book copy. Cross-volume moves and replacement of nonempty directories do not guarantee atomic publication.

### Example resume

Use the same folder and synthesis options for both commands. The preview
checks which chapters can be reused. The second command generates missing
audio and packages the selection.

```sh
epub-to-audiobook book.epub output --tts edge --skip_existing --output_m4b --preview --json
epub-to-audiobook book.epub output --tts edge --skip_existing --output_m4b
```

For estimated or unknown costs, the CLI prompts before synthesis.
Use `--no_prompt` only once you have authorized the expense. A failed
conversion can leave completed chapters in place. See [troubleshooting](troubleshooting.md).

### Planning diagnostics

`planning_failed` may include the optional stable `subcode` values `invalid_epub`, `missing_opencc`, `manifest_conflict`, `unsafe_default_output`, `audio_tools_unavailable`, or `unsupported_input`. `manifest_conflict` may also include the optional allowlisted `changed_fields` array. These fields are additive and do not change CLI exit codes.
