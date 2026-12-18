import argparse
import os
import sys

from audiobook_generator.config.ui_config import UiConfig
from audiobook_generator.version import package_version


def handle_args():
    parser = argparse.ArgumentParser(description="Start the EPUB to Audiobook Web UI")
    parser.add_argument("--version", action="version", version=f"epub-to-audiobook-ui {package_version()}")
    parser.add_argument("--host", default=os.getenv("ETA_HOST", "127.0.0.1"), help="Host address")
    parser.add_argument("--port", default=os.getenv("ETA_PORT", "7860"), type=int, help="Port number")

    ui_args = parser.parse_args()
    return UiConfig(ui_args)


def main():
    args = handle_args()
    try:
        import uvicorn
        from PIL import Image  # noqa: F401 - cover processing imports Pillow on demand

        from audiobook_generator.server.app import create_app
        from audiobook_generator.server.config import ServerConfig
    except ModuleNotFoundError as exc:
        if (exc.name or "").split(".")[0] not in {
            "fastapi", "uvicorn", "starlette", "pydantic", "multipart", "python_multipart", "PIL",
        }:
            raise
        print(
            "Web UI dependencies are not installed.\n"
            'From PyPI, run uv tool install --reinstall "epub-to-audiobook[ui]"\n'
            "From source, run uv sync --locked --extra ui\n"
            "With a wheel URL from GitHub Releases, run "
            'uv tool install --reinstall "epub-to-audiobook[ui] @ <wheel-url>"\n'
            "Include existing extras too. To keep OpenCC, add --extra zh or use [ui,zh].",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc

    config = ServerConfig(host=args.host, port=args.port)
    uvicorn.run(
        create_app(config),
        host=config.host,
        port=config.port,
        access_log=False,
        proxy_headers=config.trust_proxy_headers,
        forwarded_allow_ips="127.0.0.1,::1",
        ws="none",
    )
