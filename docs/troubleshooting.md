# Troubleshooting

## The shell cannot find the command

Run `uv tool list` to check a wheel installation. Run `uv tool update-shell`
and open a new terminal. If the wheel lacks `--doctor`, [upgrade with uv](installation.md#install-the-github-wheel-with-uv).
If the WebUI reports missing dependencies, reinstall with the `ui` extra.
Include `zh` too if you use Chinese conversion. See [installation](installation.md).

If a checkout reports `Failed to spawn`, run these commands from the
repository root. `--no-sync` skips installing the project and its dependencies.

```sh
uv sync --locked --extra ui
uv run --no-sync epub-to-audiobook --doctor
```

## FFmpeg or ffprobe is missing

Follow the [platform installation steps](installation.md#install-ffmpeg)
in the environment that runs the converter. With the installed wheel, run
[`epub-to-audiobook --doctor`](cli.md#check-the-environment).
For a manual check, run `ffmpeg -version` and `ffprobe -version`.
If the WebUI runs on a remote server, check that server's tools and restart
the service after updating its `PATH`.

## The WebUI does not open

- Check the address and port. If port 7860 is busy, run
  `epub-to-audiobook-ui --port 7861` and open [port 7861](http://127.0.0.1:7861).
- In a checkout, build the frontend with `npm --prefix frontend run build`
  after installing its dependencies.
- On Windows, use a private local NTFS folder under your user profile.
  If you installed an older wheel, [upgrade with uv](installation.md) and include `[ui]`.
- If a reverse proxy gets rejected, check the exact host and origin,
  including nonstandard ports. See [server settings](webui.md).
- For permission errors, check write access to both the output and data
  directories. See [container permissions](docker.md#permissions-and-storage).

## A provider is unavailable or the quote is unknown

Check the [provider settings](providers.md) in the process that runs the
conversion. The WebUI server reads its own environment. A configured
environment key takes priority over a saved key. Restart the server after
changing environment variables.

An unknown estimate means the converter lacks pricing information.
Confirm the model, destination and rates before proceeding. If a request
times out, the provider may already have charged for it.

## Piper cannot find a voice

Check that `--piper_path` points to the executable. Verify the model ID and
the matching `.onnx` and `.onnx.json` files in `PIPER_MODEL_DIR`. For local
execution, unset `PIPER_HOST`. For Wyoming, check reachability from the
converter’s own host or container. See [Piper setup](providers.md#piper).

## A chapter failed or the M4B is missing

Keep the original output directory and manifest. Check free space for
decoded audio and verify that the destination allows file replacement.
Preview with the same options, output directory and `--skip_existing` to
check reuse before retrying. Use a fresh folder for changed synthesis
settings. See [resume and publication](cli.md#resuming-and-publishing-a-book).

If the WebUI lost its connection during submission, check **Jobs** before
creating a second job. See [job recovery](webui.md#create-a-job).

## Reporting a problem

Include your OS, wheel version or source revision, provider, and the
smallest set of steps that reproduces the problem. Remove secrets,
private paths and book text. Never attach your server data directory.
