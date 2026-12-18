import argparse
import logging
import os
import queue
import stat
import sys
import threading
from contextlib import ExitStack, redirect_stderr, suppress

from audiobook_generator.config.ui_config import UiConfig
from audiobook_generator.utils.log_handler import DiagnosticStream, parse_log_level
from audiobook_generator.utils.logging_utils import redact_credentials
from audiobook_generator.version import package_version


class _TerminalHandler(logging.Handler):
    """Never block the scheduler, cancellation or shutdown on a slow terminal."""

    def __init__(self, stack, stream=None, banner=None):
        super().__init__()
        self.stream = stream if stream is not None else sys.stderr
        self.fd = None
        with suppress(AttributeError, OSError, ValueError):
            fd = self.stream.fileno()
            if os.name == "posix" or stat.S_ISFIFO(os.fstat(fd).st_mode):
                self.fd = fd
        self.records = queue.Queue(maxsize=256)
        self.dropped = 0
        self.stopping = False
        self.thread = threading.Thread(target=self._drain, args=(banner,), daemon=True)
        self.thread.start()
        stack.callback(self.stop)

    def emit(self, record):
        try:
            self.records.put_nowait(record)
        except queue.Full:
            self.dropped += 1  # Never invoke handleError on the calling thread.

    def _write(self, line):
        line += "\n"
        if self.fd is None:
            self.stream.write(line)
            self.stream.flush()
        else:
            # A blocked write must not hold stderr's buffer lock at interpreter exit.
            data = line.encode(self.stream.encoding or "utf-8", "backslashreplace")
            while data:
                data = data[os.write(self.fd, data):]

    def _drain(self, banner):
        if banner:
            with suppress(Exception):
                self._write(banner)
        while not self.stopping or not self.records.empty():
            record = self.records.get()
            if record is None:
                return
            with suppress(Exception):  # A broken sink cannot safely log its own errors.
                self._write(redact_credentials(self.format(record)))
                with self.lock:
                    dropped, self.dropped = self.dropped, 0
                if dropped:
                    warning = logging.LogRecord(
                        "eta.webui", logging.WARNING, "", 0, "Terminal dropped %d messages", (dropped,), None,
                    )
                    self._write(self.format(warning))

    def stop(self):
        self.stopping = True
        with suppress(queue.Full):
            self.records.put_nowait(None)
        self.thread.join(timeout=0.5)


def handle_args():
    parser = argparse.ArgumentParser(description="Start the EPUB to Audiobook Web UI")
    parser.add_argument("--version", action="version", version=f"epub-to-audiobook-ui {package_version()}")
    parser.add_argument("--host", default=os.getenv("ETA_HOST", "127.0.0.1"), help="Host address")
    parser.add_argument("--port", default=os.getenv("ETA_PORT", "7860"), type=int, help="Port number")
    parser.add_argument(
        "--log-level", "--log", type=parse_log_level, metavar="LEVEL", default="info",
        help="Debug, info (default), warning, error or critical. Debug adds application events only.",
    )

    with redirect_stderr(DiagnosticStream(sys.stderr)):
        ui_args = parser.parse_args()
    return UiConfig(ui_args)


def main():
    args = handle_args()
    try:
        import uvicorn
        from PIL import Image  # noqa: F401 - cover processing imports Pillow on demand
        from uvicorn.config import LOGGING_CONFIG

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
    banner = f"epub-to-audiobook-ui {package_version()}" if args.log_level in ("debug", "info") else None
    # Share Uvicorn's formatted stderr handler without enabling request or library debug logs.
    loggers = {
        **LOGGING_CONFIG["loggers"],
        "eta.webui": {"handlers": ["default"], "level": args.log_level.upper(), "propagate": False},
    }
    default = LOGGING_CONFIG["formatters"]["default"]
    formatters = {
        **LOGGING_CONFIG["formatters"],
        "default": {**default, "fmt": "%(asctime)s " + default["fmt"]},
    }
    with ExitStack() as stack:
        handlers = {
            **LOGGING_CONFIG["handlers"],
            "default": {
                "()": _TerminalHandler, "stack": stack, "banner": banner,
                "formatter": "default", "stream": "ext://sys.stderr",
            },
        }
        uvicorn.run(
            create_app(config),
            host=config.host,
            port=config.port,
            log_config={**LOGGING_CONFIG, "loggers": loggers, "handlers": handlers, "formatters": formatters},
            log_level="info" if args.log_level == "debug" else args.log_level,
            access_log=False,
            proxy_headers=config.trust_proxy_headers,
            forwarded_allow_ips="127.0.0.1,::1",
            ws="none",
        )
