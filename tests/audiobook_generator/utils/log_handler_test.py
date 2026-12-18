import io
import json
import logging
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from audiobook_generator.utils import log_handler, logging_utils


class TestLogHandler(unittest.TestCase):
    @patch.dict(os.environ, clear=True)
    def test_credentials_preserve_debug_context(self):
        ordinary = "sk-SK sk-SK-LukasNeural /tmp/中文.epub C:\\books\\story.epub https://host/v1?lang=en-US&n=3"
        self.assertEqual(logging_utils.redact_credentials(ordinary), ordinary)
        self.assertEqual(logging_utils.redact_credentials("/tmp/Basic English/model.onnx"), "/tmp/Basic English/model.onnx")
        for title in ("Basic English", "The Key: A Novel", "Author <reader@example.com>"):
            with self.subTest(title=title):
                self.assertEqual(logging_utils.redact_credentials(title), title)
        for message in (
            "Authorization: Bearer CANARY", "Basic CANARY==", "Proxy-Authorization: Basic CANARY==",
            "Authorization: Token CANARY", "accessToken=CANARY", "clientSecret=CANARY",
            "Authorization: ApiKey CANARY", "https://CANARY@example.com/v1",
            '{"Authorization":"Bearer CANARY","api_key":"CANARY words"}',
            "{'X-API-Key': 'CANARY', 'client_secret': 'CANARY'}", "apiKey=CANARY", "password=CANARY",
            "https://user:CANARY@host/v1", "https://host/?token=CANARY&X-Amz-Signature=CANARY&sig=CANARY",
            "access_token=CANARY", "sk-proj-CANARY1234567890",
        ):
            with self.subTest(message=message):
                self.assertNotIn("CANARY", logging_utils.redact_credentials(message))
        url = "https://user:CANARY@host/v1?token=CANARY&lang=zh"
        clean = logging_utils.redact_credentials(url)
        self.assertIn("host/v1", clean)
        self.assertIn("&lang=zh", clean)
        self.assertNotIn("host/v1", logging_utils.redact_message(url))

    @patch.dict(os.environ, {"OPENAI_API_KEY": "sk", "GOOGLE_API_KEY": "1"}, clear=True)
    def test_short_keys_do_not_damage_locales_or_chunk_counts(self):
        for value in ("sk-SK", "sk-SK-LukasNeural", "chunk=1/3 chars=1024"):
            with self.subTest(value=value):
                self.assertEqual(logging_utils.redact_credentials(value), value)
        for value in ("1", "sk", "token=1", "api_key=sk"):
            with self.subTest(value=value):
                self.assertIn("[redacted]", logging_utils.redact_credentials(value))

    @patch.dict(os.environ, {"GEMINI_API_KEY": "  opaque-CANARY  ", "MY_CLOUD": "opaque-CUSTOM"}, clear=True)
    def test_endpoint_keys_accept_both_profile_formats_and_ignore_invalid_json(self):
        profile = {"id": "cloud", "key_env": "MY_CLOUD"}
        for value in ([profile], {"cloud": profile}):
            os.environ["ETA_OPENAI_ENDPOINTS"] = json.dumps(value)
            self.assertEqual(logging_utils.redact_credentials("opaque-CANARY opaque-CUSTOM"),
                             "[redacted] [redacted]")
        os.environ["ETA_OPENAI_ENDPOINTS"] = "invalid"
        self.assertNotIn("CANARY", logging_utils.redact_credentials("opaque-CANARY"))

    @patch.dict(os.environ, {"OPENAI_API_KEY": "opaque-CANARY"}, clear=True)
    def test_debug_console_file_and_traceback_are_filtered(self):
        with TemporaryDirectory() as folder, patch.object(sys, "stderr", new_callable=io.StringIO) as stderr:
            path = Path(folder, "debug.log")
            root = logging.getLogger()
            project = logging.getLogger("audiobook_generator")
            old_handlers, old_root, old_project = root.handlers, root.level, project.level
            root.handlers = []
            try:
                log_handler.setup_logging("DEBUG", path)
                logger = logging.getLogger("audiobook_generator.synthesis")
                logger.debug("voice=sk-SK-LukasNeural path=/tmp/book.mp3 key %s", "opaque-CANARY")
                logger.debug("Edge chunk=1/3", extra={"chapter_idx": 7, "synthesis_event": True})
                logging.getLogger("httpx").debug("private body")
                logging.getLogger("httpx").info("private HTTP request")
                try:
                    raise ValueError("Authorization: Basic CANARY")
                except ValueError:
                    logger.exception("provider failure")
                for log in (stderr.getvalue(), path.read_text(encoding="utf-8")):
                    self.assertIn("voice=sk-SK-LukasNeural path=/tmp/book.mp3", log)
                    self.assertRegex(log, r"log_handler_test\.py:\d+ - test_debug_console")
                    self.assertIn("chapter=7 Edge chunk=1/3", log)
                    self.assertIn("Traceback", log)
                    self.assertNotIn("CANARY", log)
                    self.assertNotIn("private body", log)
                    self.assertNotIn("private HTTP request", log)
            finally:
                for handler in root.handlers:
                    handler.close()
                root.handlers = old_handlers
                root.setLevel(old_root)
                project.setLevel(old_project)

    def test_credential_options_and_quoted_authorization(self):
        for message in (
            "--api-key CANARY", "--token lowercase", "--client-secret 'two CANARY'",
            '--access-key "two CANARY"', "--key CANARY", "--password CANARY",
            'Authorization: Bearer "two CANARY"', "Authorization: Basic 'two CANARY'",
        ):
            with self.subTest(message=message):
                stream = io.StringIO()
                print(message.split()[0], message.split(" ", 1)[1], "--voice Alice",
                      file=log_handler.DiagnosticStream(stream))
                record = logging.makeLogRecord({"msg": "%s --voice Alice", "args": (message,)})
                for output in (stream.getvalue(), log_handler.get_formatter(False).format(record)):
                    self.assertIn("[redacted] --voice Alice", output)
                    self.assertNotIn("CANARY", output)
                    self.assertNotIn("lowercase", output)
        ordinary = "The Secret Garden --voice Alice --token --help /tmp/--key notes.epub"
        self.assertEqual(logging_utils.redact_credentials(ordinary), ordinary)

    def test_file_handler_writes_utf8(self):
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "logs" / "test.log"
            logger = logging.Logger("test_utf8_logging")
            with (
                patch.object(log_handler.logging, "getLogger", return_value=logger),
                patch.object(sys, "stderr", new_callable=io.StringIO) as stderr,
            ):
                log_handler.setup_logging("INFO", path)

            try:
                file_handler, = (handler for handler in logger.handlers if isinstance(handler, logging.FileHandler))
                self.assertEqual(file_handler.encoding, "utf-8")
                logger.info("Conversion complete ✅ 中文")
                self.assertRegex(stderr.getvalue(), r"^\d\d:\d\d:\d\d INFO Conversion complete")
                self.assertIn("Conversion complete ✅ 中文", path.read_text(encoding="utf-8"))
                self.assertIn("test_file_handler_writes_utf8", path.read_text(encoding="utf-8"))
            finally:
                for handler in logger.handlers[:]:
                    logger.removeHandler(handler)
                    handler.close()

    def test_log_paths_are_unique_for_the_same_timestamp(self):
        with TemporaryDirectory() as temp_dir:
            log_dir = Path(temp_dir) / "logs"
            with (
                patch.object(log_handler, "Path", return_value=log_dir),
                patch.object(log_handler, "datetime") as clock,
            ):
                clock.datetime.now.return_value = datetime(2026, 12, 10, 12)
                first = log_handler.generate_unique_log_path("EtA")
                second = log_handler.generate_unique_log_path("EtA")

            self.assertNotEqual(first, second)
            for path in (first, second):
                self.assertEqual(path.parent, log_dir)
                self.assertTrue(path.name.startswith("EtA_2026-12-10_12-00-00"))
                self.assertEqual(path.suffix, ".log")
