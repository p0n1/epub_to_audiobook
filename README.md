# EPUB to Audiobook

[![Ask DeepWiki](https://img.shields.io/badge/Ask-DeepWiki-006BFF)][DeepWiki]
[![Ask ChatGPT](https://img.shields.io/badge/Ask-ChatGPT-10A37F)][ChatGPT]
[![Join Discord](https://img.shields.io/badge/Join-Discord-5865F2)][Discord]

Turn an EPUB into one MP3 per chapter or a single M4B with chapter markers,
book metadata and cover art. Use the **WebUI** to preview text, track progress
and listen after the job ends, or the **CLI** to convert books from a terminal
or script.

![EPUB to Audiobook WebUI with voice settings and chapter preview](https://raw.githubusercontent.com/p0n1/epub_to_audiobook/main/docs/images/webui.png)

## Install from PyPI with uv

On Windows, macOS and Linux, we recommend installing the CLI and WebUI from
[PyPI](https://pypi.org/project/epub-to-audiobook/). Install
[uv](https://docs.astral.sh/uv/getting-started/installation/) and
[FFmpeg](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/installation.md#install-ffmpeg)
first. Python 3.11.5 or later is required. The install command lets uv
install Python 3.13 if needed. The second command checks Python, FFmpeg
and ffprobe.

```sh
uv tool install --python 3.13 "epub-to-audiobook[ui]"
epub-to-audiobook --doctor
```

For the CLI alone, omit `[ui]`. If your shell cannot find the commands,
run `uv tool update-shell` and reopen the terminal.

Upgrade with `uv tool upgrade epub-to-audiobook`. If you installed a GitHub
wheel, [switch to PyPI first](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/installation.md#upgrade-or-switch-to-pypi).
For containers, see the [Docker guide](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/docker.md).

## Convert your first chapter

### In the browser

Start the server in the directory where you want to save your audiobooks.
On Windows, choose a private local NTFS folder under your user profile.

```sh
epub-to-audiobook-ui
```

1. Open [127.0.0.1:7860](http://127.0.0.1:7860) and upload an EPUB in **Studio**.
2. Choose **Edge** for a quick trial without an API key. It sends text to an
   online service. Choose local Piper instead if the text must stay on your device.
3. Check the voice. With the default settings, Studio selects a Chinese
   voice for recognized Chinese books. Preview one short chapter and
   check for front matter or unwanted footnotes.
4. Review the cost and click **Create audiobook**. Open **Jobs** to listen
   to the result or download the audio.

By default, the server saves books under `audiobook_output`. Keep the
terminal open while jobs run. Press Ctrl+C to stop the server when finished.

For a long book, open **Jobs** to check chapter progress, synthesis speed
and estimated time remaining. To investigate a retry, match its number
in **Logs** with `seq` for that job in the terminal. See the
[WebUI log guide](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/webui.md#inspect-a-jobs-logs).

### In the terminal

To convert an entire book, run one command. The default provider, **Edge**,
sends text to an online service and needs no API key. The MP3s go into
`book_audiobook/` beside `book.epub`. Quote paths containing spaces.

```sh
epub-to-audiobook book.epub
```

To try one chapter first, preview locally and then convert chapter 2.
Change both numbers to choose another chapter.

```sh
epub-to-audiobook book.epub --preview
epub-to-audiobook book.epub --chapter_start 2 --chapter_end 2
```

Listen to the MP3 in `book_audiobook/`. If you like the voice, finish the book
and package it as an M4B. Keep the same folder and settings so the
converter can reuse the first chapter.

```sh
epub-to-audiobook book.epub --skip_existing --output_m4b
```

The chapter files remain alongside the M4B. Keep `.eta_manifest.json`
with them for future runs. Use a separate folder for each book or voice.

### Check the voice

Edge and Azure automatically choose a matching voice for recognized
Chinese books when you leave both language and voice unset. The preview
flags English labels that conflict with Chinese text. If it finds both
Chinese and English passages, check the selected voice and choose a
language before converting.

```sh
epub-to-audiobook book.epub --language zh-TW --preview
```

Keep the same `--language` and `--voice_name` overrides when converting
or resuming. To change the output directory, supply a second path, as in
`epub-to-audiobook book.epub my-book`.

## Choose a text-to-speech provider

The CLI defaults to Edge. **Upgrading from 0.15?** Add `--tts azure`
to scripts that relied on the old Azure default, including resume commands.
For online services, check the provider’s terms and pricing before
sending book text. An unknown estimate can still mean a charge.

| Choose | CLI option | What you need |
| --- | --- | --- |
| Edge for a quick online trial | `--tts edge` | Internet access, no API key |
| Piper for local narration | `--tts piper` | Piper executable and voice files, or a Wyoming server |
| Azure for Microsoft Speech voices | `--tts azure` | `MS_TTS_KEY` and `MS_TTS_REGION` |
| OpenAI for hosted speech | `--tts openai` | `OPENAI_API_KEY` |
| Gemini for prompted delivery | `--tts gemini` | `GOOGLE_API_KEY` or `GEMINI_API_KEY` |
| Kokoro, LocalAI or Chatterbox | `--tts openai` | A running compatible server and its preset |

For the CLI, set credentials in your shell environment. In the WebUI,
use **Settings** for Azure, Gemini or official OpenAI credentials.
See the [provider guide](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/providers.md)
for compatible endpoint keys, offline setup, voices and speaking styles.

Listen to examples from [Azure](https://audio.com/paudi/audio/0008-chapter-vii-agricultural-experience),
[OpenAI](https://audio.com/paudi/audio/openai-0008-chapter-vii-agricultural-experience-i-had-now-been-in),
[Piper](https://rhasspy.github.io/piper-samples/) and
[Kokoro](https://huggingface.co/spaces/hexgrad/Kokoro-TTS).

## Prepare a book for listening

- **Check the narration text.** Export chapters with `--preview --output_text`
  and an output folder. Read footnotes inline, omit references and URLs,
  or apply pronunciation rules before paying for synthesis.
- **Organize chapters.** Keep the EPUB reading order, choose how to extract
  titles and customize filenames with `--filename_template`.
- **Resume interrupted work.** Use `--skip_existing` to verify existing
  audio and regenerate missing or damaged chapters.
- **Import into [Audiobookshelf](https://github.com/advplyr/audiobookshelf).**
  Wait for `book_ready: true` in the manifest, then import either the chapter
  tracks or the complete M4B to avoid duplicate playback.

## AI agents and scripts

In a source checkout, use uv to install the locked dependencies.
Omit `--extra ui` for a CLI-only environment.
Check the audio tools and preview the included sample book offline.

```sh
uv sync --locked --extra ui
uv run --no-sync epub-to-audiobook --doctor --json
uv run --no-sync epub-to-audiobook examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub --tts edge --preview --json
```

With the installed wheel, run the [doctor command](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/cli.md#check-the-environment)
directly. You can preview books without either audio tool.
For a cost estimate, preview the intended provider, model and range.

```sh
epub-to-audiobook --doctor --json
epub-to-audiobook book.epub --tts azure --chapter_start 2 --chapter_end 4 --preview --json
```

Check the exit code before parsing stdout. A successful preview writes
one JSON object. Human-readable logs go to stderr.

- Read `chapters` for each chapter’s `idx`, `title` and `char_count`.
- Compare `book_language` with `language` and `voice_name`. Check
  `book_language_warning` for conflicting metadata or a bilingual book.
  Ask before switching to a `suggested_language` and preview the new settings.
- Check `selected_chapters`, `total_chars` and `cost_estimate.kind`
  (`free`, `estimated` or `unknown`). An unknown amount is `null`.
- Confirm the destination and any spending with the user before synthesis.
  Use `--no_prompt` only for an approved unattended run.
- On a failed conversion, check `diagnostics` for the stage and chapter.
  A retry can incur charges even when the service timed out.

## Documentation

| Guide | Topics |
| --- | --- |
| [Installation](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/installation.md) | Windows, source builds, uv extras and upgrades |
| [CLI](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/cli.md) | Text cleanup, filenames, M4B, recovery and library imports |
| [HTTP API](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/api.md) | Automate uploads, quotes, jobs and downloads |
| [WebUI](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/webui.md) | Jobs, credentials, storage and self-hosting |
| [Providers](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/providers.md) | Voice selection, model options, endpoints and plugins |
| [Docker](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/docker.md) | Compose, NAS permissions and Kokoro |
| [Troubleshooting](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/troubleshooting.md) | Installation, audio and conversion failures |
| [Development](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/development.md) | Project layout, tests and frontend builds |

## Get help

Ask [DeepWiki] or [ChatGPT] how to use EPUB to Audiobook, or ask the
community on [Discord].

If something goes wrong, check the [troubleshooting guide](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/troubleshooting.md)
or [report a bug on GitHub](https://github.com/p0n1/epub_to_audiobook/issues).
If a conversion fails, include your version, operating system, voice provider
and error code. Leave out API keys, book text, private paths and full logs.

## Acknowledgments

Thanks to [epub_to_audiobook_Chinese](https://github.com/Tspm1eca/epub_to_audiobook_Chinese)
for inspiring the footnote, URL removal and Chinese conversion features.

## License

Released under the [MIT License](https://github.com/p0n1/epub_to_audiobook/blob/main/LICENSE).

[DeepWiki]: https://deepwiki.com/p0n1/epub_to_audiobook
[ChatGPT]: https://chatgpt.com/?q=Help%20me%20use%20https%3A%2F%2Fgithub.com%2Fp0n1%2Fepub_to_audiobook.%20Ask%20what%20I%20want%20to%20do%20or%20where%20I%27m%20stuck%2C%20then%20guide%20me%20using%20the%20project%27s%20README%20and%20documentation.
[Discord]: https://discord.com/invite/pgp2G8zhS7
