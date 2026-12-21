import base64
import json
import os
import struct
import threading
import unittest
from email.utils import formatdate
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

import requests

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.diagnostics import synthesis_diagnostic
from audiobook_generator.tts_providers import gemini_tts_provider as gemini
from tests.test_utils import wav_tone


def part(data=b"ab", mime="audio/pcm;rate=24000"):
    return {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode()}}


def candidate(*parts, reason="STOP"):
    return {"candidates": [{"finishReason": reason, "content": {"parts": list(parts)}}]}


def response(payload=None, status=200, retry_after=None):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(payload if payload is not None else candidate(part())).encode()
    result._content_consumed = True
    if retry_after:
        result.headers["Retry-After"] = retry_after
    return result


class TestGemini(unittest.TestCase):
    def setUp(self):
        def start(patcher):
            self.addCleanup(patcher.stop)
            return patcher.start()

        start(patch.dict(os.environ, {"GOOGLE_API_KEY": "google", "GEMINI_API_KEY": "gemini"}, clear=True))
        self.session = start(patch.object(gemini.requests, "Session")).return_value
        self.post = self.session.post
        self.post.side_effect = lambda *a, **kw: response()
        self.tags = start(patch.object(gemini, "set_audio_tags"))
        self.export = start(patch.object(gemini.audio_io, "export_pcm_file_to_audio"))
        self.export.side_effect = lambda src, dst, fmt, **kw: Path(dst).write_bytes(Path(src).read_bytes())
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.mp3"
        self.config = GeneralConfig(None)
        self.cancel = self.config._cancel_event = threading.Event()
        self.cancel.wait = Mock(return_value=False)

    def speak(self, text="Hello."):
        provider = gemini.GeminiTTSProvider(self.config)
        self.addCleanup(provider.close)
        provider.text_to_speech(text, self.path, None)
        return provider

    def test_progress_counts_literal_break_marker(self):
        text = "Read @BRK# aloud."
        with patch.object(gemini, "report_chapter_progress") as report:
            self.speak(text)
            report.assert_called_once_with(len(text))

    def test_defaults_request_credentials_and_close(self):
        self.config.instructions = "Softly"
        provider = self.speak()
        self.assertEqual(provider.get_cost_estimate(10).kind, "unknown")
        self.assertFalse(provider.is_free())
        self.assertEqual(len(set(gemini.get_gemini_supported_voices())), 30)
        args, kwargs = self.post.call_args
        self.assertEqual(args, ("https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash-tts:generateContent",))
        self.assertEqual(kwargs["headers"], {"x-goog-api-key": "google"})
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["json"], {
            "contents": [{"role": "user", "parts": [{"text": "Hello.", "speechMetadata": {"style": "Softly"}}]}],
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
                "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Kore"}}}},
        })
        provider.close()
        self.session.close.assert_called_once()
        del os.environ["GOOGLE_API_KEY"]
        self.config.instructions = ""
        self.config.model_name = "new-model_1.1"
        self.config.voice_name = "Future"
        with self.assertLogs(gemini.logger, "WARNING"):
            self.speak()
        args, kwargs = self.post.call_args
        self.assertIn("new-model_1.1:", args[0])
        self.assertEqual(kwargs["headers"], {"x-goog-api-key": "gemini"})
        self.assertEqual(kwargs["json"]["contents"][0]["parts"], [{"text": "Hello."}])

    def test_unknown_voice_warning_never_echoes_user_input(self):
        os.environ["GEMINI_API_KEY"] = "opaque-TEST-CANARY"
        self.config.preview = True
        for voice in ("opaque-TEST-CANARY", "Future\nprivate-content"):
            self.config.voice_name = voice
            with self.subTest(voice=voice):
                with self.assertLogs(gemini.logger, "WARNING") as logs:
                    gemini.GeminiTTSProvider(self.config).close()
                self.assertNotIn(voice, logs.output[0])
                self.assertIn("Unrecognized Gemini voice", logs.output[0])

    def test_invalid_config(self):
        for model in ("..", ".", "a/b", "abc?key=x", "%2f", "name\n"):
            self.config.model_name = model
            with self.assertRaises(ValueError):
                self.speak()
        self.config.model_name = None
        self.config.output_format = "exe"
        with self.assertRaises(ValueError):
            self.speak()
        self.config.output_format = None
        os.environ.clear()
        with self.assertRaisesRegex(ValueError, "API_KEY"):
            self.speak()
        self.post.assert_not_called()

    def test_wav_with_extra_chunk_and_pcm_order(self):
        wav = wav_tone(16, 440, 24000).getvalue()
        index = wav.index(b"data")
        extra = b"JUNK\x04\0\0\0junk"
        padded = b"RIFF" + struct.pack("<I", len(wav) + len(extra) - 8) + wav[8:index] + extra + wav[index:]
        self.post.side_effect = [response(candidate(
            part(padded, "audio/x-wav"), part(b"ab", "audio/L16; rate=24000"),
            part(b"cd", "audio/L16;codec=pcm;rate=24000"), part(b"ef", "audio/pcm; endian=big"),
        ))]
        self.speak()
        self.assertEqual(self.path.read_bytes(), wav[index + 8:] + b"bacdfe")
        self.assertIs(self.export.call_args.kwargs["cancel_event"], self.cancel)
        self.tags.assert_called_once()

    def test_wav_rejects_rounded_sample_width_and_partial_frame(self):
        wav = wav_tone(16, 440, 24000).getvalue()
        for offset, fmt, value in (
            (wav.index(b"fmt ") + 22, "<H", 12),
            (wav.index(b"data") + 4, "<I", 31),
        ):
            malformed = bytearray(wav)
            struct.pack_into(fmt, malformed, offset, value)
            self.post.side_effect = [response(candidate(part(malformed, "audio/wav")))]
            with self.assertRaises(ValueError):
                self.speak()
        self.export.assert_not_called()

    def test_invalid_responses_fail_once_and_preserve_destination(self):
        self.path.write_bytes(b"old")
        for payload in (
            {}, candidate(), candidate(part(b"")), candidate(part(b"a")), candidate(part(b"bad", "audio/wav")),
            candidate(part(wav_tone(10, 440).getvalue(), "audio/wav")), candidate(part(mime="audio/mpeg")),
            candidate(part(mime="audio/L16;rate=8000")), candidate(part(mime="audio/pcm;channels=2")),
            candidate(part(), {"inlineData": {"mimeType": "audio/pcm", "data": "YW!I="}}),
            candidate(part(), reason="SAFETY"), candidate(part(), reason="RECITATION"),
            {"promptFeedback": {"blockReason": "SAFETY"}},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.post.side_effect = [response(payload)]
                self.speak()
        self.assertEqual(self.path.read_bytes(), b"old")
        self.cancel.wait.assert_not_called()
        self.export.assert_not_called()

    def test_truncated_candidate_is_discarded_and_bisection_bounded(self):
        truncated = candidate(part(b"junk"), reason="MAX_TOKENS")
        self.post.side_effect = [response(truncated), response(candidate(part(b"12"))), response(candidate(part(b"34")))]
        with self.assertLogs("audiobook_generator.synthesis", "DEBUG") as logs:
            self.speak("abcd")
        self.assertIn("Gemini chunk=1/1 chars=4", str(logs.output))
        self.assertIn("MAX_TOKENS", str(logs.output))
        self.assertNotIn("abcd", str(logs.output))
        texts = [c.kwargs["json"]["contents"][0]["parts"][0]["text"] for c in self.post.call_args_list]
        self.assertEqual(texts, ["abcd", "ab", "cd"])
        self.assertEqual(self.path.read_bytes(), b"1234")
        self.export.assert_called_once()
        self.post.reset_mock()
        self.post.side_effect = lambda *a, **kw: response(truncated)
        with self.assertRaisesRegex(ValueError, "MAX_TOKENS"):
            self.speak("x" * 128)
        self.assertEqual(self.post.call_count, gemini.MAX_DEPTH + 1)

    def test_long_retry_after_keeps_rate_limit_diagnostic(self):
        self.post.side_effect = [response(status=429, retry_after="120")]
        with self.assertRaises(ValueError) as raised:
            self.speak()
        self.assertEqual(synthesis_diagnostic(raised.exception)["code"], "rate_limited")
        self.post.assert_called_once()
        self.cancel.wait.assert_not_called()

    def test_stop_without_audio_diagnostic(self):
        self.post.side_effect = [response(candidate({"text": "PRIVATE TEXT"}))]
        with self.assertRaises(ValueError) as raised:
            self.speak()
        self.assertEqual(synthesis_diagnostic(raised.exception)["code"], "no_audio")
        self.assertNotIn("PRIVATE TEXT", str(raised.exception))
        self.post.assert_called_once()
        self.export.assert_not_called()

    def test_fatal_status_and_retry_budget(self):
        for status in (302, 400, 401, 403, 404, 501):
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, str(status)):
                self.post.side_effect = [response(status=status)]
                self.speak()
        self.cancel.wait.assert_not_called()
        self.post.side_effect = requests.Timeout()
        with self.assertRaises(requests.Timeout):
            self.speak()
        self.assertEqual(self.cancel.wait.call_count, gemini.MAX_RETRIES)

    def test_http_diagnostics_keep_status_but_not_provider_data(self):
        for status, code, attempts in (
            (401, "authentication_failed", 1),
            (403, "authentication_failed", 1),
            (408, "timeout", 6),
            (429, "rate_limited", 6),
        ):
            with self.subTest(status=status):
                self.post.reset_mock()
                self.post.side_effect = [response({"error": "sk-CANARY"}, status) for _ in range(attempts)]
                with self.assertRaises(ValueError) as raised:
                    self.speak("PRIVATE TEXT")
                self.assertEqual(self.post.call_count, attempts)
                self.assertEqual(synthesis_diagnostic(raised.exception)["code"], code)
                self.assertNotIn("CANARY", str(raised.exception))
                self.assertNotIn("PRIVATE TEXT", str(raised.exception))
                self.assertIsNone(getattr(raised.exception, "response", None))

    @patch.object(gemini.time, "time", return_value=100000)
    def test_transient_retries(self, now):
        self.post.side_effect = [
            response(status=429, retry_after="3"), response(status=503, retry_after=formatdate(100007, usegmt=True)),
            response(status=408), requests.ConnectionError(), response(),
        ]
        with self.assertLogs("audiobook_generator.synthesis", "WARNING") as logs:
            self.speak()
        self.assertIn("Gemini retry=1/5 wait=3s code=rate_limited", logs.output[0])
        self.assertIn("may incur charges", logs.output[0])
        self.assertIn("code=connection_failed", logs.output[3])
        self.assertEqual(self.cancel.wait.call_args_list[:2], [call(3), call(7)])
        self.assertEqual(self.path.read_bytes(), b"ab")
        self.export.assert_called_once()

    def test_cancel_before_during_request_and_backoff(self):
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            self.speak()
        self.post.assert_not_called()
        self.cancel.clear()
        self.post.side_effect = [response(status=429)]
        self.cancel.wait.return_value = True
        with self.assertRaises(InterruptedError):
            self.speak()
        self.post.side_effect = lambda *a, **kw: self.cancel.set() or response()
        with self.assertRaises(InterruptedError):
            self.speak()
        self.export.assert_not_called()

    def test_cancel_during_export(self):
        self.export.side_effect = lambda *a, **kw: kw["cancel_event"].set()
        with self.assertRaises(InterruptedError):
            self.speak()
        self.tags.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_style_budget(self):
        self.config.instructions = "slow"
        for lang, limit in (("zh-CN", 296), ("ja", 296), ("ko", 296), ("en", 996)):
            self.config.language = lang
            self.post.reset_mock()
            self.speak("x" * (limit + 1))
            self.assertEqual(self.post.call_count, 2)
            self.assertEqual(len(self.post.call_args_list[0].kwargs["json"]["contents"][0]["parts"][0]["text"]), limit)

    def test_instruction_limit_is_checked_before_preview_and_conversion(self):
        for language, limit in (("zh-CN", 300), ("ja", 300), ("ko-KR", 300), ("en", 1000)):
            for preview in (True, False):
                with self.subTest(language=language, preview=preview):
                    self.config.language = language
                    self.config.preview = preview
                    self.config.instructions = "x" * (limit - 1)
                    gemini.GeminiTTSProvider(self.config).close()
                    self.config.instructions += "x"
                    with self.assertRaisesRegex(ValueError, "chunk budget"):
                        gemini.GeminiTTSProvider(self.config)
        self.post.assert_not_called()


class GeminiExportTests(unittest.TestCase):
    @patch.dict(os.environ, {"GOOGLE_API_KEY": "offline"})
    @patch.object(requests.Session, "post")
    def test_real_encoding_and_aac_tags(self, post):
        from mutagen.id3 import ID3

        from audiobook_generator.core.audio_tags import AudioTags

        wav = wav_tone(12000, 440, 24000).getvalue()
        post.side_effect = lambda *a, **kw: response(candidate(part(wav, "audio/wav")))
        with TemporaryDirectory() as directory:
            for fmt in gemini.get_gemini_supported_output_formats():
                with self.subTest(fmt=fmt):
                    config = GeneralConfig(None)
                    config.output_format = fmt
                    path = Path(directory) / f"test.{fmt}"
                    provider = gemini.GeminiTTSProvider(config)
                    try:
                        provider.text_to_speech("Test.", path, AudioTags("Title", "Author", "Book", 1))
                    finally:
                        provider.close()
                    self.assertEqual(gemini.audio_io.probe_audio_stream(path)["channels"], 1)
                    if fmt in ("mp3", "aac"):
                        self.assertEqual(str(ID3(path)["TIT2"]), "Title")
