import io
import logging
import os
import subprocess
import sys
import threading
import unittest
from contextlib import ExitStack
from unittest.mock import ANY, patch

import main_ui
from audiobook_generator.config.ui_config import UiConfig
from audiobook_generator.server.config import ServerConfig
from audiobook_generator.ui import cli


def configure_terminal(*args, log_config, **kwargs):
    config = log_config["handlers"]["default"]
    config["()"](stack=config["stack"], banner=config["banner"])


class UiCliTests(unittest.TestCase):
    def test_terminal_drains_normal_exit_in_order(self):
        stream = io.StringIO()
        with ExitStack() as stack:
            handler = cli._TerminalHandler(stack, stream, banner="version")
            handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
            for event in ("started", "succeeded"):
                handler.handle(logging.LogRecord("eta.webui", logging.INFO, "", 0, "%s", (event,), None))
        self.assertFalse(handler.thread.is_alive())
        self.assertEqual(stream.getvalue(), "version\nINFO: started\nINFO: succeeded\n")

    def test_unread_stderr_pipe_does_not_block_jobs_or_shutdown(self):
        self.assert_unread_stderr_exits(subprocess.PIPE)

    @unittest.skipUnless(os.name == "posix", "Requires a nonblocking POSIX pipe")
    def test_full_stderr_at_startup_does_not_block_the_banner(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        os.set_blocking(writer, False)
        with self.assertRaises(BlockingIOError):
            while True:
                os.write(writer, b"x" * 4096)
        os.set_blocking(writer, True)
        self.assert_unread_stderr_exits(writer)

    @unittest.skipUnless(hasattr(os, "openpty"), "Requires a POSIX pseudo-terminal")
    def test_unread_stderr_pty_does_not_block_jobs_or_shutdown(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        self.assert_unread_stderr_exits(slave)

    def assert_unread_stderr_exits(self, stderr):
        # Configure Uvicorn itself, stopping just before it would open a socket.
        code = """
import logging
from unittest.mock import patch
from audiobook_generator.ui import cli

def serve(server, *args, **kwargs):
    server.started = True
    for _ in range(5000):
        logging.getLogger("eta.webui").info("job %s", "x" * 1024)
    logging.getLogger("uvicorn.error").info("Stopping")

with patch("uvicorn.Server.run", serve), patch("audiobook_generator.server.app.create_app"):
    cli.main()
"""
        with subprocess.Popen([sys.executable, "-c", code], stderr=stderr) as proc:
            try:
                self.assertEqual(proc.wait(timeout=5), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_terminal_overflow_reports_drops_and_drains_on_recovery(self):
        blocked, resume = threading.Event(), threading.Event()

        class SlowStream(io.StringIO):
            def write(self, text):
                blocked.set()
                resume.wait(3)
                return super().write(text)

        stream = SlowStream()
        with ExitStack() as stack, patch.object(sys, "stderr", stream):
            handler = cli._TerminalHandler(stack)
            record = logging.makeLogRecord({"msg": "job event", "levelno": logging.INFO})
            handler.handle(record)
            try:
                self.assertTrue(blocked.wait(1))
                for _ in range(1000):
                    handler.handle(record)
                self.assertEqual(stream.getvalue(), "")
            finally:
                resume.set()
        self.assertIn("job event", stream.getvalue())
        self.assertIn("dropped", stream.getvalue())
        self.assertFalse(handler.thread.is_alive())

    def test_reexports(self):
        self.assertIs(main_ui.handle_args, cli.handle_args)
        self.assertIs(main_ui.main, cli.main)

    @patch.object(sys, "argv", ["ui", "--version"])
    @patch.dict(sys.modules, {"uvicorn": None, "PIL": None, "audiobook_generator.server.app": None})
    @patch("importlib.metadata.version", return_value="1.2.3")
    def test_version_without_ui_dependencies(self, version):
        with patch("sys.stdout", new_callable=io.StringIO) as out, self.assertRaises(SystemExit) as raised:
            cli.main()
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(out.getvalue(), "epub-to-audiobook-ui 1.2.3\n")
        version.assert_called_once_with("epub-to-audiobook")

    @patch.dict(os.environ, clear=True)
    def test_args(self):
        for args, expected in (
            ([], ("127.0.0.1", 7860)),
            (["--host", "0.0.0.0", "--port", "8080"], ("0.0.0.0", 8080)),
        ):
            with self.subTest(args=args), patch.object(sys, "argv", ["ui", *args]):
                config = cli.handle_args()
                self.assertIsInstance(config, UiConfig)
                self.assertEqual((config.host, config.port), expected)
                self.assertEqual(config.log_level, "info")

    @patch.object(sys, "argv", ["ui", "--log", "dEbUg"])
    def test_legacy_log_option(self):
        self.assertEqual(cli.handle_args().log_level, "debug")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "opaque-MixedCase-CANARY"})
    def test_invalid_log_level_never_echoes_the_argument(self):
        for flag in ("--log", "--log-level"):
            with (
                self.subTest(flag=flag),
                patch.object(sys, "argv", ["ui", flag, os.environ["OPENAI_API_KEY"]]),
                patch.object(sys, "stderr", new_callable=io.StringIO) as err,
            ):
                with self.assertRaises(SystemExit) as raised:
                    cli.main()
                self.assertEqual(raised.exception.code, 2)
                self.assertNotIn("canary", err.getvalue().lower())
                self.assertIn("critical", err.getvalue().lower())

    @patch.dict(os.environ, clear=True)
    @patch("audiobook_generator.server.app.create_app")
    @patch("uvicorn.run", side_effect=configure_terminal)
    @patch.object(cli, "package_version", return_value="1.2.3")
    def test_log_levels_only_enable_application_debug(self, version, run, create):
        from uvicorn.config import LOGGING_CONFIG

        for level in ("debug", "info", "warning", "error", "critical"):
            with (
                self.subTest(level=level),
                patch.object(sys, "argv", ["ui", "--log-level", level.upper()]),
                patch.object(sys, "stdout", new_callable=io.StringIO) as out,
                patch.object(sys, "stderr", new_callable=io.StringIO) as err,
            ):
                cli.main()
                kwargs = run.call_args.kwargs
                self.assertEqual(kwargs["log_level"], "info" if level == "debug" else level)
                self.assertFalse(kwargs["access_log"])
                config = kwargs["log_config"]
                self.assertEqual(config["loggers"]["eta.webui"], {
                    "level": level.upper(), "handlers": ["default"], "propagate": False,
                })
                self.assertEqual(config["handlers"]["default"]["stream"], "ext://sys.stderr")
                self.assertIn("%(asctime)s", config["formatters"]["default"]["fmt"])
                self.assertNotIn("%(asctime)s", LOGGING_CONFIG["formatters"]["default"]["fmt"])
                self.assertNotIn("root", config)
                self.assertNotIn("eta.webui", LOGGING_CONFIG["loggers"])
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(err.getvalue().count("epub-to-audiobook-ui 1.2.3"), int(level in ("debug", "info")))

    @patch.object(sys, "argv", ["ui", "--log-level", "trace"])
    def test_rejects_trace_logging(self):
        with patch.object(sys, "stderr", new_callable=io.StringIO), self.assertRaises(SystemExit) as error:
            cli.handle_args()
        self.assertEqual(error.exception.code, 2)

    @patch.dict(os.environ, {"ETA_HOST": "localhost", "ETA_PORT": "9000"})
    def test_environment_and_independent_overrides(self):
        from audiobook_generator.server import __main__ as server

        self.assertIs(server.main, cli.main)
        for args, host, port in (
            ([], "localhost", 9000),
            (["--host", "::1"], "::1", 9000),
            (["--port", "9001"], "localhost", 9001),
        ):
            with (
                self.subTest(args=args),
                patch.object(sys, "argv", ["ui", *args]),
                patch("uvicorn.run") as run,
                patch("audiobook_generator.server.app.create_app") as create,
            ):
                server.main()
                create.assert_called_once_with(ServerConfig(host=host, port=port))
                self.assertEqual(run.call_args.kwargs["host"], host)
                self.assertEqual(run.call_args.kwargs["port"], port)

    @patch.dict(os.environ, {"ETA_TRUST_PROXY_HEADERS": "1", "ETA_HOST": "::1", "ETA_PORT": "9999"})
    @patch.object(sys, "argv", ["ui", "--host", "localhost", "--port", "8123"])
    def test_launch(self):
        with (
            patch("uvicorn.run", side_effect=configure_terminal) as run,
            patch("audiobook_generator.server.app.create_app") as create,
            patch.object(sys, "stderr", new_callable=io.StringIO) as err,
        ):
            cli.main()
        self.assertIn(f"epub-to-audiobook-ui {cli.package_version()}", err.getvalue())
        create.assert_called_once_with(ServerConfig(host="localhost", port=8123))
        run.assert_called_once_with(
            create.return_value, host="localhost", port=8123, access_log=False,
            log_level="info", log_config=ANY,
            proxy_headers=True, forwarded_allow_ips="127.0.0.1,::1", ws="none",
        )

    @patch.object(sys, "argv", ["ui"])
    def test_missing_dependencies(self):
        with (
            patch.dict(sys.modules, {"uvicorn": None}),
            patch.object(sys, "stderr", new_callable=io.StringIO) as stderr,
            self.assertRaises(SystemExit) as error,
        ):
            cli.main()
        self.assertEqual(error.exception.code, 1)
        message = stderr.getvalue()
        self.assertIn("Web UI dependencies", message)
        self.assertIn("uv sync --locked --extra ui", message)
        self.assertLess(message.index('uv tool install --reinstall "epub-to-audiobook[ui]"'), message.index("uv sync"))
        self.assertIn('uv tool install --reinstall "epub-to-audiobook[ui] @ <wheel-url>"', message)
        self.assertIn("--extra zh", message)
        self.assertIn("[ui,zh]", message)
        self.assertNotIn("pip install", message)
