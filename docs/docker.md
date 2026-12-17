# Docker

Install [Docker](https://docs.docker.com/get-started/get-docker/) with Compose.
Examples use a POSIX shell from the repository root. The WebUI and CLI
examples use the registry’s `latest` tag. To run the code in your checkout,
build a local image and substitute its tag in the command or Compose file.

```sh
docker build -t epub-to-audiobook:local .
```

## WebUI

Set your provider credentials in the shell or a local `.env` file,
create `./audiobook_output` writable by the container user (UID 1000 by
default), and run the supplied Compose example. It publishes port 7860 on host
loopback, writes audiobooks to `./audiobook_output`, and stores server state
(SQLite database and saved credentials) in the `eta_data` Docker volume.

```bash
mkdir -p audiobook_output
docker compose -f docker-compose.webui.yml up
```

If you override `user:` (for example `user: "99:100"` on a NAS) or upgrade from
an older Compose setup that stored state in `./.eta_server`, replace the named
`eta_data` volume with a writable host directory outside the repository owned
by that UID (for example `/path/to/eta_server:/app/.eta_server`) or copy your
existing `.eta_server` contents into the volume.

Open [the WebUI](http://127.0.0.1:7860). Compose binds the server to
`0.0.0.0` inside the container and publishes it on host loopback. Set
`ETA_AUTH_TOKEN` to enable credential editing under the default policy.
Pass any additional [server variables](webui.md) explicitly in the service
environment, including profile key variables and a custom `PIPER_PORT`.

If you change the published port, include that port in the allowed host.
For example, with `127.0.0.1:8080:7860`, set
`ETA_ALLOWED_HOSTS: "127.0.0.1:8080"` in the service environment and open
[127.0.0.1:8080](http://127.0.0.1:8080). The server rejects unknown hosts.

## CLI

Run in a dedicated directory containing `book.epub`. The container sees that
directory at `/app`. Use interactive mode for cost confirmation and pass only
the credentials for the selected provider from your environment.

```sh
docker run --rm -v "$PWD:/app" ghcr.io/p0n1/epub_to_audiobook:latest book.epub --preview
docker run --rm -it -v "$PWD:/app" -e MS_TTS_KEY -e MS_TTS_REGION ghcr.io/p0n1/epub_to_audiobook:latest book.epub output --tts azure
docker run --rm -it -v "$PWD:/app" -e OPENAI_API_KEY ghcr.io/p0n1/epub_to_audiobook:latest book.epub output --tts openai
```

The [CLI Compose example](../docker-compose.example.yml) uses `--preview` by default.
Export `MS_TTS_KEY` and `MS_TTS_REGION` before running it. Review the estimate,
then remove `--preview` to synthesize the audiobook.

## Permissions and storage

The image runs as `appuser` (UID:GID `1000:1000`). For a NAS, match the account that owns the bind mount, e.g. `docker run --user 99:100 ...` on Unraid or Compose `user: "99:100"`. Before starting, create writable directories for the output, `/app/logs`, HOME, model cache and temporary files on the host. Bind mounts hide the image's directory permissions. Give the selected account permission to create and replace files there. The entrypoint falls back to a private temporary home when necessary. For persistent caches set `HOME=/app/home`, `PIPER_MODEL_DIR=/app/models` and `TMPDIR=/app/tmp` with writable mounts. Prefer an external Wyoming server via `PIPER_HOST` and `PIPER_PORT` to exposing the Docker socket.

## Kokoro

To run [Kokoro FastAPI](https://github.com/remsky/Kokoro-FastAPI) locally,
choose one container. The second command requires a compatible GPU runtime.

```bash
docker run -p 127.0.0.1:8880:8880 ghcr.io/remsky/kokoro-fastapi-cpu
```

For GPU acceleration, run

```bash
docker run --gpus all -p 127.0.0.1:8880:8880 ghcr.io/remsky/kokoro-fastapi-gpu
```

Clear any existing `OPENAI_BASE_URL` override. Then run the installed CLI in another terminal.

```bash
epub-to-audiobook path/to/book.epub output-dir --tts openai --openai_preset kokoro --voice_name "af_bella(3)+af_alloy(1)"
```

Alternatively, use the [Kokoro Compose example](../docker-compose.kokoro-example.yml).

The example binds Kokoro to localhost by default (`127.0.0.1:8880:8880`). From the repository root, set `PATH_TO_EPUB_FILE` to the host EPUB path and start Compose.

```bash
PATH_TO_EPUB_FILE=./Your_epub_file.epub docker compose -f docker-compose.kokoro-example.yml up --build
```

The converter reads the mounted book at `/epub_src/book.epub`. By default it writes to `/app/audiobook_output` in the container, which is `./audiobook_output` on the host. Set `OUTPUT_DIR` to a path relative to `/app` to save to another directory under the project mount.

Kokoro chooses the synthesis language from the voice prefix. For example, `af_bella` uses American English, `bf_emma` uses British English, and `zf_xiaobei` uses Mandarin Chinese. Set `VOICE_NAME` in Compose or pass `--voice_name` on the CLI. See the [Kokoro voice list](https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md).
