# EPUB to Audiobook

## Design Principles

Keep this project simple to use and easy to maintain (KISS, first principles, and the 5-step algorithm):

- **Question and delete first**: Before adding code, options, or dependencies, verify the real user need and remove redundant code or steps when possible.
- **Prefer minimal, direct solutions**: Avoid premature abstractions, speculative config knobs, and heavy core dependencies (prefer OpenAI-compatible endpoints or CLI plugins for niche TTS providers).
- **Optimize for clarity**: Choose readable, boring implementations that both normal users and AI agents can run, debug, and change without extra setup.

## Architecture

Python code lives under `audiobook_generator/`.

- `cli.py` handles command-line conversion.
- Keep stdout JSON-only under `--json` and preserve CLI exit codes 0/1/2/3/4/130.
- `core/` coordinates conversion, audio validation, and job manifests.
- `book_parsers/` extracts chapters and text from books.
- `tts_providers/` contains provider implementations and their registry.
- `config/` holds general and UI configuration.
- `server/` serves the FastAPI API and built frontend and manages jobs.
- See `docs/api.md` for HTTP API contracts.
- `ui/` provides the WebUI launcher.
- `utils/` contains shared filename, logging, and Docker helpers.

Edit the React application in `frontend/src/`. The build writes generated assets to `audiobook_generator/server/static/`. Python tests live in `tests/`. Frontend tests live alongside the React code.

## Verification

For a quick offline conversion check, run this from the repository root after `uv sync --locked` with FFmpeg and ffprobe on PATH.

```sh
uv run --offline --no-sync python -m tests.quality
```

Run commands from the repository root with the project environment active (`uv sync --locked --extra ui --extra dev` installs `pytest` and `ruff`). For sandboxed Python tests, omit the live server test because it binds a localhost TCP socket.

```sh
python -m pytest -q --ignore=tests/audiobook_generator/server/test_live.py
```

Run frontend tests and build the production SPA with installed dependencies.

```sh
npm --prefix frontend test && npm --prefix frontend run build
```

After building the SPA, run the Chromium E2E smoke test (requires localhost sockets and installed Playwright Chromium) with:

```sh
PYTHON=$(command -v python) npm --prefix frontend run test:e2e
```

For the full Python suite, activate the environment and allow localhost sockets. Set `ETA_REQUIRE_BUILT_SPA=1` after building the SPA to require the production assets in integration tests.

```sh
python -m unittest discover -v -s tests -p "*test*.py" -t .
```

Lint Python changes with Ruff.

```sh
ruff check audiobook_generator tests examples/submit_book.py main.py main_ui.py
```

## Conversion and security

- Never call paid or external TTS services in automated tests. Use fakes or mocks that return real audio, such as WAV bytes made with Python's `wave` module. `validate_playable_audio` checks for decodable frames.
- Stage audio and manifest writes on the destination filesystem. Validate audio before atomic replacement. Preserve existing output on failure.
- Keep older `.eta_manifest.json` files readable and preserve the reuse and recovery guarantees of `--skip_existing`.
- `allow_private` controls network reachability. Determine pricing independently, even when the endpoint is on a private network.
- Keep credentials write-only. Never expose them in API responses or logs. Keep `.eta_server/` private and ignored by Git.

## Workflow

- Reproduce bugs with a failing regression test before fixing them.
- Keep changes focused and preserve unrelated work.
- Declare Python dependencies in `pyproject.toml`. Use `uv.lock` as the only Python lockfile. Keep exported `requirements.txt` files temporary.
- Pin all external GitHub Actions to full commit SHAs.
- Never commit secrets. Get explicit user approval before pushing or changing GitHub issues or pull requests.
- Write Markdown paragraphs and list items as single unwrapped lines (no hard column wrapping), including docs/ and docs/releases/*.md, so GitHub Releases and editors render cleanly.
