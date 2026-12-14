import unittest
from inspect import signature
from threading import Event
from unittest.mock import Mock, patch

from openai import OpenAIError

from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.tts_providers import openai_tts_provider as openai_tts
from audiobook_generator.tts_providers.base_tts_provider import get_tts_provider
from audiobook_generator.tts_providers.openai_tts_provider import OpenAITTSProvider
from tests.test_utils import get_openai_config


class TestOpenAiTtsProvider(unittest.TestCase):

    @patch.dict("os.environ", {}, clear=True)
    def test_missing_env_var_keys(self):
        config = get_openai_config()
        with self.assertRaises(OpenAIError):
            get_tts_provider(config)

    @patch.dict('os.environ', {'OPENAI_API_KEY': 'fake_key'}, clear=True)
    def test_estimate_cost(self):
        config = get_openai_config()
        tts_provider = get_tts_provider(config)
        self.assertIsInstance(tts_provider, OpenAITTSProvider)
        self.assertEqual(tts_provider.estimate_cost(1000000), 15)

    @patch.dict('os.environ', {'OPENAI_API_KEY': 'fake_key'}, clear=True)
    def test_default_args(self):
        config = get_openai_config()
        config.model_name = None
        config.voice_name = None
        config.output_format = None
        tts_provider = get_tts_provider(config)
        self.assertIsInstance(tts_provider, OpenAITTSProvider)
        self.assertEqual(tts_provider.config.model_name, "gpt-4o-mini-tts")
        self.assertEqual(tts_provider.config.voice_name, "alloy")
        self.assertEqual(tts_provider.config.output_format, "mp3")

    def test_plain_text_pauses_before_chunking(self):
        with (
            patch.object(openai_tts, "OpenAI") as client,
            patch.object(openai_tts, "merge_audio_segments"),
            patch.object(openai_tts, "set_audio_tags"),
        ):
            create = client.return_value.audio.speech.create
            create.return_value.content = b"audio"
            provider = OpenAITTSProvider(get_openai_config())
            provider.text_to_speech("Heading\n\n“Done!”\n\nLast", "chapter.mp3",
                                    AudioTags("Chapter", "Author", "Book", 1))
            self.assertEqual(create.call_args.kwargs["input"], "Heading.\n\n“Done!”\n\nLast")

    def test_speech_request_only_includes_nonempty_instructions(self):
        for model, instructions in (
            ("tts-1", None),
            ("tts-1-hd", ""),
            ("gpt-4o-mini-tts", None),
            ("gpt-4o-mini-tts", ""),
            ("gpt-4o-mini-tts", "Speak softly."),
        ):
            with (
                self.subTest(model=model, instructions=instructions),
                patch.object(openai_tts, "OpenAI") as client,
                patch.object(openai_tts, "merge_audio_segments"),
                patch.object(openai_tts, "set_audio_tags"),
            ):
                config = get_openai_config()
                config.model_name = model
                config.instructions = instructions
                create_speech = client.return_value.audio.speech.create
                create_speech.return_value.content = b"audio"

                OpenAITTSProvider(config).text_to_speech(
                    "Hello world.", "chapter.mp3", AudioTags("Chapter", "Author", "Book", 1)
                )

                kwargs = dict(
                    model=model, voice="echo", speed=1.0, input="Hello world.", response_format="mp3"
                )
                if instructions:
                    kwargs["instructions"] = instructions
                create_speech.assert_called_once_with(**kwargs)

    def test_speech_uses_config_from_openai_web_ui(self):
        try:
            from audiobook_generator.ui import web_ui
        except ModuleNotFoundError as exc:
            if exc.name not in {"gradio", "gradio_log", "PIL"}:
                raise
            self.skipTest("requires the optional UI dependencies")

        form = dict.fromkeys(signature(web_ui.process_ui_form).parameters)
        form.update(
            input_file="book.epub", output_dir="output", worker_count=1,
            selected_tts="OpenAI", model="tts-1", voices="alloy", speed=1.0, openai_output_format="mp3",
        )
        with (
            patch.object(web_ui, "launch_audiobook_generator") as launch,
            patch.object(openai_tts, "OpenAI") as client,
            patch.object(openai_tts, "merge_audio_segments") as merge,
            patch.object(openai_tts, "set_audio_tags"),
        ):
            web_ui.process_ui_form(**form)
            config, = launch.call_args.args
            self.assertEqual(config.language, "en-US")

            create_speech = client.return_value.audio.speech.create
            create_speech.return_value.content = b"audio"
            OpenAITTSProvider(config).text_to_speech(
                "Hello world. Second sentence.", "chapter.mp3",
                AudioTags("Chapter", "Author", "Book", 1),
            )

        create_speech.assert_called_once_with(
            model="tts-1", voice="alloy", speed=1.0,
            input="Hello world. Second sentence.", response_format="mp3",
        )
        merge.assert_called_once()

    def test_rejects_instructions_for_unsupported_model(self):
        for model in ("tts-1", "tts-1-hd"):
            with (
                self.subTest(model=model),
                patch.dict("os.environ", {"OPENAI_BASE_URL": "https://api.openai.com/v1"}, clear=True),
                self.assertRaisesRegex(ValueError, "Instructions are only supported"),
            ):
                config = get_openai_config()
                config.model_name = model
                config.instructions = "Speak softly."
                OpenAITTSProvider(config)

    def test_custom_and_dated_models_accept_instructions_with_appropriate_pricing(self):
        for base_url, model, is_free, cost in (
            ("https://api.openai.com/v1/", "gpt-4o-mini-tts-2025-12-15", False, 3.0),
            ("https://API。OPENAI。COM.:443/v1", "gpt-4o-mini-tts", False, 3.0),
            ("https://api.openai.com@other.invalid/v1", "tts-1", True, 0.0),
            ("http://kokoro.invalid/v1", "kokoro", True, 0.0),
            ("https://api.openai.com.example/v1", "tts-1", True, 0.0),
        ):
            with (
                self.subTest(base_url=base_url, model=model),
                patch.dict("os.environ", {"OPENAI_BASE_URL": base_url}, clear=True),
                patch.object(openai_tts, "OpenAI") as client,
                patch.object(openai_tts, "merge_audio_segments"),
                patch.object(openai_tts, "set_audio_tags"),
            ):
                config = get_openai_config()
                config.model_name = model
                config.instructions = "Speak softly."
                provider = OpenAITTSProvider(config)
                self.assertIs(provider.is_free(), is_free)
                self.assertEqual(provider.estimate_cost(1000000), cost)
                create = client.return_value.audio.speech.create
                create.return_value.content = b"audio"
                provider.text_to_speech(
                    "Hello.", "chapter.mp3", AudioTags("Chapter", "Author", "Book", 1)
                )
                create.assert_called_once()
                self.assertEqual(create.call_args.kwargs["model"], model)
                self.assertEqual(create.call_args.kwargs["instructions"], config.instructions)

    def test_cancellation_prevents_further_requests_and_output(self):
        for chunks, initially_cancelled in ((["First", "Second"], False), (["Only"], False), (["Only"], True)):
            with (
                self.subTest(chunks=chunks, initially_cancelled=initially_cancelled),
                patch.object(openai_tts, "OpenAI") as client,
                patch.object(openai_tts, "split_text", return_value=chunks),
                patch.object(openai_tts, "merge_audio_segments") as merge,
                patch.object(openai_tts, "set_audio_tags") as tags,
            ):
                config = get_openai_config()
                cancel = config._cancel_event = Event()
                if initially_cancelled:
                    cancel.set()

                def cancel_during_request(**kwargs):
                    cancel.set()
                    return Mock(content=b"audio")

                create = client.return_value.audio.speech.create
                create.side_effect = cancel_during_request
                with self.assertRaisesRegex(InterruptedError, "Conversion cancelled"):
                    OpenAITTSProvider(config).text_to_speech(
                        "Hello.", "chapter.mp3", AudioTags("Chapter", "Author", "Book", 1)
                    )
                self.assertEqual(create.call_count, 0 if initially_cancelled else 1)
                merge.assert_not_called()
                tags.assert_not_called()


if __name__ == '__main__':
    unittest.main()
