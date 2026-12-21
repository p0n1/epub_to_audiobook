# Development

Start with the [source prerequisites](installation.md#run-from-source). Use Node.js 26.15.0 (Active LTS) from [`.node-version`](../.node-version). The frontend supports `^22.22.2 || ^24.15.0 || >=26.0.0`. CI also tests 22.22.2. Run these commands from the repository root.

```sh
uv sync --locked --extra ui --extra dev
npm --prefix frontend ci
```

Activate the project environment with `source .venv/bin/activate` in a POSIX shell or `.\.venv\Scripts\Activate.ps1` in PowerShell. Add `--extra zh` when syncing to exercise OpenCC conversion.

## Where to make changes

| Path | Responsibility |
| --- | --- |
| `audiobook_generator/cli.py` | Command parsing and CLI entry point |
| `audiobook_generator/book_parsers/` | EPUB reading order, text and titles |
| `audiobook_generator/core/` | Conversion, validation, packaging and manifests |
| `audiobook_generator/tts_providers/` | Provider registry and speech adapters |
| `audiobook_generator/config/` and `utils/` | Configuration and shared helpers |
| `audiobook_generator/ui/` and `server/` | Launcher, FastAPI, storage and jobs |
| `frontend/src/` | React UI and component tests |
| `tests/` | Python tests |

Edit the React source and rebuild to refresh `audiobook_generator/server/static/`. Declare Python dependencies in `pyproject.toml` and keep `uv.lock` as the sole Python lockfile.

## Verify a change

Reproduce a bug with a failing test before fixing it. Use fake providers that return decodable audio, such as WAV data generated with Python’s `wave` module. Keep tests independent of external TTS accounts.

### Quick offline conversion check

For this check alone, install FFmpeg with `ffprobe` and `libmp3lame` and run `uv sync --locked` once. You can skip the UI, development extras and npm.

```sh
uv run --offline --no-sync python -m tests.quality
```

The runner blocks outbound Python socket connections and fails on skipped checks. It builds temporary English, Chinese, Japanese and Spanish EPUBs, simulates Azure disconnects and uses real audio to check MP3 duration, chapter recovery and M4B timestamps.

The [offline corpus](../tests/quality/corpus) includes Gutenberg editions of the Tao Te Ching and Rashomon, Spanish and French excerpts from Don Quixote and Candide, and an English excerpt from Standard Ebooks' Frankenstein. Use the [Robinson Crusoe example](../examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub) for a longer preview. Tests should run against fixed files without fetching books or contacting a speech service.

For a parsing regression, add a minimal original sample to [`books.py`](../tests/quality/books.py) and write the expected titles and spoken text in [`test_epub.py`](../tests/quality/test_epub.py). Review the chapter diff against the source text before changing an expectation.

Run `python -m unittest tests.split_test` to check 5,000 reproducible combinations of scripts, punctuation, whitespace and pause markers. If a generated input fails, keep the seed and case number in the bug report and add the smallest failing example as a regression test.

### Full checks

For Python checks in a sandbox without localhost sockets, run

```sh
python -m pytest -q --ignore=tests/audiobook_generator/server/test_live.py
ruff check audiobook_generator tests examples/submit_book.py main.py main_ui.py
```

Test and build the frontend before running integration tests.

```sh
npm --prefix frontend test
npm --prefix frontend run build
```

With localhost sockets available and Playwright Chromium installed, run the browser smoke test and full Python suite. These examples use a POSIX shell and require the built frontend for integration checks.

```sh
PYTHON=$(command -v python) npm --prefix frontend run test:e2e
ETA_REQUIRE_BUILT_SPA=1 python -m unittest discover -v -s tests -p "*test*.py" -t .
```

For a native Windows smoke test, use PowerShell with Python 3.13 and a local NTFS checkout. After building the frontend, run

```powershell
$env:PYTHON = (Resolve-Path .venv/Scripts/python.exe).Path
$env:ETA_REQUIRE_BUILT_SPA = "1"
uv run --no-sync python -m unittest -v tests.audiobook_generator.server.test_native_storage tests.audiobook_generator.server.test_spa_integration
npx --prefix frontend playwright install chromium
npm --prefix frontend run test:e2e
```

The [Windows CI job](../.github/workflows/ci.yml) also checks credential storage, cancellation and retries. Some tests in the full suite require POSIX.

For conversion changes, verify that failed writes preserve existing audio, older manifests remain readable and retries reuse verified chapters. Stage writes on the destination filesystem and validate audio before atomic replacement. Keep credentials out of responses and diagnostics.

## Further reading

- [Trusted CLI provider plugins](providers.md#trusted-cli-plugins)
- [Release maintenance](releasing.md)
- [Repository instructions](../AGENTS.md)
