import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openai import OpenAIError

from audiobook_generator.tts_providers.base_tts_provider import get_tts_provider
from main import handle_args, main


class TestHandleArgs(unittest.TestCase):

    @patch.dict(os.environ, clear=True)
    @patch("audiobook_generator.cli.AudiobookGenerator")
    @patch("subprocess.run")
    def test_doctor_json(self, run, generator):
        run.return_value.returncode = 0
        with patch("sys.argv", ["program", "--json", "--doctor"]), patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main(), 0)
            self.assertEqual(json.loads(out.getvalue()), {
                "ok": True, "ffmpeg": True, "ffprobe": True,
                "python": {"version": ".".join(map(str, sys.version_info[:3])), "minimum": "3.11.5", "ok": True},
            })
        generator.assert_not_called()
        self.assertEqual([c.args[0] for c in run.call_args_list], [["ffmpeg", "-version"], ["ffprobe", "-version"]])
        self.assertTrue(all(c.kwargs["timeout"] == 5 for c in run.call_args_list))

    @patch("audiobook_generator.cli.get_supported_tts_providers", side_effect=AssertionError)
    @patch("sys.version_info", (3, 11, 4))
    @patch("sys.argv", ["program", "--doctor", "--json"])
    @patch("subprocess.run")
    def test_doctor_old_python_without_provider_discovery(self, run, providers):
        run.return_value.returncode = 0
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main(), 1)
        data = json.loads(out.getvalue())
        self.assertFalse(data["ok"])
        self.assertFalse(data["python"]["ok"])

    def test_doctor_failure_and_usage(self):
        for flags in (["--preview"], ["--list_voices"], ["a", "b"], ["--tts", "azure"], ["--output_text"]):
            with patch("sys.argv", ["program", "--doctor", *flags]), patch("sys.stderr"), self.assertRaises(SystemExit) as exc:
                main()
            self.assertEqual(exc.exception.code, 2)
        for flags in ([], ["--json"]):
            with (
                patch("sys.argv", ["program", "--doctor", *flags]),
                patch("subprocess.run", side_effect=[PermissionError("/secret"), subprocess.TimeoutExpired("/secret", 5)]),
                patch("sys.stdout", new_callable=io.StringIO) as out,
            ):
                self.assertEqual(main(), 1)
                self.assertNotIn("/secret", out.getvalue())
                if flags:
                    data = json.loads(out.getvalue())
                    self.assertFalse(data["ok"] or data["ffmpeg"] or data["ffprobe"])
                else:
                    self.assertIn("PATH", out.getvalue())

    def test_preview_arguments(self):
        for flags in ([], ["--json"]):
            with patch("sys.argv", ["program", "book.epub", "--preview", *flags]):
                config = handle_args()
                self.assertTrue(config.preview)
                self.assertEqual(config.json, bool(flags))
                self.assertIsNone(config.output_folder)

    @patch("sys.argv", ["program", "--preview", "--", "--doctor"])
    def test_doctor_after_separator_is_filename(self):
        self.assertEqual(handle_args().input_file, "--doctor")

    def test_invalid_preview_arguments(self):
        for args in (["book.epub", "out", "--json"], ["--preview"], ["--preview", "--list_voices", "--json"],
                     ["--list_voices", "--json"], ["book.epub", "--preview", "--output_text"]):
            with self.subTest(args=args), patch("sys.argv", ["program", *args]), patch("sys.stderr"):
                with self.assertRaises(SystemExit):
                    handle_args()

    @patch.dict(os.environ, clear=True)
    def test_conversion_requires_credentials_at_provider_creation(self):
        for tts, error in (("azure", ValueError), ("openai", OpenAIError), ("gemini", ValueError)):
            with self.subTest(tts=tts), patch("sys.argv", ["program", "book.epub", "out", "--tts", tts]):
                config = handle_args()
                with self.assertRaisesRegex(error, "KEY"):
                    get_tts_provider(config)

    @patch.dict(os.environ, clear=True)
    def test_keyless_preview(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("audiobook_generator.core.audiobook_generator.get_book_parser") as factory,
            patch("audiobook_generator.cli.generate_unique_log_path", return_value=Path(folder) / "test.log") as log,
            patch("audiobook_generator.cli.setup_logging") as setup,
        ):
            parser = factory.return_value
            parser.get_book_title.return_value = "Book"
            parser.get_book_author.return_value = "Author"
            parser.get_book_cover.return_value = None
            title = "第二章 · What’s next?"
            parser.get_chapters.return_value = [("One", "Hello"), (title, "World!")]
            for tts, kind, pause in (
                ("azure", "estimated", " @BRK#"),
                ("openai", "unknown", "   "),
                ("gemini", "unknown", "   "),
                ("edge", "free", " @BRK#"),
                ("piper", "free", ". "),
            ):
                args = ["program", "book.epub", folder, "--preview", "--tts", tts]
                with self.subTest(tts=tts), patch("sys.argv", args):
                    self.assertEqual(main(), 0)
                    parser.get_chapters.assert_called_with(pause)
                for output in ([], [folder]):
                    log.reset_mock()
                    setup.reset_mock()
                    with (
                        self.subTest(tts=tts, output=output),
                        patch("sys.argv", ["program", "book.epub", *output, "--tts", tts,
                                           "--preview", "--json", "--chapter_start", "2"]),
                        patch("sys.stdout", new_callable=io.StringIO) as stdout,
                        patch("sys.stderr", new_callable=io.StringIO) as stderr,
                    ):
                        self.assertEqual(main(), 0, stderr.getvalue())
                        log.assert_not_called()
                        setup.assert_not_called()
                        self.assertIn("Book title: Book", stderr.getvalue())
                        self.assertTrue(stdout.getvalue().isascii())
                        data = json.loads(stdout.getvalue())
                        cost = data.pop("cost_estimate")
                        self.assertEqual(cost["kind"], kind)
                        self.assertEqual(cost["amount"], {"estimated": 0.016, "free": 0.0, "unknown": None}[kind])
                        self.assertEqual(bool(cost["note"]), kind == "unknown")
                        self.assertEqual(data, dict(
                            book_title="Book", book_author="Author", tts=tts, chapter_start=2, chapter_end=2,
                            total_chapters=2, selected_chapters=1, total_chars=6,
                            chapters=[dict(idx=2, title=title, char_count=6)],
                        ))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_voice_listing_skips_conversion_and_logging(self):
        with (
            patch("audiobook_generator.cli.generate_unique_log_path") as log,
            patch("audiobook_generator.cli.setup_logging") as setup,
            patch("audiobook_generator.cli.AudiobookGenerator") as generator,
            patch("builtins.print") as output,
        ):
            for flags in ([], ["--preview"]):
                with patch("sys.argv", ["program", "--tts", "gemini", *flags, "--list_voices"]):
                    output.reset_mock()
                    self.assertEqual(main(), 0)
                    output.assert_any_call("Kore")
            log.assert_not_called()
            setup.assert_not_called()
            generator.assert_not_called()

    def test_compatible_listing(self):
        with patch("sys.argv", ["program", "--tts", "openai", "--openai_preset", "kokoro",
                                "--openai_base_url", "http://localhost/v1", "--list_voices"]):
            config = handle_args()
        self.assertTrue(config.list_voices)
        self.assertIsNone(config.input_file)
        self.assertIsNone(config.output_folder)
        self.assertEqual(config.openai_preset, "kokoro")
        self.assertEqual(config.openai_base_url, "http://localhost/v1")
        config.openai_base_url = "https://user@host"
        with patch("sys.stderr"):
            self.assertEqual(main(config), 1)

    # Test azure arguments
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--tts', 'azure'])
    def test_azure_args(self):
        config = handle_args()
        self.assertEqual(config.tts, 'azure')
        self.assertIsNone(config.filename_template)
        self.assertFalse(config.remove_urls)
        self.assertFalse(config.output_m4b)
        self.assertEqual(config.footnote_mode, 'keep')
        self.assertEqual(config.zh_convert, 'none')

    @patch('sys.argv', [
        'program', 'input_file.epub', 'output_folder', '--remove_urls',
        '--footnote_mode', 'inline', '--zh_convert', 't2s', '--filename_template', '{idx:04d} - {title}',
    ])
    def test_epub_cleanup_args(self):
        config = handle_args()
        self.assertEqual(config.filename_template, '{idx:04d} - {title}')
        self.assertTrue(config.remove_urls)
        self.assertEqual(config.footnote_mode, 'inline')
        self.assertEqual(config.zh_convert, 't2s')

    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--output_m4b'])
    def test_output_m4b_arg(self):
        self.assertTrue(handle_args().output_m4b)

    # Test openai arguments
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--tts', 'openai'])
    def test_openai_args(self):
        config = handle_args()
        self.assertEqual(config.tts, 'openai')

    @patch('sys.argv', [
        'program', 'input_file.epub', 'output_folder', '--tts', 'piper',
        '--skip_existing', '--piper_noise_scale', '0.0', '--piper_noise_w_scale', '0.8',
    ])
    def test_resume_and_piper_noise_args(self):
        config = handle_args()
        self.assertTrue(config.skip_existing)
        self.assertEqual(config.piper_noise_scale, 0.0)
        self.assertEqual(config.piper_noise_w_scale, 0.8)

    # Test unsupported TTS provider
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--tts', 'unsupported_tts'])
    def test_unsupported_tts(self):
        with self.assertRaises(SystemExit):  # argparse exits with SystemExit on error
            handle_args()

    # Test missing required input_file argument
    @patch('sys.argv', ['program', 'output_folder', '--tts', 'azure'])
    def test_missing_input_file(self):
        with self.assertRaises(SystemExit):
            handle_args()

    # Test invalid log level argument
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--log', 'INVALID_LOG_LEVEL'])
    def test_invalid_log_level(self):
        with self.assertRaises(SystemExit):
            handle_args()


if __name__ == '__main__':
    unittest.main()
