# Installation

`--doctor` performs a real `ffprobe` audio-stream JSON probe, rather than only
checking `ffprobe -version`. Older builds missing `packet_side_data`, including
Ubuntu 22.04's FFmpeg 4.4, automatically fall back to decode merging and can
still package M4B output.

## Install from PyPI with uv

We recommend [PyPI](https://pypi.org/project/epub-to-audiobook/) on Windows,
macOS and Linux. The package includes the built WebUI, so you can skip
Node.js and npm. Install [uv](https://docs.astral.sh/uv/getting-started/installation/)
and [FFmpeg](#install-ffmpeg) first. Python 3.11.5 or later is required.
The following command lets uv install Python 3.13 if needed.

```sh
uv tool install --python 3.13 "epub-to-audiobook[ui]"
epub-to-audiobook --doctor
```

If the command is missing, run `uv tool update-shell` and reopen the terminal.
Omit `[ui]` for the CLI alone or use `[ui,zh]` to include OpenCC Chinese
text conversion. For a machine-readable report, run `epub-to-audiobook --doctor --json`.

Run `epub-to-audiobook-ui` and open [localhost:7860](http://127.0.0.1:7860).
On Windows, start the server in a private local NTFS folder under your user profile.
Avoid junctions and shared folders.

For a one-off check without installing a persistent tool, run

```sh
uvx --python 3.13 epub-to-audiobook --doctor
```

## Upgrade or switch to PyPI

For an existing PyPI installation, run

```sh
uv tool upgrade epub-to-audiobook
```

If you installed from a GitHub wheel URL, run this once to switch to PyPI.
Include all the extras you want to keep, such as `[ui,zh]`. After that,
use the upgrade command above.

```sh
uv tool install --reinstall --python 3.13 "epub-to-audiobook[ui]"
epub-to-audiobook --doctor
```

Use `uv tool list` to check your installation and
`uv tool uninstall epub-to-audiobook` to remove it.

## Install the GitHub wheel with uv

If you need a direct download, open [GitHub Releases](https://github.com/p0n1/epub_to_audiobook/releases),
choose a release and copy the link to its `.whl` file under **Assets**.
Replace `WHEEL_URL` below with that link.

```sh
uv tool install --python 3.13 "epub-to-audiobook[ui] @ WHEEL_URL"
```

To switch to a newer wheel, use the new URL and add `--reinstall` after
`uv tool install`.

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

Use a checkout for development or unreleased changes. For the WebUI, use Node.js 26.15.0 (Active LTS) from [`.node-version`](../.node-version). The frontend supports 22.x from 22.22.2, 24.x from 24.15.0, and 26 or later. The following works in PowerShell and POSIX shells.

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
