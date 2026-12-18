import argparse
import datetime
import logging
import sys
from contextlib import contextmanager
from copy import copy
from pathlib import Path
from uuid import uuid4

from audiobook_generator.utils.logging_utils import redact_credentials


def parse_log_level(value):
    level = value.lower()
    if level not in ("debug", "info", "warning", "error", "critical"):
        raise argparse.ArgumentTypeError("expected debug, info, warning, error or critical")
    return level


class DiagnosticStream:
    """Collect split print() arguments before filtering non-logging stderr output."""

    def __init__(self, stream):
        self.stream = stream
        self.pending = ""

    def write(self, text):
        self.pending += text
        if "\n" in text or len(self.pending) >= 4096:
            self.flush()
        return len(text)

    def flush(self):
        if self.pending:
            text, self.pending = self.pending, ""
            self.stream.write(redact_credentials(text, argv=sys.argv[1:]))
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def _console(log_level, is_worker=False):
    # Logging is already filtered after formatting the complete record and traceback.
    stream = sys.stderr
    handler = logging.StreamHandler(stream.stream if isinstance(stream, DiagnosticStream) else stream)
    if log_level in ("DEBUG", logging.DEBUG):
        handler.setFormatter(get_formatter(is_worker))
    else:
        handler.setFormatter(_CredentialFormatter("%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"))
    return handler


class _CredentialFormatter(logging.Formatter):
    def format(self, record):
        record = copy(record)
        chapter = getattr(record, "chapter_idx", None)
        if record.name == "audiobook_generator.synthesis" and getattr(record, "synthesis_event", False) and chapter:
            record.msg = f"chapter={chapter} {record.msg}"
        return redact_credentials(super().format(record))


def get_formatter(is_worker):
    if is_worker:
        return _CredentialFormatter(
            "%(asctime)s - [Worker-%(process)d] - %(filename)s:%(lineno)d - %(funcName)s - %(levelname)s - %(message)s"
        )
    else:
        return _CredentialFormatter(
            "%(asctime)s - %(filename)s:%(lineno)d - %(funcName)s - %(levelname)s - %(message)s"
        )


def _install_handlers(log_level, handlers):
    root = logging.getLogger()
    project = logging.getLogger("audiobook_generator")
    # HTTP clients can log complete requests even when the CLI only wants project debug events.
    root.setLevel(logging.WARNING)
    project.setLevel(log_level)
    for handler in handlers:
        handler.setLevel(log_level)
        handler.addFilter(lambda r: r.levelno >= logging.WARNING or r.name == project.name
                          or r.name.startswith(project.name + "."))
    root.handlers = handlers


@contextmanager
def json_logging(log_level):
    root = logging.getLogger()
    project = logging.getLogger("audiobook_generator")
    handlers, level, project_level = root.handlers, root.level, project.level
    console = _console(log_level)
    try:
        _install_handlers(log_level or logging.INFO, [console])
        yield
    finally:
        root.handlers = handlers
        root.setLevel(level)
        project.setLevel(project_level)
        console.close()


def setup_logging(log_level, log_file=None, is_worker=False):
    root_logger = logging.getLogger()
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)
        handler.close()

    console_handler = _console(log_level, is_worker)

    if not log_file:
        log_file = generate_unique_log_path("app") # Default prefix "app"

    # Ensure the directory for the log file exists
    Path(log_file).parent.mkdir(parents=True, exist_ok=True)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(get_formatter(is_worker))
    _install_handlers(log_level, [console_handler, file_handler])


def generate_unique_log_path(prefix: str) -> Path:
    """Generates a unique log file path with a timestamp."""
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    log_dir = Path("logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / f"{prefix}_{timestamp}_{uuid4().hex}.log"
