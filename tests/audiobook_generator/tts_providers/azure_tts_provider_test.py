import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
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
        with self.assertRaisesRegex(ValueError, r"docs/providers\.md#azure"):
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
    tags = AudioTags("Chapter", "Author", "Book", 1)

    def _http_response(self, status, retry_after=None):
        response = azure.requests.Response()
        response.status_code = status
        if retry_after is not None:
            response.headers["Retry-After"] = retry_after
        return response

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

    def test_request_logs_do_not_include_prose_or_provider_details(self):
        for responses in ([azure.requests.HTTPError("secret")], [Mock(text="token"), azure.requests.HTTPError("secret")]):
            with (
                patch.object(azure.requests, "post", side_effect=responses),
                self.assertLogs("audiobook_generator.synthesis", "DEBUG") as logs,
                self.assertRaises(azure.requests.HTTPError),
            ):
                AzureTTSProvider(get_azure_config()).text_to_speech(
                    "Private prose.", "chapter.mp3", AudioTags("Title", "Author", "Book", 1)
                )
            self.assertNotIn("secret", str(logs.output))
            self.assertNotIn("Private prose", str(logs.output))
            self.assertNotIn("Title", str(logs.output))
            self.assertIn("Azure chunk=1/1 chars=14", str(logs.output))
            self.assertTrue(all(r.chapter_idx == 1 for r in logs.records))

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
        self.assertIs(provider.token_expiry_time.tzinfo, UTC)
        self.assertFalse(provider.is_access_token_expired())
        provider.token_expiry_time = datetime.now(UTC) - timedelta(seconds=1)
        self.assertTrue(provider.is_access_token_expired())

    def test_cancellation_stops_token_and_speech_retries(self):
        for request in ("token", "speech"):
            with self.subTest(request=request):
                config = get_azure_config()
                cancel = config._cancel_event = Event()
                provider = AzureTTSProvider(config)
                if request == "speech":
                    provider.access_token = "fake_token"
                    provider.token_expiry_time = datetime.now(UTC) + timedelta(minutes=5)

                def cancel_backoff(timeout, cancel=cancel):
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

    def test_permanent_http_errors_fail_fast_on_both_endpoints(self):
        for endpoint in ("token", "speech"):
            for status in (400, 401, 403, 404, 422):
                with self.subTest(endpoint=endpoint, status=status):
                    provider = AzureTTSProvider(get_azure_config())
                    with (
                        patch.object(provider, "auto_renew_access_token"),
                        patch.object(azure.requests, "post", return_value=self._http_response(status)) as post,
                        patch.object(azure, "sleep") as sleep,
                        self.assertRaises(azure.requests.HTTPError) as error,
                    ):
                        if endpoint == "token":
                            provider.get_access_token()
                        else:
                            provider.text_to_speech("Hello.", "chapter.mp3", self.tags)
                    self.assertEqual(error.exception.response.status_code, status)
                    post.assert_called_once()
                    sleep.assert_not_called()

    def test_cached_token_401_refreshes_once_without_backoff(self):
        for final_status in (200, 401):
            provider = AzureTTSProvider(get_azure_config())
            provider.access_token = "old"
            provider.token_expiry_time = datetime.now(UTC) + timedelta(minutes=2)
            final_response = Mock(content=b"audio") if final_status == 200 else self._http_response(401)
            with (
                self.subTest(status=final_status),
                patch.object(azure.requests, "post", side_effect=[
                    self._http_response(401), Mock(text="fresh"), final_response
                ]) as post,
                patch.object(azure, "sleep") as sleep,
                patch.object(azure, "merge_audio_segments") as merge,
                patch.object(azure, "set_audio_tags"),
            ):
                if final_status == 401:
                    with self.assertRaises(azure.requests.HTTPError):
                        provider.text_to_speech("Hello.", "chapter.mp3", self.tags)
                    merge.assert_not_called()
                else:
                    provider.text_to_speech("Hello.", "chapter.mp3", self.tags)
                    merge.assert_called_once()
                first, refresh, last = post.call_args_list
                self.assertEqual(first.kwargs["headers"]["Authorization"], "Bearer old")
                self.assertEqual(refresh.args, (provider.TOKEN_URL,))
                self.assertEqual(last.kwargs["headers"]["Authorization"], "Bearer fresh")
                sleep.assert_not_called()

    def test_retry_after_numeric_and_invalid_values(self):
        for value, expected in ((" 0.5 ", 0.5), ("0", 0), ("-1", 4), ("NaN", 4), ("invalid", 4)):
            with self.subTest(value=value), patch.object(azure, "sleep") as sleep:
                error = azure.requests.HTTPError(response=self._http_response(429, value))
                azure._wait_before_retry(error, 2, None)
                sleep.assert_called_once_with(expected)

    def test_control_only_chapter_stops_before_publication(self):
        provider = AzureTTSProvider(get_azure_config())
        with (
            patch.object(azure.requests, "post") as post,
            patch.object(azure, "set_audio_tags") as tags,
            self.assertRaisesRegex(ValueError, "no text"),
        ):
            provider.text_to_speech("\x00\x07", "chapter.mp3", self.tags)
        post.assert_not_called()
        tags.assert_not_called()

    def test_transient_http_errors_retry_and_honor_capped_retry_after(self):
        for endpoint in ("token", "speech"):
            with self.subTest(endpoint=endpoint):
                responses = [
                    self._http_response(429, "120"),
                    self._http_response(503, "2"),
                    self._http_response(408),
                    self._http_response(500, "90"),
                    Mock(text="token", content=b"audio"),
                ]
                provider = AzureTTSProvider(get_azure_config())
                with (
                    self.assertLogs("audiobook_generator.synthesis", "WARNING") as logs,
                    patch.object(provider, "auto_renew_access_token"),
                    patch.object(azure.requests, "post", side_effect=responses) as post,
                    patch.object(azure, "sleep") as sleep,
                    patch.object(azure, "merge_audio_segments"),
                    patch.object(azure, "set_audio_tags"),
                ):
                    if endpoint == "token":
                        self.assertEqual(provider.get_access_token(), "token")
                    else:
                        provider.text_to_speech("Hello.", "chapter.mp3", self.tags)
                self.assertEqual(post.call_count, 5)
                self.assertEqual(len(logs.records), 4)
                self.assertIn(f"Azure {endpoint} retry=1/5 wait=60s code=rate_limited", logs.output[0])
                self.assertIn("retry=3/5 wait=4s code=timeout", logs.output[2])
                self.assertEqual([call.args[0] for call in sleep.call_args_list], [60, 2, 4, 8])

    def test_exponential_backoff_is_capped_and_stops_at_attempt_limit(self):
        provider = AzureTTSProvider(get_azure_config())
        with (
            patch.object(azure, "MAX_RETRIES", 9),
            patch.object(azure.requests, "post", return_value=self._http_response(500)) as post,
            patch.object(azure, "sleep") as sleep,
            self.assertRaises(azure.requests.HTTPError),
        ):
            provider.get_access_token()
        self.assertEqual(post.call_count, 9)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2, 4, 8, 16, 32, 60, 60])

    def test_literal_marker_is_spoken_and_only_structural_breaks_count(self):
        from audiobook_generator.utils.pauses import MarkedText
        provider = AzureTTSProvider(get_azure_config())
        text = MarkedText(("Literal @BRK# & <example>", "Following paragraph"))
        with (
            patch.object(provider, "auto_renew_access_token"),
            patch.object(azure.requests, "post", return_value=Mock(content=b"audio")) as post,
            patch.object(azure, "merge_audio_segments"),
            patch.object(azure, "set_audio_tags"),
        ):
            provider.text_to_speech(text, "chapter.mp3", self.tags)
        xml = ElementTree.fromstring(post.call_args.kwargs["data"])
        self.assertEqual(len(xml.findall(".//{*}break")), 1)
        self.assertIn("Literal @BRK# & <example>", "".join(xml.itertext()))

    def test_marker_collision_at_chunk_boundary_keeps_pause_with_text(self):
        from audiobook_generator.utils.pauses import (
            BREAK_MARKER,
            MarkedText,
            synthesis_text,
        )

        text = MarkedText(("x" * 2993 + " @BRK#", "y" * 3000))
        joined, marker = synthesis_text(text, BREAK_MARKER)
        chunks, chunk_marker = azure.synthesis_chunks(text, "en")

        self.assertTrue(all(chunk.replace(chunk_marker, "").strip() for chunk in chunks))
        self.assertEqual(marker, "\ue000")
        self.assertEqual(joined, marker.join(text.paragraphs))

    def test_xml_controls_are_removed_and_each_request_has_at_most_40_breaks(self):
        provider = AzureTTSProvider(get_azure_config())
        text = "Tea\x00 & ca\x08ke\x0b\x0c\x1f\x7f. " + "Entry @BRK# " * 85 + "Final entry."
        with (
            patch.object(provider, "auto_renew_access_token"),
            patch.object(azure.requests, "post", return_value=Mock(content=b"audio")) as post,
            patch.object(azure, "merge_audio_segments"),
            patch.object(azure, "set_audio_tags"),
        ):
            provider.text_to_speech(text, "chapter.mp3", self.tags)

        namespace = "{http://www.w3.org/2001/10/synthesis}"
        voices = [
            ElementTree.fromstring(call.kwargs["data"]).find(f"{namespace}voice")
            for call in post.call_args_list
        ]
        self.assertEqual([len(voice.findall(f"{namespace}break")) for voice in voices], [40, 40, 5])
        spoken_text = " ".join("".join(voice.itertext()) for voice in voices)
        self.assertIn("Tea & cake.", spoken_text)
        self.assertEqual(spoken_text.count("Entry"), 85)
        self.assertTrue(spoken_text.endswith("Final entry."))

    def test_all_advertised_formats_have_extensions(self):
        provider = AzureTTSProvider(get_azure_config())
        expected = {
            "g722-16khz-64kbps": "g722",
            "raw-8khz-8bit-mono-alaw": "alaw",
            "raw-8khz-8bit-mono-mulaw": "mulaw",
        }
        for output_format in azure.get_azure_supported_output_formats():
            with self.subTest(output_format=output_format):
                provider.config.output_format = output_format
                extension = provider.get_output_file_extension()
                self.assertTrue(extension)
                if output_format in expected:
                    self.assertEqual(extension, expected[output_format])

    def test_raw_m4b_is_rejected_before_synthesis(self):
        config = get_azure_config()
        config.output_m4b = True
        config.output_format = "raw-24khz-16bit-mono-pcm"
        with patch.object(azure.requests, "post") as post, self.assertRaisesRegex(ValueError, "M4B"):
            AzureTTSProvider(config)
        post.assert_not_called()

    def test_raw_format_audio_is_merged_across_requests(self):
        for output_format in ("g722-16khz-64kbps", "raw-8khz-8bit-mono-alaw", "raw-8khz-8bit-mono-mulaw"):
            with (
                self.subTest(output_format=output_format),
                TemporaryDirectory() as directory,
                patch.object(azure, "split_text", return_value=["First", "Second"]),
                patch.object(azure.requests, "post", side_effect=[
                    Mock(text="token"), Mock(content=b"first"), Mock(content=b"second")
                ]),
                patch.object(azure, "set_audio_tags") as tag,
            ):
                config = get_azure_config()
                config.output_format = output_format
                provider = AzureTTSProvider(config)
                output = Path(directory) / f"chapter.{provider.get_output_file_extension()}"
                provider.text_to_speech("First Second", str(output), self.tags)
                self.assertEqual(output.read_bytes(), b"firstsecond")
                tag.assert_not_called()


if __name__ == '__main__':
    unittest.main()
