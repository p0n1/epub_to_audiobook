import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from audiobook_generator.book_parsers.base_book_parser import ParsedChapter
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.job_manifest import JobManifest
from audiobook_generator.tts_providers.azure_tts_provider import AzureTTSProvider
from audiobook_generator.tts_providers.edge_tts_provider import EdgeTTSProvider
from audiobook_generator.utils.filename_sanitizer import ChapterPaths
from tests.test_utils import wav_tone


class MicrosoftConfigTests(unittest.TestCase):
    def test_language_defaults_and_override(self):
        for provider in (AzureTTSProvider, EdgeTTSProvider):
            for language, voice, expected in (
                ("ja-JP", None, "ja-JP-"),
                ("en-US", None, "en-US-GuyNeural"),
                ("zh-CN", None, "zh-CN-YunyeNeural" if provider is AzureTTSProvider else "zh-CN-YunxiNeural"),
                ("ja-JP", "en-US-GuyNeural", "en-US-GuyNeural"),
            ):
                with self.subTest(provider=provider, language=language, voice=voice):
                    config = GeneralConfig(preview=True, language=language, voice_name=voice)
                    self.assertTrue(provider(config).config.voice_name.startswith(expected))
            for language in ("xx-XX", "ja"):
                with self.subTest(provider=provider, language=language):
                    with self.assertRaisesRegex(ValueError, "Unsupported language"):
                        provider(GeneralConfig(preview=True, language=language))

    def test_azure_chinese_default_reuses_legacy_manifest(self):
        with TemporaryDirectory() as folder:
            audio = Path(folder) / "1.mp3"
            audio.write_bytes(wav_tone(800, 440).getvalue())
            args = (("book", None), [ParsedChapter(1, "Title", "Text")],
                    {1: ChapterPaths(str(audio), "1.txt")}, [1])
            options = dict(tts="azure", language="zh-CN", output_folder=folder, break_duration=1250)
            legacy = GeneralConfig(**options, voice_name="zh-CN-YunyeNeural",
                                   output_format="audio-24khz-48kbitrate-mono-mp3")
            JobManifest(legacy, *args).record(1, "chapter_completed")

            current = AzureTTSProvider(GeneralConfig(**options, preview=True, skip_existing=True))
            self.assertTrue(JobManifest(current.config, *args).skips[1]["verified"])

    def test_break_duration_limits(self):
        for provider in (AzureTTSProvider, EdgeTTSProvider):
            for duration, expected in ((None, 1250), ("1250", 1250), (0, 0), (5000, 5000)):
                with self.subTest(provider=provider, duration=duration):
                    config = GeneralConfig(preview=True, language="en-US", break_duration=duration)
                    self.assertEqual(provider(config).config.break_duration, expected)
            for duration in (-1, 5001, -0.5, 5000.9, True):
                with self.subTest(provider=provider, duration=duration):
                    config = GeneralConfig(preview=True, language="en-US", break_duration=duration)
                    with self.assertRaisesRegex(ValueError, "break_duration.*0.*5000"):
                        provider(config)
