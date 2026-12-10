import unittest
from unittest.mock import patch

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

    @patch.dict('os.environ', {'OPENAI_API_KEY': 'fake_key'})
    def test_estimate_cost(self):
        config = get_openai_config()
        tts_provider = get_tts_provider(config)
        self.assertIsInstance(tts_provider, OpenAITTSProvider)
        self.assertEqual(tts_provider.estimate_cost(1000000), 15)

    @patch.dict('os.environ', {'OPENAI_API_KEY': 'fake_key'})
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

    def test_rejects_instructions_for_unsupported_model(self):
        config = get_openai_config()
        config.instructions = "Speak softly."
        with self.assertRaisesRegex(ValueError, "Instructions are only supported"):
            OpenAITTSProvider(config)


if __name__ == '__main__':
    unittest.main()
