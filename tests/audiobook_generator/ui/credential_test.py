import io
import logging
import sys
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from unittest.mock import patch


class CredentialTest(unittest.TestCase):
    def test_argument_errors(self):
        from audiobook_generator import cli
        from audiobook_generator.ui import cli as ui

        for launcher, args in ((cli, ["book.epub", "out", "--json"]), (ui, [])):
            with self.subTest(launcher=launcher.__name__):
                argv = [
                    "eta", *args, "--api-key", "first CANARY", "--token", "CANARY",
                    "--client-secret=other CANARY", "--unknown", "/tmp/book.epub",
                ]
                with (
                    patch.object(sys, "argv", argv),
                    redirect_stdout(io.StringIO()) as stdout,
                    redirect_stderr(io.StringIO()) as stderr,
                    self.assertRaises(SystemExit) as error,
                ):
                    launcher.main()
                self.assertEqual(error.exception.code, 2)
                self.assertEqual(stdout.getvalue(), "")
                self.assertIn("--unknown /tmp/book.epub", stderr.getvalue())
                self.assertNotIn("CANARY", stderr.getvalue())

    def test_json_help_keeps_proxy_example(self):
        from audiobook_generator import cli

        with (
            patch.object(sys, "argv", ["eta", "--json", "--help"]),
            redirect_stdout(io.StringIO()) as stdout,
            redirect_stderr(io.StringIO()) as stderr,
            self.assertRaises(SystemExit) as error,
        ):
            cli.main()
        self.assertEqual(error.exception.code, 0)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("http://[username:password@]proxy.server:port", stderr.getvalue())

    def test_terminal_credentials(self):
        from audiobook_generator.server.terminal import title_label
        from audiobook_generator.ui import cli as ui

        for flag in ("--access-key", "--key", "--client-secret", "--token", "--password", "--api-key"):
            with self.subTest(flag=flag):
                self.assertFalse(title_label(f"run {flag} demo123"))
        self.assertTrue(title_label("A Token of Friendship"))
        stream = io.StringIO()
        with ExitStack() as stack:
            handler = ui._TerminalHandler(stack, stream)
            record = logging.LogRecord("eta.webui", logging.INFO, "", 0, "--key %s", ("CANARY",), None)
            handler.handle(record)
        self.assertIn("[redacted]", stream.getvalue())
        self.assertNotIn("CANARY", stream.getvalue())
