import json
import logging
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from audiobook_generator.book_parsers.base_book_parser import (
    BaseBookParser,
    ParsedChapter,
)
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core import synthesis_log
from audiobook_generator.core.audio_io import validate_playable_audio
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.core.conversion_service import (
    ChapterInfo,
    ConversionEvent,
    ConversionService,
)
from audiobook_generator.core.cover_image import CoverImage
from audiobook_generator.tts_providers.base_tts_provider import BaseTTSProvider
from audiobook_generator.utils.filename_sanitizer import make_safe_filename
from audiobook_generator.utils.pauses import MarkedText
from tests.test_utils import wav_tone


class TestConversionService(unittest.TestCase):
    @patch("audiobook_generator.core.conversion_service.monotonic", return_value=0)
    def test_large_chapter_chunk_progress(self, clock):
        self.parser.get_chapters.return_value = [("Long", "a" * 140_000)]

        def synthesize(text, path, tags):
            for _ in range(4):
                clock.return_value += 10
                synthesis_log.report_chapter_progress(35_000)
            Path(path).write_bytes(wav_tone(80, 440).getvalue())

        self.worker_provider.text_to_speech.side_effect = synthesize
        with self.assertLogs("audiobook_generator.synthesis", "INFO") as logs:
            self.service.convert(self.config)
        samples = [r for r in logs.records if hasattr(r, "progress")]
        self.assertEqual([r.progress["percent"] for r in samples], [25, 50, 75, 99.9, 100])
        self.assertEqual([r.progress["eta_seconds"] for r in samples], [30, 20, 10, 0, 0])
        for i, sample in enumerate(samples[:-1], 1):
            self.assertIn(f"completed=0/1 generated_chars={35000 * i}/140000", sample.getMessage())

    def test_legacy_provider_progress_is_weighted_at_chapter_boundaries(self):
        self.parser.get_chapters.return_value = [("Short", "a" * 100), ("Long", "b" * 9900)]
        with self.assertLogs("audiobook_generator.synthesis", "INFO") as logs:
            self.service.convert(self.config)
        self.assertEqual([r.progress["percent"] for r in logs.records if hasattr(r, "progress")], [1, 100])

    def test_parallel_chunk_progress_survives_chapter_completion(self):
        self.config.worker_count = 2
        self.provider_factory.side_effect = lambda _: self.worker_provider
        both_reported = threading.Barrier(2, timeout=5)
        first_published = threading.Event()

        def synthesize(text, path, tags):
            synthesis_log.report_chapter_progress(10)
            both_reported.wait()
            if tags.idx == 2:
                first_published.wait(5)
                synthesis_log.report_chapter_progress(5)
            Path(path).write_bytes(wav_tone(80, 440).getvalue())

        def record(event):
            if event.event_type == "chapter_completed" and event.chapter_idx == 1:
                first_published.set()

        self.worker_provider.text_to_speech.side_effect = synthesize
        with self.assertLogs("audiobook_generator.synthesis", "INFO") as logs:
            self.service.convert(self.config, chapter_indices=[1, 2], on_event=record)
        samples = [r.getMessage() for r in logs.records if hasattr(r, "progress")]
        expected = [10, 20, 220, 225, 225]
        self.assertEqual(len(samples), len(expected))
        for message, count in zip(samples, expected, strict=True):
            self.assertIn(f"generated_chars={count}/225", message)

    def test_chunk_progress_is_capped_per_chapter(self):
        def synthesize(text, path, tags):
            synthesis_log.report_chapter_progress(999)
            Path(path).write_bytes(wav_tone(80, 440).getvalue())

        self.worker_provider.text_to_speech.side_effect = synthesize
        with self.assertLogs("audiobook_generator.synthesis", "INFO") as logs:
            self.service.convert(self.config, chapter_indices=[1, 2])
        samples = [r for r in logs.records if hasattr(r, "progress")]
        self.assertEqual([r.progress["percent"] for r in samples], [93.3, 93.3, 99.9, 100])
        self.assertIn("generated_chars=210/225", samples[0].getMessage())
        self.assertIn("generated_chars=225/225", samples[2].getMessage())
        self.assertEqual(samples[2].progress["eta_seconds"], 0)

    @patch("audiobook_generator.core.conversion_service.monotonic")
    def test_progress_excludes_confirmation_and_reuse(self, clock):
        self.config.skip_existing = True
        self.output.mkdir()
        self.chapter_path(1).write_bytes(wav_tone(80, 220).getvalue())
        self.metadata_provider.is_free.return_value = False
        clock.return_value = 0

        def confirm(_):
            clock.return_value = 100
            return True

        def synthesize(text, path, tags):
            clock.return_value += 5
            Path(path).write_bytes(wav_tone(80, 440).getvalue())

        self.worker_provider.text_to_speech.side_effect = synthesize
        with self.assertLogs("audiobook_generator.synthesis", "INFO") as logs:
            self.service.convert(self.config, chapter_indices=[1, 2, 3], confirm_callback=confirm)
        self.assertEqual([(r.chapter_idx, r.getMessage()) for r in logs.records
                          if r.getMessage().startswith("Progress ")], [
            (1, "Progress percent=87.8% completed=1/3 generated_chars=0/29 elapsed=0.000s "
                "chars_per_second=unknown eta=unknown"),
            (2, "Progress percent=94.1% completed=2/3 generated_chars=15/29 elapsed=5.000s "
                "chars_per_second=3.00 eta=4.667s"),
            (3, "Progress percent=100.0% completed=3/3 generated_chars=29/29 elapsed=10.000s "
                "chars_per_second=2.90 eta=0.000s"),
        ])
        self.assertEqual([r.progress for r in logs.records if hasattr(r, "progress")], [
            {"chars_per_second": None, "eta_seconds": None, "percent": 87.8},
            {"chars_per_second": 3, "eta_seconds": 4.667, "percent": 94.1},
            {"chars_per_second": 2.9, "eta_seconds": 0, "percent": 100.0},
        ])
        self.assertNotIn("Second", str(logs.output))
        self.assertNotIn("Waiting", str(logs.output))

    @patch("audiobook_generator.core.conversion_service.monotonic", return_value=0)
    def test_waiting_is_scoped_to_slow_worker(self, clock):
        self.config.worker_count = 2
        ready = threading.Event()
        waiting = threading.Event()
        self.provider_factory.side_effect = lambda _: self.worker_provider

        def synthesize(text, path, tags):
            if tags.idx == 2:
                ready.wait(2)
                waiting.wait(2)
                clock.return_value = 10
            else:
                clock.return_value = 5
            Path(path).write_bytes(wav_tone(80, 440).getvalue())

        def record(event):
            if event.event_type == "chapter_completed" and event.chapter_idx == 1:
                ready.set()

        def observe(record):
            if "Waiting stage=tts_request elapsed=" in record.getMessage():
                waiting.set()
            return True

        self.worker_provider.text_to_speech.side_effect = synthesize
        with (patch("audiobook_generator.core.synthesis_log.WAIT_SECONDS", 0.02),
              self.assertLogs("audiobook_generator.synthesis", "INFO") as logs):
            logging.getLogger("audiobook_generator.synthesis").handlers[0].addFilter(observe)
            self.service.convert(self.config, chapter_indices=[1, 2], on_event=record)
        waits = [r.chapter_idx for r in logs.records if "Waiting stage=tts_request elapsed=" in r.getMessage()]
        self.assertEqual(set(waits), {2})
        for record in logs.records:
            if "Waiting stage=tts_request" in record.getMessage():
                self.assertEqual(record.waiting["stage"], "tts_request")
                self.assertGreaterEqual(record.waiting["elapsed_seconds"], 0.02)
        summaries = [r.getMessage() for r in logs.records if r.getMessage().startswith("Progress ")]
        self.assertIn("completed=1/2 generated_chars=210/225 elapsed=5.000s chars_per_second=42.00", summaries[0])
        self.assertIn("completed=2/2 generated_chars=225/225 elapsed=10.000s chars_per_second=22.50", summaries[1])
        self.assertFalse(any(t.name == "synthesis-progress" for t in threading.enumerate()))

    def test_failure_does_not_inflate_speed_or_remaining_work(self):
        def synthesize(text, path, tags):
            if tags.idx == 1:
                synthesis_log.report_chapter_progress(100)
                raise TimeoutError("private detail")
            Path(path).write_bytes(wav_tone(80, 440).getvalue())

        self.worker_provider.text_to_speech.side_effect = synthesize
        with self.assertLogs("audiobook_generator.synthesis", "INFO") as logs:
            result = self.service.convert(self.config, chapter_indices=[1, 2])
        self.assertEqual(result.status, "partial")
        summaries = [r.getMessage() for r in logs.records if r.getMessage().startswith("Progress ")]
        self.assertIn("generated_chars=100/225", summaries.pop(0))
        self.assertIn("percent=0.0% completed=0/2", summaries[0])
        self.assertIn("percent=6.6% completed=1/2", summaries[1])
        self.assertIn("generated_chars=0/225", summaries[0])
        self.assertIn("chars_per_second=unknown eta=unknown", summaries[0])
        self.assertIn("generated_chars=15/225", summaries[1])
        self.assertIn("eta=0.000s", summaries[1])
        self.assertNotIn("private detail", str(logs.output))

    def test_safe_diagnostics_are_closed_to_arbitrary_text_and_invalid_values(self):
        from audiobook_generator.core.diagnostics import safe_diagnostic

        expected = dict(code="timeout", stage="synthesis", retryable=True)
        self.assertEqual(safe_diagnostic(expected), expected)
        for value in (None, [], {}, expected | {"detail": "secret"}, expected | {"code": []},
                      expected | {"code": "secret"}, expected | {"stage": "secret"},
                      expected | {"retryable": 1}, expected | {"retryable": False}):
            with self.subTest(value=value):
                self.assertIsNone(safe_diagnostic(value))

    def test_synthesis_diagnostics(self):
        import aiohttp
        import httpx
        import requests
        from edge_tts.exceptions import NoAudioReceived

        response = requests.Response()
        response.status_code = 429
        for exc, code, retryable in [
            (NoAudioReceived("private"), "no_audio", False),
            (aiohttp.ClientConnectionError("private"), "connection_failed", True),
            (aiohttp.ClientResponseError(SimpleNamespace(real_url="private"), (), status=403),
             "authentication_failed", False),
            (requests.HTTPError("private", response=response), "rate_limited", True),
            (httpx.HTTPStatusError("private", request=None, response=httpx.Response(401)), "authentication_failed", False),
            (TimeoutError("private"), "timeout", True),
            (httpx.ConnectError("private"), "connection_failed", True),
            (ValueError("HTTP 429 private"), "synthesis_failed", False),
        ]:
            with self.subTest(code=code):
                self.provider_factory.side_effect = [self.metadata_provider, self.worker_provider]
                self.worker_provider.text_to_speech.side_effect = exc
                events = []
                self.service.convert(self.config, chapter_indices=[1], on_event=events.append)
                self.assertEqual(events[-2].diagnostic, dict(code=code, stage="synthesis", retryable=retryable))
                self.assertIsNone(events[-1].diagnostic)

    def test_http_diagnostics_without_provider_response_body(self):
        from audiobook_generator.core.diagnostics import (
            ProviderHTTPError,
            synthesis_diagnostic,
        )

        for status, code in ((401, "authentication_failed"), (403, "authentication_failed"),
                             (408, "timeout"), (429, "rate_limited"), (500, "synthesis_failed")):
            with self.subTest(status=status):
                error = ProviderHTTPError(status)
                self.assertEqual(str(error), f"TTS failed with HTTP {status}")
                self.assertEqual(synthesis_diagnostic(error)["code"], code)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "audiobook"
        self.config = GeneralConfig(SimpleNamespace(
            output_folder=str(self.output), chapter_start=1, chapter_end=-1, worker_count=1,
        ))
        self.cover = CoverImage(b"test image", "image/png")
        self.chapters = [
            ("First", "A" * 210),
            ("Second", "Second chapter."),
            ("Third", "Third chapter."),
            ("Fourth", "Fourth chapter."),
        ]
        self.parser = Mock(spec=BaseBookParser)
        self.parser.get_book_title.return_value = "The Book"
        self.parser.get_book_author.return_value = "The Author"
        self.parser.get_book_cover.return_value = self.cover
        self.parser.get_chapters.return_value = [self.chapters[0], ("Empty", " \n "), *self.chapters[1:]]
        self.metadata_provider = self.make_provider()
        self.worker_provider = self.make_provider()
        self.parser_factory = Mock(return_value=self.parser)
        self.provider_factory = Mock(side_effect=[self.metadata_provider, self.worker_provider])
        self.service = ConversionService(self.parser_factory, self.provider_factory)

    @staticmethod
    def make_provider():
        provider = Mock(spec=BaseTTSProvider)
        provider.is_free.return_value = True
        provider.estimate_cost.side_effect = lambda chars: chars / 1000
        provider.get_break_string.return_value = "<break>"
        provider.get_output_file_extension.return_value = "mp3"
        provider.text_to_speech.side_effect = lambda text, path, tags: Path(path).write_bytes(
            wav_tone(80, 440 + len(text)).getvalue()
        )
        return provider

    def chapter_path(self, idx, ext=".mp3"):
        return self.output / make_safe_filename(
            self.chapters[idx - 1][0], idx, str(self.output), ext, collision_check=False,
        )

    def test_split_boundary_change_invalidates_retry(self):
        from audiobook_generator.core.job_manifest import fingerprint

        source = self.output.parent / "source.epub"
        source.write_bytes(b"source")
        self.config.input_file = str(source)
        self.provider_factory.side_effect = lambda _: self.make_provider()

        def chapters(mid):
            return [ParsedChapter(i, "Same", "Same", "a", 0, ("a", 0, start, end))
                    for i, (start, end) in enumerate(((0, mid), (mid, 4)), 1)] + [
                        ParsedChapter(3, "Last", "Last", "b", 1)]

        self.parser.get_parsed_chapters.return_value = chapters(2)
        self.service.convert(self.config)
        self.config.skip_existing = True
        job = self.service.plan(self.config)[-2]
        self.assertEqual(set(job.skips), {1, 2, 3})
        self.assertNotEqual(job.expected["1"]["boundary_sha256"], job.expected["2"]["boundary_sha256"])
        self.assertEqual(job.expected["3"]["boundary_sha256"], fingerprint(["b", 1]))
        self.parser.get_parsed_chapters.return_value = chapters(1)
        retry = self.service.plan(self.config)[-2]
        self.assertNotEqual(job.expected, retry.expected)
        self.assertEqual(set(retry.skips), {3})

    def test_moved_boundary_rejects_stale_inspection_and_retry(self):
        from contextlib import nullcontext
        from importlib.util import find_spec

        if not find_spec("fastapi"):
            self.skipTest("Requires UI dependencies")
        from audiobook_generator.server.job_manager import JobManager, Problem
        from audiobook_generator.server.worker import snapshot

        def plan(start):
            chapter = ParsedChapter(1, "Same", "Same", "a", 0, ("a", 0, start, 4))
            self.parser.get_parsed_chapters.return_value = [chapter]
            return snapshot(*self.service.plan(self.config)[-2:])

        old, current = plan(1), plan(2)
        self.assertNotEqual(old["identity"], current["identity"])
        root = self.output.parent
        (root / "staging").mkdir()
        manager = JobManager(SimpleNamespace(data_dir=root, output_root=root))
        manager.inspect = Mock(return_value={"plan": current})
        connection = Mock()
        book = {"sha256": old["source"]}
        connection.execute.return_value.fetchone.side_effect = [book, (old["identity"],), book]
        manager.db = Mock()
        manager.db.read.side_effect = lambda: nullcontext(connection)
        request = Mock(book_id="book", inspection_id="old")
        request.parse.search_and_replace_text = None
        with self.assertRaisesRegex(Problem, "stale_inspection"):
            manager.plan(request)
        parent = dict(folder="previous", nonce="nonce", manifest=None, plan=json.dumps(old))
        with self.assertRaisesRegex(Problem, "config_changed"):
            manager.plan(request, parent)

    def test_preview_preserves_only_literal_break_markers(self):
        paragraphs = ("CHAPTER I.", "START IN LIFE", "Literal @BRK# here.", "x" * 300)
        plain = "\n\n".join(paragraphs)
        self.provider_factory.side_effect = lambda _: self.metadata_provider
        for text in (MarkedText(paragraphs), plain):
            with self.subTest(kind=type(text).__name__):
                self.parser.get_chapters.return_value = [("Second", text)]
                result = self.service.inspect_book(self.config)
                self.assertEqual(result.chapters, [ChapterInfo(1, "Second", len(plain), plain[:200])])
                self.assertEqual(result.total_chars, len(plain))
                self.metadata_provider.estimate_cost.assert_called_with(len(plain))

    def test_export_and_progress_use_plain_text_but_synthesis_keeps_pauses(self):
        self.config.output_text = True
        paragraphs = ("Literal @BRK# here.", *(f"Paragraph {i}" for i in range(30)))
        marked = MarkedText(paragraphs)
        plain = "\n\n".join(paragraphs)
        self.parser.get_chapters.return_value = [("First", plain), self.chapters[1], ("Third", marked)]

        with self.assertLogs("audiobook_generator.synthesis", "INFO") as logs:
            result = self.service.convert(self.config, chapter_indices=[1, 3])

        self.assertEqual(result.completed_chapters, [1, 3])
        self.assertIs(self.worker_provider.text_to_speech.call_args.args[0], marked)
        for idx in (1, 3):
            self.assertEqual(self.chapter_path(idx, ".txt").read_text(encoding="utf-8"), plain)
        total = 2 * len(plain)
        self.assertIn(f"generated_chars={total}/{total}", str(logs.output))

    def test_language_hints_never_override_voice_or_pricing(self):
        self.provider_factory.side_effect = lambda _: self.metadata_provider
        for provider, language, voice, reported, expected, suggestion in (
            ("azure", "en-US", None, " ZH_hant_tw ", "zh-Hant-TW", "zh-TW"),
            ("azure", "en-US", None, "sr-Latn-RS", "sr-Latn-RS", "sr-LATN-RS"),
            ("azure", "en-US", None, "iu_LATN_ca", "iu-Latn-CA", "iu-LATN-CA"),
            ("edge", "en-US", None, "iu-Cans-CA", "iu-Cans-CA", "iu-Cans-CA"),
            ("azure", "sr-RS", None, "sr-Latn-RS", "sr-Latn-RS", None),
            ("edge", "en-US", None, "zh-Hant", "zh-Hant", "zh-TW"),
            ("edge", "zh-TW", None, "zh-CN", "zh-CN", None),
            ("edge", "zh-TW", "en-US-GuyNeural", "zh", "zh", "zh-CN"),
            ("edge", "en-US", "zh-CN-YunxiNeural", "zh", "zh", "zh-CN"),
            ("edge", "en-US", None, "fr_CA", "fr-CA", "fr-CA"),
            ("openai", "en-US", None, "zh", "zh", None),
            ("edge", "en-US", None, "invalid\nprivate", None, None),
            ("edge", "en-US", None, "xx-ZZ", None, None),
        ):
            with self.subTest(provider=provider, language=language, voice=voice, reported=reported):
                self.config.tts, self.config.language, self.config.voice_name = provider, language, voice
                self.parser.get_book_language.return_value = reported
                info = self.service.inspect_book(self.config)
                self.assertEqual((info.book_language, info.suggested_language), (expected, suggestion))
                self.assertEqual(info.language_source, "metadata" if expected else None)
                self.assertEqual((self.config.language, self.config.voice_name), (language, voice))
                self.metadata_provider.estimate_cost.assert_called_with(info.total_chars)

    def test_script_hints_are_conservative(self):
        self.config.tts, self.config.language = "edge", "en-US"
        self.provider_factory.side_effect = lambda _: self.metadata_provider
        ja = "あの店では、何を買いますか。" * 30
        ko = "오늘은 정말 좋은 날이에요." * 30
        zh = "这是一个安静的小村庄，大家都在这里生活了很多年。" * 12
        for metadata, texts, language, suggestion in (
            (None, ["Credits", zh], "zh", "zh-CN"),
            ("und", ["這是一個安靜的小村莊，我們在這裡生活了很多年。" * 12], "zh-Hant", "zh-TW"),
            (None, ["这是一个测试。"], None, None),
            (None, [zh, "これは日本語です。"], None, None),
            (None, ["Credits", ja, ja], "ja", "ja-JP"),
            ("und", [ko, ko], "ko", "ko-KR"),
            ("xx", [ja], "ja", "ja-JP"),
            (None, [ja, ko], None, None),
            (None, ["漢字文章" * 100], None, None),
            (None, ["かな"], None, None),
            (None, ["Hello world. " * 200, ja], None, None),
        ):
            with self.subTest(language=language):
                self.parser.get_book_language.return_value = metadata
                self.parser.get_chapters.return_value = [("Title", text) for text in texts]
                info = self.service.inspect_book(self.config)
                self.assertEqual((info.book_language, info.language_source, info.suggested_language),
                                 (language, "text" if language else None, suggestion))

    def test_chinese_defaults_resolve_before_provider_and_manifest(self):
        from audiobook_generator.tts_providers.base_tts_provider import get_tts_provider

        self.config.preview = self.config.auto_language = True
        self.config.language = "en-US"
        self.provider_factory.side_effect = get_tts_provider
        for name, tag, locale, voice in (
            ("edge", "zh", "zh-CN", "zh-CN-YunxiNeural"),
            ("azure", "zh-Hans", "zh-CN", "zh-CN-YunyeNeural"),
            ("edge", "zh_Hant", "zh-TW", "zh-TW-HsiaoChenNeural"),
            ("azure", "zh-Hant-HK", "zh-HK", "zh-HK-HiuGaaiNeural"),
            ("edge", "ja", "en-US", "en-US-GuyNeural"),
        ):
            with self.subTest(provider=name, tag=tag):
                self.config.tts = name
                self.parser.get_book_language.return_value = tag
                *_, job, info = self.service.plan(self.config)
                self.assertEqual((job.config.language, job.config.voice_name), (locale, voice))
                self.assertEqual(job.data["synthesis"]["language"], locale)
                self.assertEqual(info.suggested_language, "ja-JP" if tag == "ja" else None)
                self.assertEqual((self.config.language, self.config.voice_name), ("en-US", None))

    def test_text_inference_converts_once_without_overwriting_language_metadata(self):
        self.config.tts, self.config.language, self.config.auto_language = "edge", "en-US", True
        self.parser.get_chapters.return_value = [("Title", "我们在这里读书，这是一个很美的故事。" * 30)]
        self.parser.get_book_language.return_value = None
        self.metadata_provider.get_break_string.return_value = " @BRK#"
        self.provider_factory.side_effect = lambda _: self.metadata_provider
        *_, job, info = self.service.plan(self.config)
        self.assertEqual((job.config.language, info.book_language, info.language_source), ("zh-CN", "zh", "text"))
        self.parser.get_chapters.assert_called_once()
        self.parser.get_book_language.return_value = "ja"
        *_, job, info = self.service.plan(self.config)
        self.assertEqual((job.config.language, info.language_source), ("en-US", "metadata"))

    def test_explicit_voice_and_non_microsoft_provider_keep_language(self):
        self.config.auto_language = True
        self.parser.get_book_language.return_value = "zh"
        self.provider_factory.side_effect = lambda _: self.metadata_provider
        for provider, voice in (("edge", "en-US-GuyNeural"), ("openai", None), ("gemini", None), ("piper", None)):
            with self.subTest(provider=provider):
                self.config.tts, self.config.voice_name, self.config.language = provider, voice, "en-US"
                *_, job, _ = self.service.plan(self.config)
                self.assertEqual((job.config.language, job.config.voice_name), ("en-US", voice))

    def test_metadata_conflict_and_mixed_narration_plans(self):
        from audiobook_generator.tts_providers.base_tts_provider import get_tts_provider

        self.config.preview = True
        self.config.tts = "edge"
        self.provider_factory.side_effect = get_tts_provider
        zh = "这是一个安静的小村庄，我们一直住在这里，他们已经回来了。" * 40
        hant = "這是一個安靜的小村莊，我們一直住在這裡，他們已經從學校帶書回來了。" * 40
        mixed = "这是一个安静的小村庄，我们一直住在这里。 We have always lived in this quiet village. " * 40
        for tag, body, language, voice, auto, locale, detected, warning, suggestion in (
            ("en", zh, "en-US", None, True, "zh-CN", "zh", "metadata_conflict", None),
            ("en", zh, "en-US", None, False, "en-US", "zh", "metadata_conflict", "zh-CN"),
            ("en", zh, "en-US", "en-US-GuyNeural", True, "en-US", "zh", "metadata_conflict", "zh-CN"),
            ("en", zh, "zh-CN", None, False, "zh-CN", "zh", "metadata_conflict", None),
            ("zh", hant, "en-US", None, True, "zh-TW", "zh-Hant", None, None),
            ("zh", mixed, "en-US", None, True, "en-US", "zh", "mixed", None),
            ("en", mixed, "zh-CN", None, False, "zh-CN", "en", "mixed", None),
        ):
            with self.subTest(tag=tag, locale=locale, warning=warning, voice=voice):
                self.config.language, self.config.voice_name, self.config.auto_language = language, voice, auto
                self.parser.get_book_language.return_value = tag
                self.parser.get_chapters.reset_mock()
                self.parser.get_chapters.return_value = [("First", body)]
                *_, job, info = self.service.plan(self.config)
                self.parser.get_chapters.assert_called_once()
                self.assertEqual((job.config.language, job.data["synthesis"]["language"]), (locale, locale))
                self.assertEqual((info.book_language, info.declared_language, info.book_language_warning,
                                  info.suggested_language), (detected, tag, warning, suggestion))
                self.assertEqual(info.language_source, "metadata" if warning == "mixed" else "text")
                self.assertEqual((self.config.language, self.config.voice_name), (language, voice))

    def test_inspection_metadata_and_previews_are_read_only(self):
        self.config.output_text = True
        self.config.chapter_start = 3

        def provider_factory(config):
            config.output_format = "mp3"
            return self.metadata_provider

        self.provider_factory.side_effect = provider_factory
        result = self.service.inspect_book(self.config)

        self.assertEqual((result.book_title, result.book_author, result.cover),
                         ("The Book", "The Author", self.cover))
        self.assertEqual(result.chapters, [
            ChapterInfo(idx, title, len(text), text[:200])
            for idx, (title, text) in enumerate(self.chapters, 1)
        ])
        self.assertEqual(result.chapters[0].text_preview, "A" * 200)
        self.assertEqual(result.total_chars, sum(len(text) for _, text in self.chapters))
        self.metadata_provider.estimate_cost.assert_called_once_with(result.total_chars)
        self.assertEqual(result.estimated_cost, result.total_chars / 1000)
        self.assertTrue(result.is_free)
        self.parser.get_chapters.assert_called_once_with("<break>")
        self.assertEqual(self.provider_factory.call_count, 1)
        self.metadata_provider.text_to_speech.assert_not_called()
        self.assertIsNone(self.config.output_format)
        self.assertFalse(self.output.exists())

    @patch("audiobook_generator.core.conversion_service.package_m4b")
    def test_explicit_selection_deduplicates_and_keeps_original_indices(self, package):
        self.config.chapter_start = 99
        events = []
        result = self.service.convert(self.config, chapter_indices=[4, 2, 4], on_event=events.append)

        package.assert_not_called()
        self.assertIsNone(result.m4b_path)
        self.assertEqual(result.status, "succeeded")
        self.assertIsNone(result.error)
        self.assertEqual(events[-1], ConversionEvent("completed", completed_chapters=2, total_chapters=2))
        self.assertEqual(result.total_chapters, 2)
        self.assertEqual(result.completed_chapters, [2, 4])
        self.assertEqual(result.output_files, [
            (idx, self.chapters[idx - 1][0], str(self.chapter_path(idx))) for idx in (2, 4)
        ])
        self.assertEqual(result.cover_path, str(self.output / "cover.png"))
        self.assertEqual(Path(result.cover_path).read_bytes(), self.cover.data)
        for idx in (2, 4):
            self.assertEqual(self.chapter_path(idx).read_bytes(),
                             wav_tone(80, 440 + len(self.chapters[idx - 1][1])).getvalue())
        self.assertFalse(self.chapter_path(1).exists())
        self.assertFalse(self.chapter_path(3).exists())
        self.assertEqual(self.worker_provider.text_to_speech.call_args.args[2],
                         AudioTags("Fourth", "The Author", "The Book", 4, self.cover))

    def test_invalid_explicit_indices_do_not_create_output(self):
        self.provider_factory.side_effect = None
        self.provider_factory.return_value = self.metadata_provider
        for selection in ([], [0], [1, 5], [1.5], [True]):
            with self.subTest(selection=selection), self.assertRaises(ValueError):
                self.service.convert(self.config, chapter_indices=selection)
            self.assertFalse(self.output.exists())

    def test_chapter_range_keeps_legacy_validation_messages(self):
        self.provider_factory.side_effect = None
        self.provider_factory.return_value = self.metadata_provider
        for start, end, message in (
            (0, 5, "Chapter start index 0 is out of range."),
            (5, -1, "Chapter start index 5 is out of range."),
            (1, -2, "Chapter end index -2 is out of range."),
            (1, 5, "Chapter end index 5 is out of range."),
            (1, 0, "Chapter start index 1 is larger than chapter end index 0."),
            (3, 2, "Chapter start index 3 is larger than chapter end index 2."),
        ):
            with self.subTest(start=start, end=end):
                self.config.chapter_start = start
                self.config.chapter_end = end
                with self.assertRaises(ValueError) as raised:
                    self.service.convert(self.config)
                self.assertEqual(str(raised.exception), f"{message} Check your input.")
                self.assertFalse(self.output.exists())

    def test_events_and_outputs_for_success_skip_and_atomic_failure(self):
        self.config.skip_existing = True
        self.config.output_text = True
        self.output.mkdir()
        self.chapter_path(1).touch()
        self.chapter_path(2).write_bytes(wav_tone(80, 220).getvalue())

        def synthesize(text, path, tags):
            self.assertEqual(Path(path).parent.parent, self.output)
            Path(path).write_bytes(wav_tone(80, 440).getvalue())
            if tags.idx == 3:
                raise OSError("export failed")

        self.worker_provider.text_to_speech.side_effect = synthesize
        events = []
        result = self.service.convert(self.config, chapter_indices=[1, 2, 3], on_event=events.append)

        self.assertEqual(events, [
            ConversionEvent("started", total_chapters=3),
            ConversionEvent("chapter_started", 1, "First", 0, 3),
            ConversionEvent("chapter_completed", 1, "First", 1, 3, str(self.chapter_path(1))),
            ConversionEvent("chapter_started", 2, "Second", 1, 3),
            ConversionEvent("chapter_skipped", 2, "Second", 2, 3, str(self.chapter_path(2))),
            ConversionEvent("chapter_started", 3, "Third", 2, 3),
            ConversionEvent("chapter_failed", 3, "Third", 3, 3, error="export failed",
                            diagnostic=dict(code="synthesis_failed", stage="synthesis", retryable=False)),
            ConversionEvent("partial", completed_chapters=3, total_chapters=3),
        ])
        self.assertEqual(result.status, "partial")
        self.assertIsNone(result.error)
        self.assertEqual(result.completed_chapters, [1])
        self.assertEqual(result.skipped_chapters, [2])
        self.assertEqual(result.failed_chapters, [(3, "export failed")])
        self.assertEqual(result.output_files, [
            (1, "First", str(self.chapter_path(1))), (2, "Second", str(self.chapter_path(2))),
        ])
        self.assertEqual(self.chapter_path(1).read_bytes(), wav_tone(80, 440).getvalue())
        self.assertEqual(self.chapter_path(2).read_bytes(), wav_tone(80, 220).getvalue())
        self.assertFalse(self.chapter_path(3).exists())
        self.assertFalse(any(path.is_dir() for path in self.output.iterdir()))
        for idx in (1, 2, 3):
            self.assertEqual(self.chapter_path(idx, ".txt").read_text(), self.chapters[idx - 1][1])
        self.assertEqual(self.worker_provider.text_to_speech.call_count, 2)

    def test_all_chapters_failed_emits_failed(self):
        self.worker_provider.text_to_speech.side_effect = OSError("export failed")
        events = []
        result = self.service.convert(self.config, chapter_indices=[1, 2], on_event=events.append)

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.failed_chapters, [(1, "export failed"), (2, "export failed")])
        self.assertEqual(events[-1], ConversionEvent("failed", completed_chapters=2, total_chapters=2))

    def test_skipped_chapter_and_failure_emits_partial(self):
        self.config.skip_existing = True
        self.output.mkdir()
        self.chapter_path(1).write_bytes(wav_tone(80, 220).getvalue())
        self.worker_provider.text_to_speech.side_effect = OSError("export failed")
        events = []
        result = self.service.convert(self.config, chapter_indices=[1, 2], on_event=events.append)

        self.assertEqual(result.status, "partial")
        self.assertEqual(result.completed_chapters, [])
        self.assertEqual(result.skipped_chapters, [1])
        self.assertEqual(events[-1], ConversionEvent("partial", completed_chapters=2, total_chapters=2))

    def test_cover_and_text_symlinks_are_replaced_without_writing_through_them(self):
        self.config.output_text = True
        self.output.mkdir()
        outside = self.output.parent / "existing"
        outside.write_bytes(b"original")
        cover_path = self.output / "cover.png"
        text_path = self.chapter_path(1, ".txt")
        try:
            for path in (cover_path, text_path):
                path.symlink_to(outside)
        except OSError as exc:
            self.skipTest(f"Cannot create a file symlink: {exc}")

        result = self.service.convert(self.config, chapter_indices=[1])

        self.assertEqual(result.completed_chapters, [1])
        self.assertEqual(outside.read_bytes(), b"original")
        self.assertEqual(cover_path.read_bytes(), self.cover.data)
        self.assertEqual(text_path.read_text(), self.chapters[0][1])

    def test_preview_without_text_leaves_no_output_directory(self):
        self.config.preview = True
        self.config.output_text = False
        result = self.service.convert(self.config, chapter_indices=[1])

        self.assertEqual(result.status, "succeeded")
        self.assertFalse(self.output.exists())
        self.assertIsNone(result.cover_path)
        self.metadata_provider.text_to_speech.assert_not_called()
        self.worker_provider.text_to_speech.assert_not_called()

    def test_preview_with_text_preserves_existing_cover(self):
        self.config.preview = self.config.output_text = True
        self.output.mkdir()
        cover = self.output / "cover.png"
        cover.write_bytes(b"existing cover")

        result = self.service.convert(self.config, chapter_indices=[1])

        self.assertIsNone(result.cover_path)
        self.assertEqual(cover.read_bytes(), b"existing cover")
        self.assertEqual(self.chapter_path(1, ".txt").read_text(), self.chapters[0][1])

    def test_preview_exports_text_without_synthesizing_audio(self):
        self.metadata_provider.is_free.return_value = False
        self.config.preview = self.config.output_text = True
        self.config.chapter_start = self.config.chapter_end = 2
        confirm = Mock(return_value=False)

        result = self.service.convert(self.config, confirm_callback=confirm)

        confirm.assert_not_called()
        self.metadata_provider.text_to_speech.assert_not_called()
        self.worker_provider.text_to_speech.assert_not_called()
        self.provider_factory.assert_called_once_with(self.config)
        self.assertEqual(result.completed_chapters, [2])
        self.assertEqual(result.output_files, [])
        self.assertIsNone(result.cover_path)
        self.assertFalse((self.output / "cover.png").exists())
        self.assertEqual(self.chapter_path(2, ".txt").read_text(), self.chapters[1][1])
        self.assertFalse(self.chapter_path(2).exists())

    @patch("audiobook_generator.core.conversion_service.package_m4b")
    def test_packages_m4b_after_successful_conversion(self, package):
        self.config.output_m4b = True
        self.config.skip_existing = True
        cancel = threading.Event()
        self.output.mkdir()
        self.chapter_path(2).write_bytes(wav_tone(80, 220).getvalue())
        expected_path = str(self.output / "The_Book_chapters_1-2_49a64717.m4b")
        self.config.m4b_bitrate = "96k"
        package.return_value = expected_path

        result = self.service.convert(self.config, chapter_indices=[2, 1], cancel_event=cancel)

        self.assertEqual(result.completed_chapters, [1])
        self.assertEqual(result.skipped_chapters, [2])
        package.assert_called_once_with(
            [(1, "First", str(self.chapter_path(1))), (2, "Second", str(self.chapter_path(2)))],
            expected_path,
            book_title="The Book",
            book_author="The Author",
            cover_path=str(self.output / "cover.png"),
            cancel_event=cancel,
            bitrate="96k",
        )
        self.assertEqual(result.m4b_path, expected_path)

    @patch("audiobook_generator.core.conversion_service.package_m4b")
    def test_m4b_failure_emits_terminal_event_and_propagates_the_error(self, package):
        self.config.output_m4b = True
        failure = RuntimeError("could not package book")
        package.side_effect = failure
        events = []

        with self.assertRaises(RuntimeError) as raised:
            self.service.convert(self.config, chapter_indices=[1], on_event=events.append)

        self.assertIs(raised.exception, failure)
        self.assertEqual([event.event_type for event in events],
                         ["started", "chapter_started", "chapter_completed", "failed"])
        self.assertEqual(events[-1], ConversionEvent(
            "failed", completed_chapters=1, total_chapters=1, error="could not package book",
            diagnostic=dict(code="packaging_failed", stage="packaging", retryable=False),
        ))

    @patch("audiobook_generator.core.conversion_service.package_m4b")
    def test_cancellation_during_m4b_packaging_sets_final_status(self, package):
        self.config.output_m4b = True
        cancel = threading.Event()
        events = []

        def cancel_packaging(chapters, path, *, cancel_event, **metadata):
            self.assertIs(cancel_event, cancel)
            cancel_event.set()
            return path

        package.side_effect = cancel_packaging
        result = self.service.convert(self.config, chapter_indices=[1], cancel_event=cancel, on_event=events.append)

        package.assert_called_once()
        self.assertTrue(result.cancelled)
        self.assertEqual(result.status, "cancelled")
        self.assertIsNone(result.m4b_path)
        self.assertEqual(events[-1], ConversionEvent("cancelled", completed_chapters=1, total_chapters=1))

    def test_cancellation_after_validation_preserves_previous_audio(self):
        self.output.mkdir()
        original = wav_tone(80, 220).getvalue()
        self.chapter_path(1).write_bytes(original)
        cancel = threading.Event()

        def validate_then_cancel(path, cancel_event):
            validate_playable_audio(path, cancel_event)
            cancel.set()

        with patch("audiobook_generator.core.conversion_service.validate_playable_audio", validate_then_cancel):
            result = self.service.convert(self.config, chapter_indices=[1], cancel_event=cancel)

        self.assertEqual(self.chapter_path(1).read_bytes(), original)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.completed_chapters, [])
        self.assertEqual(result.failed_chapters, [])
        self.assertEqual(json.loads(Path(result.manifest_path).read_bytes())["status"], "cancelled")

    def test_worker_cancellation_is_not_a_chapter_failure(self):
        cancel = threading.Event()
        events = []

        def create_worker_provider(worker_config):
            self.assertIsNot(worker_config, self.config)
            if not hasattr(worker_config, "_cancel_event"):
                return self.metadata_provider
            self.assertIs(worker_config._cancel_event, cancel)
            return self.worker_provider

        def synthesize(text, path, tags):
            cancel.set()
            raise InterruptedError("Conversion cancelled")

        self.provider_factory.side_effect = create_worker_provider
        self.worker_provider.text_to_speech.side_effect = synthesize
        result = self.service.convert(self.config, cancel_event=cancel, on_event=events.append)

        self.assertTrue(result.cancelled)
        self.assertEqual(result.failed_chapters, [])
        self.assertEqual(result.output_files, [])
        self.assertEqual([event.event_type for event in events], ["started", "chapter_started", "cancelled"])

    @patch("audiobook_generator.core.conversion_service.package_m4b")
    def test_skips_m4b_when_a_chapter_fails(self, package):
        self.config.output_m4b = True
        synthesize = self.worker_provider.text_to_speech.side_effect

        def fail_second(text, path, tags):
            if tags.idx == 2:
                raise OSError("synthesis failed")
            synthesize(text, path, tags)

        self.worker_provider.text_to_speech.side_effect = fail_second
        with self.assertLogs("audiobook_generator.core.conversion_service", level="WARNING") as logs:
            result = self.service.convert(self.config, chapter_indices=[1, 2])

        self.assertEqual(result.completed_chapters, [1])
        self.assertEqual(result.failed_chapters, [(2, "synthesis failed")])
        self.assertIn("M4B packaging skipped because one or more chapters failed.", logs.records[0].message)
        package.assert_not_called()
        self.assertIsNone(result.m4b_path)

    @patch("audiobook_generator.core.conversion_service.package_m4b")
    def test_skips_m4b_in_preview(self, package):
        self.config.output_m4b = self.config.preview = True

        result = self.service.convert(self.config, chapter_indices=[1])

        self.assertEqual(result.completed_chapters, [1])
        package.assert_not_called()
        self.assertIsNone(result.m4b_path)

    def test_paid_confirmation_receives_selected_inspection_and_can_decline(self):
        self.metadata_provider.is_free.return_value = False
        self.config.output_text = True
        confirm = Mock(return_value=False)
        events = []

        result = self.service.convert(
            self.config, chapter_indices=[2, 4], on_event=events.append, confirm_callback=confirm,
        )

        confirm.assert_called_once()
        inspection = confirm.call_args.args[0]
        self.assertEqual([chapter.idx for chapter in inspection.chapters], [2, 4])
        self.assertFalse(inspection.is_free)
        self.assertEqual(inspection.total_chars, len(self.chapters[1][1]) + len(self.chapters[3][1]))
        self.metadata_provider.estimate_cost.assert_called_once_with(inspection.total_chars)
        self.assertEqual(inspection.estimated_cost, inspection.total_chars / 1000)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.output_files, [])
        self.assertIsNone(result.cover_path)
        self.assertEqual(events, [ConversionEvent("cancelled", total_chapters=2)])
        self.assertFalse(self.output.exists())
        self.assertEqual(self.provider_factory.call_count, 1)

    def test_single_worker_reuses_one_provider_across_three_chapters(self):
        threads = []

        def create_provider(config):
            threads.append(threading.get_ident())
            return self.metadata_provider if len(threads) == 1 else self.worker_provider

        self.provider_factory.side_effect = create_provider
        self.config.chapter_start = 2
        self.config.worker_count = 1
        result = self.service.convert(self.config)

        self.assertEqual(result.completed_chapters, [2, 3, 4])
        self.assertEqual(self.config.chapter_end, -1)
        self.assertEqual(self.provider_factory.call_count, 2)
        self.assertEqual(threads[0], threading.get_ident())
        self.assertNotEqual(threads[0], threads[1])
        self.metadata_provider.text_to_speech.assert_not_called()
        self.assertEqual(self.worker_provider.text_to_speech.call_count, 3)

    @patch("audiobook_generator.core.conversion_service.package_m4b")
    def test_cancel_waits_for_running_chapters_and_stops_the_rest(self, package):
        self.config.worker_count = 2
        self.config.output_m4b = True
        cancel = threading.Event()
        both_running = threading.Barrier(2, timeout=5)
        release_first = threading.Event()
        events = []
        provider_threads = []

        def create_worker_provider(config):
            if threading.current_thread() is threading.main_thread():
                return self.metadata_provider
            provider = self.make_provider()
            owner = threading.get_ident()
            provider_threads.append(owner)

            def synthesize(text, path, tags):
                self.assertEqual(threading.get_ident(), owner)
                both_running.wait()
                if tags.idx == 1:
                    self.assertTrue(release_first.wait(timeout=5))
                Path(path).write_bytes(wav_tone(80, 440).getvalue())

            provider.text_to_speech.side_effect = synthesize
            return provider

        def record(event):
            events.append(event)
            if event.event_type == "chapter_completed" and event.chapter_idx == 2:
                cancel.set()
                release_first.set()

        self.provider_factory.side_effect = create_worker_provider
        result = self.service.convert(self.config, cancel_event=cancel, on_event=record)

        self.assertTrue(result.cancelled)
        self.assertEqual(len(set(provider_threads)), 2)
        self.assertEqual(self.provider_factory.call_count, 3)
        self.assertEqual(result.completed_chapters, [2])
        self.assertEqual([idx for idx, _, _ in result.output_files], [2])
        self.assertEqual([event.chapter_idx for event in events if event.event_type == "chapter_completed"], [2])
        self.assertFalse(self.chapter_path(1).exists())
        self.assertTrue(self.chapter_path(2).exists())
        self.assertCountEqual(
            [event.chapter_idx for event in events if event.event_type == "chapter_started"], [1, 2],
        )
        self.assertEqual(events[-1], ConversionEvent("cancelled", completed_chapters=1, total_chapters=4))
        package.assert_not_called()
        self.assertIsNone(result.m4b_path)

    def test_keyboard_interrupt_signals_running_worker_before_waiting_for_it(self):
        cancel = threading.Event()
        running = threading.Event()
        events = []

        def synthesize(text, path, tags):
            running.set()
            self.assertTrue(cancel.wait(timeout=5))
            Path(path).write_bytes(wav_tone(80, 440).getvalue())

        def interrupt(*args, **kwargs):
            self.assertTrue(running.wait(timeout=5))
            raise KeyboardInterrupt

        self.worker_provider.text_to_speech.side_effect = synthesize
        with patch("audiobook_generator.core.conversion_service.wait", side_effect=interrupt):
            result = self.service.convert(self.config, cancel_event=cancel, on_event=events.append)

        self.assertTrue(cancel.is_set())
        self.assertTrue(result.cancelled)
        self.assertEqual(result.completed_chapters, [])
        self.assertFalse(self.chapter_path(1).exists())
        self.assertEqual(events[-1], ConversionEvent("cancelled", completed_chapters=0, total_chapters=4))

    def test_pre_cancelled_conversion_creates_no_outputs(self):
        cancel = threading.Event()
        cancel.set()
        events = []

        result = self.service.convert(self.config, cancel_event=cancel, on_event=events.append)

        self.assertTrue(result.cancelled)
        self.assertFalse(self.output.exists())
        self.assertEqual(events, [ConversionEvent("cancelled", total_chapters=4)])
        self.assertEqual(self.provider_factory.call_count, 1)

    @patch("audiobook_generator.core.conversion_service.package_m4b")
    def test_toc_title_flows_to_metadata_and_both_default_outputs(self, package):
        from ebooklib import epub

        from audiobook_generator.book_parsers.epub_book_parser import EpubBookParser

        title = "Chapter 1: Adventurers"
        book = epub.EpubBook()
        book.set_title("The Book")
        book.add_author("The Author")
        book.add_item(epub.EpubHtml(uid="one", file_name="one.xhtml",
                                    content="<h1>1</h1><p>Text</p>"))
        book.toc = [epub.Link("one.xhtml", title)]
        book.spine = [("one", "yes")]
        self.config.input_file = "book.epub"
        self.config.newline_mode = "double"
        self.config.title_mode = "auto"
        self.config.output_text = self.config.output_m4b = True
        self.metadata_provider.get_break_string.return_value = "   "
        inspected, events = [], []
        service = ConversionService(EpubBookParser, self.provider_factory,
                                    on_inspection=lambda inspection, count: inspected.append(inspection))
        with patch.object(epub, "read_epub", return_value=book):
            result = service.convert(self.config, on_event=events.append)
        self.assertEqual(inspected[0].chapters[0].title, title)
        self.assertEqual([e.chapter_title for e in events if e.chapter_idx], [title, title])
        self.assertEqual(self.worker_provider.text_to_speech.call_args.args[2].title, title)
        audio = self.output / "0001_Chapter_1_Adventurers.mp3"
        self.assertEqual(result.output_files, [(1, title, str(audio))])
        self.assertEqual(package.call_args.args[0], result.output_files)
        self.assertEqual(self.worker_provider.text_to_speech.call_args.args[0], "1\n\nText")
        self.assertEqual(audio.with_suffix(".txt").read_text(), self.worker_provider.text_to_speech.call_args.args[0])

    def test_custom_template_uses_display_title_and_original_index(self):
        self.config.filename_template = "{idx:03d} - {title}"
        self.config.output_text = True
        result = self.service.convert(self.config, chapter_indices=[3])
        audio = self.output / "003 - Third.mp3"
        self.assertEqual(result.output_files, [(3, "Third", str(audio))])
        self.assertEqual(audio.with_suffix(".txt").read_text(), self.worker_provider.text_to_speech.call_args.args[0])

    def test_full_book_preflight_precedes_selection_side_effects(self):
        self.provider_factory.side_effect = None
        self.provider_factory.return_value = self.metadata_provider
        self.config.filename_template = "{title}"
        self.config.output_m4b = True
        for second, third in (("Straße", "STRASSE"), ("a" * 300 + "x", "a" * 300 + "y"),
                              ("cover", "other"), ("COVER.jpg", "other"), ("The_Book.m4b", "other"),
                              ("A:B", "A?B")):
            self.parser.get_chapters.return_value = [("First", "one"), (second, "two"), (third, "three")]
            with self.subTest(second=second), self.assertRaisesRegex(ValueError, "collision"):
                self.service.convert(self.config, chapter_indices=[1])
            self.assertFalse(self.output.exists())
        self.metadata_provider.text_to_speech.assert_not_called()
        self.assertEqual(self.provider_factory.call_count, 6)

    def test_resume_does_not_guess_by_number(self):
        self.config.skip_existing = True
        self.output.mkdir()
        old = self.output / "0001_Previous.mp3"
        old.write_bytes(b"unrelated")
        result = self.service.convert(self.config, chapter_indices=[1])
        self.assertEqual(result.completed_chapters, [1])
        self.assertEqual(old.read_bytes(), b"unrelated")
        self.assertEqual(self.chapter_path(1).read_bytes(), wav_tone(80, 440 + len(self.chapters[0][1])).getvalue())

    def test_provider_defaults_and_runtime_state_are_private(self):
        def factory(config):
            self.assertIsNot(config, self.config)
            if hasattr(config, "_cancel_event"):
                self.assertEqual(config.voice_name, "resolved")
                return self.worker_provider
            config.voice_name = "resolved"
            config.client = object()
            return self.metadata_provider

        before = vars(self.config).copy()
        self.provider_factory.side_effect = factory
        result = self.service.convert(self.config)
        self.assertEqual(vars(self.config), before)
        self.assertFalse(result.book_ready)
        self.assertTrue(Path(result.manifest_path).is_file())
