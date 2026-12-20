import io
import json
import subprocess
import sys
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core import audiobook_generator as generator
from audiobook_generator.core.audio_io import merge_audio_segments
from audiobook_generator.utils.filename_sanitizer import make_safe_filename
from tests.test_utils import wav_tone


class TestAudiobookGenerator(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output_folder = directory.name
        self.config = GeneralConfig(SimpleNamespace(
            output_folder=self.output_folder, chapter_start=1, chapter_end=-1, worker_count=1
        ))
        self.generator = generator.AudiobookGenerator(self.config)

    def assert_failed_manifest_only(self):
        folder = Path(self.output_folder)
        self.assertEqual({p.name for p in folder.iterdir()}, {".eta.lock", ".eta_manifest.json"})
        manifest = json.loads((folder / ".eta_manifest.json").read_bytes())
        self.assertEqual(manifest["status"], "failed")
        self.assertFalse(manifest["book_ready"])

    @patch.dict("os.environ", PATH="")
    @patch.object(generator, "get_tts_provider")
    def test_direct_chapter_requires_ffmpeg(self, factory):
        factory.return_value.get_output_file_extension.return_value = "mp3"
        self.assertFalse(self.generator.process_chapter(1, "Chapter", "Hello"))
        factory.return_value.text_to_speech.assert_not_called()

    @patch.object(generator, "get_tts_provider")
    def test_direct_chapter_without_ffprobe(self, factory):
        self.config.tts = "openai"
        provider = factory.return_value
        provider.get_output_file_extension.return_value = "mp3"
        provider.text_to_speech.side_effect = lambda _, path, tags: Path(path).write_bytes(wav_tone(80, 220).getvalue())
        with patch("audiobook_generator.core.audio_tools.available", side_effect=lambda tool: tool == "ffmpeg"):
            self.assertFalse(self.generator.process_chapter(7, "Long", "x" * 1801))
            provider.text_to_speech.assert_not_called()
            self.assertTrue(self.generator.process_chapter(7, "Short", "Hello"))

    def test_skip_existing_only_skips_chapters_with_audio_files(self):
        chapter = (1, "Chapter", "Chapter text.")
        filename = make_safe_filename("Chapter", 1, self.output_folder, ".mp3", collision_check=False)
        output_file = Path(self.output_folder) / filename
        self.config.skip_existing = True

        with patch.object(generator, "get_tts_provider") as get_provider:
            provider = get_provider.return_value
            provider.get_output_file_extension.return_value = "mp3"

            output_file.write_bytes(wav_tone(80, 220).getvalue())
            self.assertTrue(self.generator.process_chapter(*chapter))
            provider.text_to_speech.assert_not_called()
            self.assertEqual(output_file.read_bytes(), wav_tone(80, 220).getvalue())

            output_file.unlink()

            def failed_export(text, path, tags):
                Path(path).write_bytes(b"partial")
                raise OSError("export failed")

            provider.text_to_speech.side_effect = failed_export
            with self.assertLogs(generator.__name__, level="ERROR"):
                self.assertFalse(self.generator.process_chapter(*chapter))
            self.assert_failed_manifest_only()

            output_file.touch()
            provider.text_to_speech.side_effect = lambda text, path, tags: Path(path).write_bytes(wav_tone(80, 440).getvalue())
            self.assertTrue(self.generator.process_chapter(*chapter))
            self.assertEqual(output_file.read_bytes(), wav_tone(80, 440).getvalue())
            self.assertEqual(provider.text_to_speech.call_count, 2)

    def test_confirmation_depends_on_provider_and_prompt_options(self):
        for is_free, no_prompt, preview, should_prompt in (
            (False, False, False, True),
            (True, False, False, False),
            (False, True, False, False),
            (False, False, True, False),
        ):
            with (
                self.subTest(is_free=is_free, no_prompt=no_prompt, preview=preview),
                patch.object(generator, "get_book_parser") as get_parser,
                patch.object(generator, "get_tts_provider") as get_provider,
                patch.object(generator, "confirm_conversion") as confirm,
            ):
                parser = get_parser.return_value
                parser.get_book_title.return_value = "Book"
                parser.get_book_author.return_value = "Author"
                parser.get_book_cover.return_value = None
                parser.get_chapters.return_value = [("Chapter", "Chapter text.")]
                provider = get_provider.return_value
                provider.is_free.return_value = is_free
                provider.estimate_cost.return_value = 0.0
                provider.get_output_file_extension.return_value = "mp3"
                provider.text_to_speech.side_effect = (
                    lambda text, path, tags: Path(path).write_bytes(wav_tone(80, 440).getvalue())
                )
                self.config.no_prompt = no_prompt
                self.config.preview = preview

                self.assertEqual(self.generator.run(), 0)

                if should_prompt:
                    confirm.assert_called_once_with()
                else:
                    confirm.assert_not_called()
                if preview:
                    provider.text_to_speech.assert_not_called()
                else:
                    provider.text_to_speech.assert_called_once()
                    text, _, tags = provider.text_to_speech.call_args.args
                    self.assertEqual(text, "Chapter text.")
                    self.assertEqual((tags.idx, tags.title, tags.book_title, tags.author), (1, "Chapter", "Book", "Author"))
                self.assertEqual(self.generator.book_title, "Book")

    def test_confirmation_returns_decision(self):
        with patch("builtins.input", side_effect=["Y", "n", EOFError]):
            self.assertTrue(generator.confirm_conversion())
            self.assertFalse(generator.confirm_conversion())
            self.assertFalse(generator.confirm_conversion())

    def test_nonfinite_preview_returns_json_error(self):
        from audiobook_generator.tts_providers.base_tts_provider import CostEstimate

        provider = self.mock_conversion_dependencies(is_free=False).return_value
        provider.get_cost_estimate.return_value = CostEstimate("estimated", float("nan"))
        self.config.json = self.config.preview = True
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(self.generator.run(), 1)
            self.assertFalse(json.loads(out.getvalue())["ok"])

    def test_closed_stdin_declines(self):
        self.mock_conversion_dependencies(is_free=False)
        self.config.json = True
        closed = io.StringIO()
        closed.close()
        with patch("sys.stdin", closed), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(self.generator.run(), 4)

    def test_detached_confirmation(self):
        self.mock_conversion_dependencies(is_free=False)
        self.config.json = True
        with patch("sys.stdin", None), patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(self.generator.run(), 4)
            self.assertEqual(json.loads(out.getvalue())["status"], "declined")
        with patch("builtins.input", side_effect=OSError):
            self.assertFalse(generator.confirm_conversion())

    @patch.dict("os.environ", OPENAI_COMPATIBLE_API_KEY="  compatible-secret  ")
    def test_sanitized_failure_logs(self):
        provider = self.mock_conversion_dependencies().return_value
        provider.text_to_speech.side_effect = ValueError("HTTP 429 (compatible-secret) token=CANARY private prose")
        with self.assertLogs("audiobook_generator.core", "DEBUG") as logs:
            self.assertEqual(self.generator.run(), 1)
        self.assertNotIn("CANARY", str(logs.output))
        self.assertNotIn("compatible-secret", str(logs.output))
        self.assertNotIn("private prose", str(logs.output))
        self.assertTrue(any("synthesis_failed" in line and "ERROR" in line for line in logs.output))

    def test_failure_advice_in_cli_logs(self):
        with self.assertLogs(generator.logger, level="ERROR") as logs:
            for kind, detail in (
                ("chapter_failed", generator.diagnostic("timeout")),
                ("failed", generator.diagnostic("publication_failed")),
                ("failed", {"code": "private prose"}),
                ("failed", None),
            ):
                generator._log_chapter_event(generator.ConversionEvent(
                    kind, 1, "private prose", diagnostic=detail,
                ))
        self.assertEqual([record.getMessage() for record in logs.records], [
            "Chapter 1 failed during synthesis (timeout) Check provider latency and retry with fewer workers.",
            "Conversion failed: publication_failed Check output permissions and available disk space.",
            "Conversion failed: see chapter errors",
            "Conversion failed: see chapter errors",
        ])

    def test_json_diagnostics_for_bad_audio_and_timeout(self):
        provider = self.mock_conversion_dependencies().return_value
        self.config.json = True

        def synthesize(text, path, tags):
            if tags.idx == 2:
                raise TimeoutError("private prose")
            Path(path).write_bytes(b"invalid audio")

        provider.text_to_speech.side_effect = synthesize
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(self.generator.run(), 1)
            data = json.loads(out.getvalue())
            self.assertEqual(data["failed_chapters"], [1, 2])
            self.assertEqual(data["diagnostics"], [
                dict(code="invalid_audio", stage="validation", retryable=False, chapter_idx=1),
                dict(code="timeout", stage="synthesis", retryable=True, chapter_idx=2),
            ])

    def test_json_noninteractive_decline(self):
        provider = self.mock_conversion_dependencies(is_free=False).return_value
        self.config.json = True
        with patch("sys.stdin", io.StringIO("y")), patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(self.generator.run(), 4)
            self.assertEqual(json.loads(out.getvalue())["status"], "declined")
        provider.text_to_speech.assert_not_called()

    def test_mismatched_voice_warns_in_preview_and_conversion_without_switching(self):
        provider = self.mock_conversion_dependencies().return_value
        generator.get_book_parser.return_value.get_book_language.return_value = "zh"
        self.config.json = True
        self.config.tts = "edge"
        self.config.language = "en-US"
        self.config.voice_name = "en-US-GuyNeural"
        for preview in (True, False):
            self.config.preview = preview
            with (
                self.subTest(preview=preview),
                patch("sys.stdout", new_callable=io.StringIO) as out,
                self.assertLogs(generator.__name__, "WARNING") as logs,
            ):
                self.assertEqual(self.generator.run(), 0)
                if preview:
                    data = json.loads(out.getvalue())
                    self.assertEqual((data["book_language"], data["language_source"], data["suggested_language"]),
                                     ("zh", "metadata", "zh-CN"))
                    provider.text_to_speech.assert_not_called()
                self.assertIn("--language zh-CN", str(logs.output))
                self.assertEqual((self.config.language, self.config.voice_name), ("en-US", "en-US-GuyNeural"))

    def test_json_conversion_and_reuse(self):
        self.config.input_file = __file__
        provider = self.mock_conversion_dependencies().return_value
        self.config.json = True
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(self.generator.run(), 0)
            data = json.loads(out.getvalue())
            self.assertEqual(data["completed_chapters"], [1, 2])
            self.assertEqual(data["status"], "completed")
            self.assertTrue(Path(data["manifest"]).is_file())
        self.config.skip_existing = self.config.preview = True
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(self.generator.run(), 0)
            data = json.loads(out.getvalue())
            self.assertEqual(data["skipped_chapters"], [1, 2])
            self.assertEqual(data["billable_chars"], 0)
            self.assertEqual(data["chapters"][0]["action"], "reuse")
            self.assertEqual(data["cost_estimate"]["kind"], "free")
        self.config.preview = self.config.skip_existing = False
        provider.text_to_speech.side_effect = ValueError("sk-CANARY")
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(self.generator.run(), 1)
            self.assertNotIn("CANARY", out.getvalue())
            self.assertEqual(json.loads(out.getvalue())["failed_chapters"], [1, 2])

    def test_missing_epub_returns_fatal_error(self):
        self.config.input_file = str(Path(self.output_folder) / "missing.epub")
        with self.assertLogs(generator.__name__, level="ERROR") as logs:
            self.assertEqual(self.generator.run(), 1)
        self.assertIn("missing.epub", str(logs.output))
        self.assertNotIn(self.output_folder, str(logs.output))

    def test_cli_unsupported_file_requires_epub_without_repeating_path(self):
        self.config.input_file = "private-content.pdf"
        with self.assertLogs(generator.__name__, "ERROR") as logs:
            self.assertEqual(self.generator.run(), 1)
        self.assertIn("requires an EPUB", str(logs.output))
        self.assertNotIn("private-content", str(logs.output))

    def test_plain_preview_reports_matching_book_and_resolved_voice(self):
        from tests.quality.books import write_book

        path = Path(self.output_folder) / "book.epub"
        write_book(path, "zh")
        self.config.input_file = str(path)
        self.config.title_mode = "auto"
        self.config.newline_mode = "double"
        self.config.preview = True
        self.config.tts = "edge"
        self.config.language = "zh-CN"
        with self.assertLogs(generator.__name__, "INFO") as logs:
            self.assertEqual(self.generator.run(), 0)
        self.assertIn("Book language: zh (metadata)", str(logs.output))
        self.assertIn("Narration: edge, zh-CN, zh-CN-YunxiNeural", str(logs.output))

    def test_auto_chinese_preview_conversion_and_explicit_reuse_agree(self):
        from audiobook_generator.tts_providers.edge_tts_provider import EdgeTTSProvider
        from tests.quality.books import write_book

        path = Path(self.output_folder) / "book.epub"
        write_book(path, "zh")
        self.config.input_file = str(path)
        self.config.title_mode, self.config.newline_mode = "auto", "double"
        self.config.footnote_mode = "inline"
        self.config.tts, self.config.language = "edge", "en-US"
        self.config.auto_language = self.config.preview = self.config.json = True

        calls = []

        def synthesize(provider, text, filename, tags):
            calls.append((provider.config.language, provider.config.voice_name, text))
            Path(filename).write_bytes(wav_tone(80, 440).getvalue())

        with patch.object(EdgeTTSProvider, "text_to_speech", synthesize):
            with patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(self.generator.run(), 0)
                data = json.loads(out.getvalue())
            self.assertEqual((data["language"], data["voice_name"]), ("zh-CN", "zh-CN-YunxiNeural"))
            self.assertIsNone(data["suggested_language"])
            self.assertFalse(calls)
            self.config.preview = self.config.json = False
            with self.assertLogs("audiobook_generator", "DEBUG") as logs:
                self.assertEqual(self.generator.run(), 0)
            self.assertEqual(calls[0][:2], ("zh-CN", "zh-CN-YunxiNeural"))
            self.assertIn("注解：", calls[0][2])
            text = "\n".join(logs.output)
            for label in ("Book language: zh (metadata)", "Narration: edge, zh-CN, zh-CN-YunxiNeural",
                          f"Plan: selected=1 reuse=0 synthesize=1 total=1 billable_chars={data['billable_chars']} workers=1",
                          "1/1", "elapsed=", "completed=1", "validated", "online"):
                self.assertIn(label, text)
            self.assertTrue(any(r.levelname == "INFO" and getattr(r, "chapter_idx", None) == 1
                                and "validated bytes=" in r.getMessage() for r in logs.records))
            self.assertNotIn("小船泊在", text)
            self.config.auto_language = False
            self.config.language, self.config.skip_existing = "zh-CN", True
            with self.assertLogs("audiobook_generator", "DEBUG") as logs:
                self.assertEqual(self.generator.run(), 0)
            self.assertIn("selected=1 reuse=1 synthesize=0", str(logs.output))
            self.assertIn("Reuse check: verified=1 legacy=0", str(logs.output))
            self.assertNotIn("online", str(logs.output))
            self.assertEqual(len(calls), 1)

    def test_bad_metadata_preview_and_real_plan_agree_on_inline_notes(self):
        from audiobook_generator.tts_providers.edge_tts_provider import EdgeTTSProvider
        from tests.quality.books import BOOKS, write_book

        path = Path(self.output_folder) / "book.epub"
        first, notes = BOOKS["zh"]
        prose = "这是一个安静的小村庄，我们一直住在这里，他们已经回来了。" * 40
        with patch.dict(BOOKS, en=[(*first[:3], first[3] + f"<p>{prose}</p>"), notes]):
            write_book(path)
        self.config.input_file = str(path)
        self.config.title_mode, self.config.newline_mode = "auto", "double"
        self.config.footnote_mode = "inline"
        self.config.tts, self.config.language = "edge", "en-US"
        self.config.auto_language = self.config.preview = self.config.json = True
        with patch.object(EdgeTTSProvider, "text_to_speech") as speak:
            speak.side_effect = lambda text, path, tags: Path(path).write_bytes(wav_tone(80, 440).getvalue())
            with patch("sys.stdout", new_callable=io.StringIO) as out, self.assertLogs(generator.__name__, "WARNING") as logs:
                self.assertEqual(self.generator.run(), 0)
                data = json.loads(out.getvalue())
            self.assertEqual((data["declared_language"], data["book_language"], data["language_source"],
                              data["book_language_warning"]), ("en", "zh", "text", "metadata_conflict"))
            self.assertEqual((data["language"], data["voice_name"]), ("zh-CN", "zh-CN-YunxiNeural"))
            self.assertIsNone(data["suggested_language"])
            self.assertIn("metadata", str(logs.output))
            self.assertNotIn(prose[:20], str(logs.output))
            self.config.preview = self.config.json = False
            self.assertEqual(self.generator.run(), 0)
            text = speak.call_args.args[0]
            self.assertIn("注解：", text)
            self.assertEqual(len("\n\n".join(text.paragraphs)), data["billable_chars"])
            self.config.skip_existing = True
            self.config.auto_language = False
            with self.assertLogs(generator.__name__, "ERROR") as logs:
                self.assertEqual(self.generator.run(), 1)
            self.assertIn("Manifest conflict", str(logs.output))
            self.config.language = "zh-CN"
            self.assertEqual(self.generator.run(), 0)
            speak.assert_called_once()

    def test_mixed_preview_warns_without_suggesting_a_single_language(self):
        self.mock_conversion_dependencies()
        parser = generator.get_book_parser.return_value
        parser.get_book_language.return_value = "zh"
        text = "这是一个安静的小村庄，我们一直住在这里。 We have always lived in this quiet village. " * 40
        parser.get_chapters.return_value = [("One", text)]
        self.config.tts, self.config.language = "edge", "en-US"
        self.config.auto_language = self.config.preview = self.config.json = True
        with patch("sys.stdout", new_callable=io.StringIO) as out, self.assertLogs(generator.__name__, "WARNING") as logs:
            self.assertEqual(self.generator.run(), 0)
            data = json.loads(out.getvalue())
        self.assertEqual((data["book_language_warning"], data["language"], data["suggested_language"]),
                         ("mixed", "en-US", None))
        self.assertIn("mixed", str(logs.output).lower())
        self.assertNotIn(text[:20], str(logs.output))

    def test_plain_preview_reports_piper_model_as_voice(self):
        self.mock_conversion_dependencies()
        self.config.preview = True
        self.config.tts = "piper"
        self.config.language = "en-US"
        self.config.model_name = "en_US-lessac-medium"
        self.config.voice_name = "ignored"
        with self.assertLogs(generator.__name__, "INFO") as logs:
            self.assertEqual(self.generator.run(), 0)
        self.assertIn("Narration: piper, en-US, en_US-lessac-medium", str(logs.output))
        self.assertNotIn("ignored", str(logs.output))
        self.config.model_name = "/tmp/voices/sk-SK model.onnx"
        with self.assertLogs(generator.__name__, "INFO") as logs:
            self.assertEqual(self.generator.run(), 0)
        self.assertIn("/tmp/voices/sk-SK model.onnx", str(logs.output))

    def test_plain_preview_hides_unsafe_voice_values(self):
        self.mock_conversion_dependencies()
        self.config.preview = True
        self.config.tts = "openai"
        self.config.language = "en-US"
        self.config.voice_name = "alloy\nprivate-content"
        with self.assertLogs(generator.__name__, "INFO") as logs:
            self.assertEqual(self.generator.run(), 0)
        self.assertIn("Narration: openai, en-US, [redacted]", str(logs.output))
        self.assertNotIn("private-content", str(logs.output))

    def test_cli_hides_parser_exceptions_including_metadata_and_legacy_chapters(self):
        self.mock_conversion_dependencies()
        parser = generator.get_book_parser.return_value
        for method in (generator.get_book_parser, parser.get_parsed_chapters,
                       parser.get_chapters, parser.get_book_title, parser.get_book_language):
            with self.subTest(method=method):
                with self.assertLogs(generator.__name__, "ERROR") as logs:
                    method.side_effect = ValueError("private-book-marker")
                    self.assertEqual(self.generator.run(), 1)
                    method.side_effect = None
                self.assertNotIn("private-book-marker", str(logs.output))
                self.assertIn("Repair or re-export the EPUB", str(logs.output))

    def test_cli_retains_opencc_and_rule_guidance_without_rule_text(self):
        from tests.quality.books import write_book

        path = Path(self.output_folder) / "book.epub"
        write_book(path, "zh")
        self.config.input_file = str(path)
        self.config.title_mode = "auto"
        self.config.newline_mode = "double"
        self.config.zh_convert = "t2s"
        with (
            patch.dict(sys.modules, opencc=None),
            patch.object(generator, "get_tts_provider") as factory,
            self.assertLogs(generator.__name__, "ERROR") as logs,
        ):
            factory.return_value.get_break_string.return_value = " "
            self.assertEqual(self.generator.run(), 1)
        self.assertIn("uv sync --locked --extra zh", str(logs.output))

        rules = Path(self.output_folder) / "rules.txt"
        rules.write_text("# rules\nx==\\g<PRIVATE_RULE>\n", encoding="utf-8")
        self.config.search_and_replace_file = str(rules)
        with self.assertLogs(generator.__name__, "ERROR") as logs:
            self.assertEqual(self.generator.run(), 1)
        self.assertIn("rule at line 2", str(logs.output))
        self.assertNotIn("PRIVATE_RULE", str(logs.output))

    def test_cli_retains_chapter_selection_and_provider_errors(self):
        factory = self.mock_conversion_dependencies()
        self.config.chapter_start = 4
        with self.assertLogs(generator.__name__, "ERROR") as logs:
            self.assertEqual(self.generator.run(), 1)
        self.assertIn("Chapter start index 4 is out of range", str(logs.output))
        factory.side_effect = ValueError("Unsupported language")
        with self.assertLogs(generator.__name__, "ERROR") as logs:
            self.assertEqual(self.generator.run(), 1)
        self.assertIn("Unsupported language", str(logs.output))

    def test_main_script_exits_one_for_missing_epub(self):
        script = Path(__file__).resolve().parents[3] / "main.py"
        result = subprocess.run(
            [sys.executable, str(script), "missing.epub", "output", "--no_prompt"],
            cwd=self.output_folder, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("missing.epub", result.stderr)
        self.assertFalse((Path(self.output_folder) / "output").exists())

    def mock_conversion_dependencies(self, is_free=True):
        parser_patch = patch.object(generator, "get_book_parser")
        parser = parser_patch.start().return_value
        self.addCleanup(parser_patch.stop)
        parser.get_book_title.return_value = "Book"
        parser.get_book_author.return_value = "Author"
        parser.get_book_cover.return_value = None
        parser.get_chapters.return_value = [("First", "First text."), ("Second", "Second text.")]
        provider_patch = patch.object(generator, "get_tts_provider")
        factory = provider_patch.start()
        self.addCleanup(provider_patch.stop)
        provider = factory.return_value
        provider.is_free.return_value = is_free
        provider.estimate_cost.return_value = 0.0
        provider.get_output_file_extension.return_value = "mp3"
        provider.text_to_speech.side_effect = lambda text, path, tags: Path(path).write_bytes(wav_tone(80, 440).getvalue())
        return factory

    def test_all_failed_returns_one(self):
        provider = self.mock_conversion_dependencies().return_value
        provider.text_to_speech.side_effect = OSError("export failed")
        with self.assertLogs(generator.__name__, level="ERROR"):
            self.assertEqual(self.generator.run(), 1)
        self.assert_failed_manifest_only()

    def test_partial_failure_returns_three(self):
        provider = self.mock_conversion_dependencies().return_value
        export = provider.text_to_speech.side_effect

        def synthesize(text, path, tags):
            if tags.idx == 2:
                raise OSError("export failed")
            export(text, path, tags)

        provider.text_to_speech.side_effect = synthesize
        with self.assertLogs(generator.__name__, level="ERROR"):
            self.assertEqual(self.generator.run(), 3)
        output, = Path(self.output_folder).glob("*.mp3")
        self.assertEqual(output.read_bytes(), wav_tone(80, 440).getvalue())

    def test_cancel_event_returns_130(self):
        factory = self.mock_conversion_dependencies()
        provider = factory.return_value

        def configure_provider(config):
            cancel = getattr(config, "_cancel_event", None)
            if cancel is not None:
                def interrupt(*args):
                    cancel.set()
                    raise InterruptedError("cancelled")

                provider.text_to_speech.side_effect = interrupt
            return provider

        factory.side_effect = configure_provider
        self.assertEqual(self.generator.run(), 130)
        self.assertEqual(provider.text_to_speech.call_count, 1)

    def test_keyboard_interrupt_during_confirmation_returns_130(self):
        provider = self.mock_conversion_dependencies(is_free=False).return_value
        with (patch("builtins.input", side_effect=KeyboardInterrupt),
              patch.object(generator, "_log_chapter_event") as events):
            self.assertEqual(self.generator.run(), 130)
        self.assertEqual([call.args[0].event_type for call in events.call_args_list], ["cancelled"])
        provider.text_to_speech.assert_not_called()

    def test_cli_elapsed_excludes_prompt(self):
        self.mock_conversion_dependencies(is_free=False)
        with patch.object(generator, "monotonic", return_value=1) as clock:
            def answer():
                clock.return_value = 101
                return "y"

            with patch("builtins.input", answer), self.assertLogs("audiobook_generator", "INFO") as logs:
                self.assertEqual(self.generator.run(), 0)
            summary = next(r.getMessage() for r in logs.records if "Conversion completed:" in r.getMessage())
            self.assertIn("elapsed=0.000s", summary)

    def test_declining_confirmation_returns_four(self):
        provider = self.mock_conversion_dependencies(is_free=False).return_value
        with (patch("builtins.input", return_value="n"),
              patch.object(generator, "_log_chapter_event") as events):
            self.assertEqual(self.generator.run(), 4)
        self.assertEqual([call.args[0].event_type for call in events.call_args_list], ["cancelled"])
        provider.text_to_speech.assert_not_called()

    def test_json_packaging_failure_keeps_completed_chapters(self):
        self.mock_conversion_dependencies()
        self.config.output_m4b = self.config.json = True
        with (
            patch("audiobook_generator.core.conversion_service.package_m4b", side_effect=OSError("bad container")),
            patch("sys.stdout", new_callable=io.StringIO) as out,
        ):
            self.assertEqual(self.generator.run(), 1)
            data = json.loads(out.getvalue())
            self.assertEqual(data["completed_chapters"], [1, 2])
            self.assertEqual(data["status"], "failed")
            self.assertIsNone(data["m4b"])
            self.assertEqual(data["diagnostics"], [
                dict(code="packaging_failed", stage="packaging", retryable=False, chapter_idx=None),
            ])

    def test_m4b_failure_returns_one(self):
        self.mock_conversion_dependencies()
        self.config.output_m4b = True
        with (
            patch("audiobook_generator.core.conversion_service.package_m4b", side_effect=OSError("bad container")),
            self.assertLogs(generator.__name__, level="ERROR"),
        ):
            self.assertEqual(self.generator.run(), 1)


class TestMergeCleanup(unittest.TestCase):
    def test_removes_all_temp_files_when_decoding_fails(self):
        with TemporaryDirectory() as directory:
            with (
                patch("audiobook_generator.core.audio_io.decode_chapters", side_effect=ValueError("Cannot decode")),
                self.assertRaisesRegex(ValueError, "Cannot decode"),
            ):
                merge_audio_segments([wav_tone(80, 440)] * 2, Path(directory) / "out.wav", "wav",
                                     ["first", "last"], force_decode_merge=True)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_removes_temp_files_after_successful_export(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "out.wav"
            merge_audio_segments([wav_tone(80, 440)] * 2, output, "wav",
                                 ["first", "last"], force_decode_merge=True)
            self.assertEqual(list(Path(directory).iterdir()), [output])
            with wave.open(str(output), "rb") as audio:
                self.assertEqual(audio.getnframes(), 160)
