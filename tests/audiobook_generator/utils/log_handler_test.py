import logging
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from audiobook_generator.utils import log_handler


class TestLogHandler(unittest.TestCase):
    def test_file_handler_writes_utf8(self):
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "logs" / "test.log"
            logger = logging.Logger("test_utf8_logging")
            with patch.object(log_handler.logging, "getLogger", return_value=logger):
                log_handler.setup_logging("INFO", path)

            try:
                file_handler, = (handler for handler in logger.handlers if isinstance(handler, logging.FileHandler))
                self.assertEqual(file_handler.encoding, "utf-8")
                logger.info("Conversion complete ✅ 中文")
                self.assertIn("Conversion complete ✅ 中文", path.read_text(encoding="utf-8"))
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
