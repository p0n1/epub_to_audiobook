# Installation

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and [FFmpeg](#install-ffmpeg). Python 3.11.5 or later is required. We recommend Python 3.13, which uv can install for you.

## Install from PyPI with uv

Once v0.14.1 is available on PyPI, install the CLI and WebUI by name.
Until then, use the [GitHub wheel](#install-the-github-wheel-with-uv).

```sh
uv tool install --python 3.13 "epub-to-audiobook[ui]"
epub-to-audiobook --doctor
```

To switch from a GitHub wheel to PyPI, add `--reinstall` after `uv tool install`
and include the extras you want to keep. For subsequent updates, run
`uv tool upgrade epub-to-audiobook`.

For a one-off check without installing a persistent tool, run

```sh
uvx --python 3.13 epub-to-audiobook --doctor
```

## Install the GitHub wheel with uv

On Windows, macOS and Linux, you can install a wheel directly from
[GitHub Releases](https://github.com/p0n1/epub_to_audiobook/releases/latest).
It includes the built WebUI, so you can skip Node.js and npm.
The example below installs v0.14.0. For another version, copy the link to
its `.whl` file under **Assets** and replace the URL in the command.

```sh
uv tool install --python 3.13 "epub-to-audiobook[ui] @ https://github.com/p0n1/epub_to_audiobook/releases/download/v0.14.0/epub_to_audiobook-0.14.0-py3-none-any.whl"
epub-to-audiobook --doctor
epub-to-audiobook --doctor --json
```

To upgrade to a newer wheel or change extras, repeat the install command with
the desired URL and extras, adding `--reinstall` after `uv tool install`.

## Manage either installation

If the command is missing, run `uv tool update-shell` and reopen the terminal.
Omit `[ui]` for the CLI alone or use `[ui,zh]` for OpenCC Chinese text conversion.
Use `uv tool list` to check your installation and `uv tool uninstall epub-to-audiobook` to remove it.

Run `epub-to-audiobook-ui` and open [localhost:7860](http://127.0.0.1:7860).
On Windows, start the server in a private local NTFS folder under your user profile.
Avoid junctions and shared folders.

## Install FFmpeg

Install both tools on the machine that runs the CLI or WebUI server.
The project Docker image already includes them. You can preview an EPUB
and export its text without either tool.

| Platform | Install command |
| --- | --- |
| Windows with [WinGet](https://github.com/microsoft/winget-pkgs/tree/master/manifests/g/Gyan/FFmpeg) | `winget install --id Gyan.FFmpeg --exact` |
| macOS with [Homebrew](https://formulae.brew.sh/formula/ffmpeg) | `brew install ffmpeg` |
| [Debian](https://packages.debian.org/stable/ffmpeg) or Ubuntu | `sudo apt install ffmpeg` |

For a [manual installation](https://ffmpeg.org/download.html), add the
directory containing both executables to `PATH`. Open a new terminal and
verify that both commands print a version.

```sh
ffmpeg -version
ffprobe -version
```

Restart the WebUI from that terminal. If you run it as a service, update
the service's `PATH` and restart the service.

## Run from source

Use a checkout for development or unreleased changes. For the WebUI install Node.js 22.22.2+ on the 22.x line or 24.15.0+ on the 24.x line. The frontend also accepts Node.js 26+. The following works in PowerShell and POSIX shells.

```sh
git clone https://github.com/p0n1/epub_to_audiobook.git
cd epub_to_audiobook
uv sync --locked --extra ui
npm --prefix frontend ci
npm --prefix frontend run build
uv run --no-sync epub-to-audiobook-ui
```

On Windows, keep the checkout in a private local NTFS folder under your user profile. If you already have a checkout, start at `uv sync`. Repeat the frontend build after UI changes. Add `--extra zh` to the sync command for OpenCC, or `--extra dev` for tests and Ruff. For just the CLI, run `uv sync --locked` and skip the npm steps. Prefix [CLI examples](cli.md) with `uv run --no-sync` when using this environment.

## Verify the checkout

After syncing, check the audio tools from the repository root and preview the included book without sending any text to a provider.

```sh
uv run --no-sync epub-to-audiobook --doctor
uv run --no-sync epub-to-audiobook examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub --tts edge --preview --json
```

Look for the title, author and chapter list. If you also installed the wheel,
use the `uv run --no-sync` prefix to keep using the checkout.
Continue with the [WebUI](webui.md) or [CLI](cli.md).
