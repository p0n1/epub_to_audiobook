import unittest
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.tts_providers import azure_tts_provider as azure
from audiobook_generator.tts_providers.azure_tts_provider import AzureTTSProvider
from audiobook_generator.tts_providers.base_tts_provider import get_tts_provider
from tests.test_utils import get_azure_config


class TestAzureTtsProvider(unittest.TestCase):

    @patch.dict("os.environ", {}, clear=True)
    def test_missing_env_var_keys(self):
        config = get_azure_config()
        with self.assertRaises(ValueError):
            get_tts_provider(config)

    @patch.dict('os.environ', {'MS_TTS_KEY': 'fake_key', 'MS_TTS_REGION': 'fake_region'})
    def test_estimate_cost(self):
        config = get_azure_config()
        tts_provider = get_tts_provider(config)
        self.assertIsInstance(tts_provider, AzureTTSProvider)
        self.assertEqual(tts_provider.estimate_cost(1000000), 16)

    @patch.dict('os.environ', {'MS_TTS_KEY': 'fake_key', 'MS_TTS_REGION': 'fake_region'})
    def test_default_args(self):
        config = get_azure_config()
        config.voice_name = None
        config.output_format = None
        tts_provider = get_tts_provider(config)
        self.assertIsInstance(tts_provider, AzureTTSProvider)
        self.assertEqual(tts_provider.config.voice_name, "en-US-GuyNeural")
        self.assertEqual(tts_provider.config.output_format, "audio-24khz-48kbitrate-mono-mp3")


@patch.dict("os.environ", {"MS_TTS_KEY": "fake_key", "MS_TTS_REGION": "fake_region"})
class TestAzureSpeechRequest(unittest.TestCase):
    def test_default_ssml_keeps_text_directly_inside_voice(self):
        provider = AzureTTSProvider(get_azure_config())

        self.assertEqual(
            provider._build_ssml("Tea &amp; cake"),
            "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' "
            "xml:lang='en-US'><voice name='en-US-GuyNeural'>Tea &amp; cake</voice></speak>",
        )

    def test_prosody_is_nested_inside_voice_with_only_configured_attributes(self):
        provider = AzureTTSProvider(get_azure_config())
        for rate, volume, pitch, expected in (
            ("+20%", "-10%", "+50Hz", {"rate": "+20%", "volume": "-10%", "pitch": "+50Hz"}),
            ("", None, "-50Hz", {"pitch": "-50Hz"}),
            ("+10%'&", None, None, {"rate": "+10%'&"}),
        ):
            with self.subTest(rate=rate, volume=volume, pitch=pitch):
                provider.config.voice_rate = rate
                provider.config.voice_volume = volume
                provider.config.voice_pitch = pitch
                root = ElementTree.fromstring(
                    provider._build_ssml("Tea &amp; cake <break time='1250ms' />")
                )
                namespace = "{http://www.w3.org/2001/10/synthesis}"
                voice = root.find(f"{namespace}voice")
                self.assertEqual(voice.attrib, {"name": "en-US-GuyNeural"})
                prosody = voice.find(f"{namespace}prosody")
                self.assertEqual(prosody.attrib, expected)
                self.assertEqual(prosody.text, "Tea & cake ")
                self.assertEqual(prosody.find(f"{namespace}break").attrib, {"time": "1250ms"})

    def test_token_and_speech_requests_use_timeout(self):
        provider = AzureTTSProvider(get_azure_config())
        provider.config.voice_rate = "+20%"
        with (
            patch.object(azure.requests, "post", side_effect=[
                Mock(text="fake_token"), Mock(content=b"audio")
            ]) as post,
            patch.object(azure, "merge_audio_segments"),
            patch.object(azure, "set_audio_tags"),
        ):
            provider.text_to_speech(
                "Tea & cake.", "chapter.mp3", AudioTags("Chapter", "Author", "Book", 1)
            )

        self.assertEqual(post.call_count, 2)
        token_request, speech_request = post.call_args_list
        self.assertEqual(token_request.args, (provider.TOKEN_URL,))
        self.assertEqual(token_request.kwargs["timeout"], 60)
        self.assertEqual(speech_request.args, (provider.TTS_URL,))
        self.assertEqual(speech_request.kwargs["timeout"], 60)
        self.assertIn(b"<prosody rate='+20%'>Tea &amp; cake.</prosody>", speech_request.kwargs["data"])
        self.assertIs(provider.token_expiry_time.tzinfo, timezone.utc)
        self.assertFalse(provider.is_access_token_expired())
        provider.token_expiry_time = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.assertTrue(provider.is_access_token_expired())

    def test_cancellation_stops_token_and_speech_retries(self):
        for request in ("token", "speech"):
            with self.subTest(request=request):
                config = get_azure_config()
                cancel = config._cancel_event = Event()
                provider = AzureTTSProvider(config)
                if request == "speech":
                    provider.access_token = "fake_token"
                    provider.token_expiry_time = datetime.now(timezone.utc) + timedelta(minutes=5)

                def cancel_backoff(timeout):
                    cancel.set()
                    return True

                with (
                    patch.object(cancel, "wait", side_effect=cancel_backoff) as wait,
                    patch.object(azure, "sleep", side_effect=AssertionError("backoff must be interruptible")),
                    patch.object(azure.requests, "post", side_effect=azure.requests.ConnectionError) as post,
                ):
                    with self.assertRaisesRegex(InterruptedError, "Conversion cancelled"):
                        provider.text_to_speech("Hello.", "chapter.mp3", AudioTags("Chapter", "Author", "Book", 1))

                wait.assert_called_once_with(1)
                post.assert_called_once()
                self.assertEqual(post.call_args.args, (provider.TOKEN_URL if request == "token" else provider.TTS_URL,))


if __name__ == '__main__':
    unittest.main()
