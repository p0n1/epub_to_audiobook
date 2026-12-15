import os
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from audiobook_generator.book_parsers.base_book_parser import ParsedChapter
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.audiobook_generator import AudiobookGenerator
from audiobook_generator.core.conversion_service import ConversionService
from audiobook_generator.tts_providers import registry
from audiobook_generator.tts_providers.base_tts_provider import (
    BaseTTSProvider,
    CostEstimate,
    get_supported_tts_providers,
    get_tts_provider,
)
from tests.test_utils import wav_tone


class RegistryTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"ETA_ALLOWED_PLUGINS": ""})
        env.start()
        self.addCleanup(env.stop)
        self.entry = Mock()
        self.entry.name = "custom"
        self.entry.dist.name = "My_Plugin"
        self.entry.load.return_value = replace(registry.BUILTINS["edge"], id="custom", factory=Mock())
        entries = patch.object(registry.metadata, "entry_points", return_value=[self.entry])
        self.entries = entries.start()
        self.addCleanup(entries.stop)

    def test_disabled_and_lazy(self):
        with patch.object(registry, "import_module") as load:
            self.assertEqual(get_supported_tts_providers(), ["azure", "openai", "edge", "piper", "gemini"])
            with self.assertRaises(ValueError):
                registry.get_provider_spec("custom")
            self.entries.assert_not_called()
            os.environ["ETA_ALLOWED_PLUGINS"] = "wrong:custom, my-plugin:custom"
            self.assertIn("custom", get_supported_tts_providers())
            registry.get_provider_spec("azure")
            load.assert_not_called()
            self.entry.load.assert_not_called()
            config = GeneralConfig(None)
            config.tts = "custom"
            get_tts_provider(config)
            self.entry.load.assert_called_once()
            self.entry.load.return_value.factory.assert_called_once_with(config)
            self.assertFalse(registry.get_provider_spec("custom").is_builtin)

    def test_denied_duplicate_and_override(self):
        os.environ["ETA_ALLOWED_PLUGINS"] = "wrong:custom"
        self.assertNotIn("custom", get_supported_tts_providers())
        os.environ["ETA_ALLOWED_PLUGINS"] = "custom,edge"
        self.entries.return_value = [self.entry, self.entry]
        with self.assertRaisesRegex(ValueError, "Multiple"):
            registry.get_provider_spec("custom")
        self.entry.load.assert_not_called()
        self.entries.return_value = [self.entry]
        self.entry.load.return_value = registry.BUILTINS["edge"]
        with self.assertRaisesRegex(ValueError, "ProviderSpec"):
            registry.get_provider_spec("custom")
        self.entry.load.reset_mock()
        self.entry.name = "edge"
        self.assertTrue(registry.get_provider_spec("edge").is_builtin)
        self.assertEqual(get_supported_tts_providers().count("edge"), 1)
        self.entry.load.assert_not_called()

    def test_bad_plugin_is_isolated(self):
        os.environ["ETA_ALLOWED_PLUGINS"] = "custom"
        self.entry.load.side_effect = ImportError("broken")
        self.assertIn("custom", get_supported_tts_providers())
        with self.assertRaisesRegex(ValueError, "broken"):
            registry.get_provider_spec("custom")
        self.assertTrue(registry.get_provider_spec("gemini").is_builtin)

    def test_legacy_cost_bridge(self):
        provider = Mock()
        provider.is_free.return_value = True
        self.assertEqual(BaseTTSProvider.get_cost_estimate(provider, 1), CostEstimate("free", 0))
        provider.estimate_cost.assert_not_called()
        provider.is_free.return_value = False
        provider.estimate_cost.return_value = 2
        self.assertEqual(BaseTTSProvider.get_cost_estimate(provider, 1), CostEstimate("estimated", 2))
        with self.assertRaises(ValueError):
            CostEstimate("unknown", 0)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = GeneralConfig(None)
        self.config.chapter_start = 1
        self.config.chapter_end = -1
        self.config.worker_count = 2
        self.config.output_folder = temp.name
        self.parser = Mock()
        self.parser.get_parsed_chapters.return_value = [ParsedChapter(i, "Title", "Text") for i in range(1, 5)]
        self.parser.get_book_title.return_value = "Book"
        self.parser.get_book_author.return_value = "Author"
        self.parser.get_book_cover.return_value = None
        self.providers = []
        self.service = ConversionService(lambda config: self.parser, self.provider)

    def provider(self, config):
        provider = Mock()
        provider.get_break_string.return_value = " "
        provider.get_output_file_extension.return_value = "wav"
        provider.get_cost_estimate.return_value = CostEstimate("unknown", note="Metered")
        provider.owner = threading.get_ident()
        provider.close.side_effect = lambda: self.assertEqual(provider.owner, threading.get_ident())
        self.providers.append(provider)
        return provider

    def test_inspection_preview_decline_and_parse_failure(self):
        inspection = self.service.inspect_book(self.config)
        self.assertIsNone(inspection.estimated_cost)
        self.assertFalse(inspection.is_free)
        self.assertTrue(self.service.convert(self.config, confirm_callback=lambda _: False).cancelled)
        self.config.preview = True
        self.service.convert(self.config)
        self.parser.get_parsed_chapters.side_effect = ValueError("parse")
        with self.assertRaisesRegex(ValueError, "parse"):
            self.service.inspect_book(self.config)
        self.assertEqual(len(self.providers), 4)
        for provider in self.providers:
            provider.close.assert_called_once()

    def test_worker_ownership_on_success_error_and_cancel(self):
        for mode in ("success", "error", "cancel"):
            self.providers.clear()
            cancel = threading.Event()
            barrier = threading.Barrier(2, timeout=5)

            def factory(config, barrier=barrier, mode=mode, cancel=cancel):
                provider = self.provider(config)

                def speak(text, path, tags):
                    if tags.idx <= 2:
                        barrier.wait()
                    if mode == "cancel":
                        cancel.set()
                    if mode == "error":
                        raise ValueError("failed")
                    Path(path).write_bytes(wav_tone(80, 440).getvalue())

                provider.text_to_speech.side_effect = speak
                return provider

            service = ConversionService(lambda config: self.parser, factory)
            result = service.convert(self.config, cancel_event=cancel)
            self.assertEqual(result.status, {"success": "succeeded", "error": "failed", "cancel": "cancelled"}[mode])
            self.assertEqual(len(self.providers), 3)
            for provider in self.providers:
                provider.close.assert_called_once()

    def test_unknown_log_confirmation_and_legacy_process(self):
        module = "audiobook_generator.core.audiobook_generator"
        with (
            patch(module + ".get_book_parser", return_value=self.parser),
            patch(module + ".get_tts_provider", side_effect=self.provider),
            patch("builtins.input", return_value="n") as prompt,
            self.assertLogs(module, "INFO") as logs,
        ):
            generator = AudiobookGenerator(self.config)
            self.assertEqual(generator.run(), 0)
            prompt.assert_called_once()
            self.config.preview = True
            self.assertTrue(generator.process_chapter(1, "Title", "Text"))
        self.assertIn("unknown (Metered)", " ".join(logs.output))
        self.assertNotIn("$0.00", " ".join(logs.output))
        for provider in self.providers:
            provider.close.assert_called_once()
