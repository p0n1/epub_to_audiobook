# EPUB to Audiobook

Turn an EPUB into one MP3 per chapter or a single M4B with chapter markers,
book metadata and cover art. Use the **WebUI** to preview text and listen as
chapters finish, or the **CLI** to convert books from a terminal or script.

![EPUB to Audiobook WebUI with voice settings and chapter preview](https://raw.githubusercontent.com/p0n1/epub_to_audiobook/main/docs/images/webui.png)

## Install with uv

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and
[FFmpeg for your platform](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/installation.md#install-ffmpeg). Check that both FFmpeg tools
are on your PATH. Python 3.11.5 or later is required. We recommend Python 3.13,
which uv can install for you.

On Windows, macOS and Linux, the wheel includes the CLI and the built WebUI.
For a direct download, follow the [GitHub wheel instructions](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/installation.md#install-the-github-wheel-with-uv).
Once v0.14.1 is available on PyPI, use the following commands to check
FFmpeg and install by name.

```sh
ffmpeg -version
ffprobe -version
uv tool install --python 3.13 "epub-to-audiobook[ui]"
epub-to-audiobook --doctor
```

To switch from a GitHub wheel to PyPI, add `--reinstall` after `uv tool install`
and keep any extras you use, such as `[ui,zh]`. For later PyPI upgrades,
run `uv tool upgrade epub-to-audiobook`.
If your shell cannot find the new commands, run `uv tool update-shell`
and reopen the terminal. For a CLI-only install, remove `[ui]` from the
command. For containers, see the [Docker guide](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/docker.md).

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
3. Pick a voice that matches the book’s language. Select one short chapter
   and check the preview for front matter or unwanted footnotes.
4. Review the cost and click **Create audiobook**. Open **Jobs** to listen
   to the result or download the audio.

By default, the server saves books under `audiobook_output`. Keep the
terminal open while jobs run. Press Ctrl+C to stop the server when finished.

### In the terminal

Replace `book.epub` with your file. Quote paths containing spaces.
Previewing reads the book locally without credentials or synthesis.

```sh
epub-to-audiobook book.epub --tts edge --preview
```

Find a chapter you want to hear. The next command converts chapter 1
using the online Edge service. Change both numbers to try another chapter.

```sh
epub-to-audiobook book.epub my-book --tts edge --chapter_start 1 --chapter_end 1
```

Listen to the MP3 in `my-book`. If you like the voice, finish the book
and package it as an M4B. Keep the same folder and settings so the
converter can reuse the first chapter.

```sh
epub-to-audiobook book.epub my-book --tts edge --skip_existing --output_m4b
```

The chapter files remain alongside the M4B. Keep `.eta_manifest.json`
with them for future runs. Use a separate folder for each book or voice.

## Choose a text-to-speech provider

The CLI defaults to Azure. Use `--tts` to choose a provider explicitly.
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
one JSON object. Diagnostics go to stderr.

- Read `chapters` for each chapter’s `idx`, `title` and `char_count`.
- Check `selected_chapters`, `total_chars` and `cost_estimate.kind`
  (`free`, `estimated` or `unknown`). An unknown amount is `null`.
- Confirm the destination and any spending with the user before synthesis.
  Use `--no_prompt` only for an approved unattended run.

## Documentation

| Guide | Topics |
| --- | --- |
| [Installation](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/installation.md) | Windows, source builds, uv extras and upgrades |
| [CLI](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/cli.md) | Text cleanup, filenames, M4B, recovery and library imports |
| [WebUI](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/webui.md) | Jobs, credentials, storage and self-hosting |
| [Providers](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/providers.md) | Voice selection, model options, endpoints and plugins |
| [Docker](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/docker.md) | Compose, NAS permissions and Kokoro |
| [Troubleshooting](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/troubleshooting.md) | Installation, audio and conversion failures |
| [Development](https://github.com/p0n1/epub_to_audiobook/blob/main/docs/development.md) | Project layout, tests and frontend builds |

Join the [Discord community](https://discord.com/invite/pgp2G8zhS7) for help
or report a reproducible problem on [GitHub](https://github.com/p0n1/epub_to_audiobook/issues).

Thanks to [epub_to_audiobook_Chinese](https://github.com/Tspm1eca/epub_to_audiobook_Chinese)
for inspiring the footnote, URL removal and Chinese conversion features.

Released under the [MIT License](https://github.com/p0n1/epub_to_audiobook/blob/main/LICENSE).
