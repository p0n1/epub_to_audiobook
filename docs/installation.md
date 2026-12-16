# Installation

## Install the GitHub wheel with uv

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and [FFmpeg](https://ffmpeg.org/download.html). Check that both `ffmpeg -version` and `ffprobe -version` work in your terminal. uv can install Python for you.

Use the wheel from [GitHub Releases](https://github.com/p0n1/epub_to_audiobook/releases/tag/v0.12.1). It includes the built WebUI. The project is not published on PyPI.

```sh
uv tool install --python 3.13 "epub-to-audiobook[ui] @ https://github.com/p0n1/epub_to_audiobook/releases/download/v0.12.1/epub_to_audiobook-0.12.1-py3-none-any.whl"
epub-to-audiobook --help
```

If the command is missing, run `uv tool update-shell` and reopen the terminal. Omit `[ui]` for the CLI alone or use `[ui,zh]` for OpenCC Chinese text conversion. To change extras or update to another release, run `uv tool install --reinstall` with the desired extras and the new wheel URL. Use `uv tool list` to check your installation and `uv tool uninstall epub-to-audiobook` to remove it.

- **macOS and Linux** — run `epub-to-audiobook-ui` and open [localhost:7860](http://127.0.0.1:7860).
- **Windows** — the v0.12.1 wheel supports the CLI. For the native WebUI, use the [source instructions](#run-from-source) below. The Windows changes came after v0.12.1. [Docker](docker.md) is another option.

The v0.12.1 wheel accepts Python 3.11 and later. We recommend Python 3.13 as shown above.
The wheel already contains the frontend, so you can skip Node.js and npm.
For a one-off check without installing a persistent tool, run

```sh
uvx --python 3.13 --from "epub-to-audiobook @ https://github.com/p0n1/epub_to_audiobook/releases/download/v0.12.1/epub_to_audiobook-0.12.1-py3-none-any.whl" epub-to-audiobook --help
```

## Run from source

Use this route for Windows and changes after v0.12.1. The current source requires Python 3.11.5 or later to install Soup Sieve 4. For the WebUI install Node.js 22.22.2+ on the 22.x line or 24.15.0+ on the 24.x line. The frontend also accepts Node.js 26+. The following works in PowerShell and POSIX shells.

```sh
git clone https://github.com/p0n1/epub_to_audiobook.git
cd epub_to_audiobook
uv sync --locked --python 3.13 --extra ui
npm --prefix frontend ci
npm --prefix frontend run build
uv run --no-sync epub-to-audiobook-ui
```

On Windows, use a local NTFS directory under your user profile. Keep the server data folder private and avoid junctions and shared folders. If you already have a checkout, start at `uv sync`. Repeat the frontend build after UI changes. Add `--extra zh` to the sync command for OpenCC, or `--extra dev` for tests and Ruff. For just the CLI, run `uv sync --locked` and skip the npm steps. Prefix [CLI examples](cli.md) with `uv run --no-sync` when using this environment.

## Verify the checkout

From the repository root, preview the included book without sending any text to a provider.

```sh
uv run --no-sync epub-to-audiobook examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub --tts edge --preview --json
```

Look for the title, author and chapter list. If you also installed the wheel,
use the `uv run --no-sync` prefix to keep using the checkout.
Continue with the [WebUI](webui.md) or [CLI](cli.md).
