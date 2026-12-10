import asyncio
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

from pydub import AudioSegment

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.tts_providers import edge_tts_provider
from audiobook_generator.tts_providers.edge_tts_provider import CommWithPauses, EdgeTTSProvider


def get_edge_config():
    """Helper function to create a basic EdgeTTS config for testing"""
    args = MagicMock(
        input_file='../../../examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub',
        output_folder='output',
        preview=False,
        output_text=False,
        log='INFO',
        newline_mode='double',
        chapter_start=1,
        chapter_end=-1,
        remove_endnotes=False,
        tts='edge',
        language='en-US',
        voice_name='en-US-GuyNeural',
        output_format='audio-24khz-48kbitrate-mono-mp3',
        model_name='',
        break_duration='1250'
    )
    return GeneralConfig(args)


class TestEdgeTtsProvider(unittest.TestCase):

    def setUp(self):
        """Set up test fixtures"""
        self.comm_with_pauses = CommWithPauses(
            text="Test text",
            voice_name="en-US-GuyNeural",
            break_string=" @BRK#".strip(),
            break_duration=1250,
            output_format_ext="mp3"
        )

    def test_is_meaningful_text_empty_strings(self):
        """Test that empty strings are filtered out"""
        self.assertFalse(self.comm_with_pauses._is_meaningful_text(""))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("   "))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("\t"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("\n"))

    def test_is_meaningful_text_single_letters(self):
        """Test that single letters are kept"""
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("A"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("B"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("C"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("I"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("a"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("1"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("0"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("的"))

    def test_is_meaningful_text_single_punctuation(self):
        """Test that single punctuation marks are filtered out"""
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("'"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("."))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text(","))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("!"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("?"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text(":"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text(";"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("。"))

    def test_is_meaningful_text_short_mixed_content(self):
        """Test short text with mixed content (letters + punctuation)"""
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("A."))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("B,"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("C!"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("I?"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("a:"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("1;"))

    def test_is_meaningful_text_short_punctuation_only(self):
        """Test short sequences of punctuation (should be filtered for 5 chars or less)"""
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("--"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("..."))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("!!!"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("????"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("-----"))

    def test_is_meaningful_text_longer_punctuation(self):
        """Test longer punctuation sequences (should be filtered for 6+ chars)"""
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("......"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("------"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("!!!!!!"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("???????"))

    def test_is_meaningful_text_words(self):
        """Test that regular words are always kept"""
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("Hello"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("world"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("test123"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("Hello!"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("Hello, world!"))

    def test_is_meaningful_text_whitespace_handling(self):
        """Test that whitespace is properly stripped"""
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("  A  "))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("\tHello\t"))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("\n1\n"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("  '  "))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("\t.\t"))

    def test_is_meaningful_text_more_cases(self):
        """Test more mixed cases"""
        # Exactly 5 characters - punctuation only (should be filtered)
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("'...'"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text(",,,,,"))
        
        # Exactly 5 characters - with alphanumeric (should be kept)
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("A...."))
        self.assertTrue(self.comm_with_pauses._is_meaningful_text("1,,,,"))
        
        # Exactly 6 characters - punctuation only (should be filtered)
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("''''''"))
        self.assertFalse(self.comm_with_pauses._is_meaningful_text("......"))

        self.assertTrue(self.comm_with_pauses._is_meaningful_text(".............你好世界"))

    def test_parse_text_filters_meaningless_chunks(self):
        """Test that parse_text properly filters out meaningless chunks"""
        # Create a CommWithPauses instance with text that contains meaningless chunks
        comm = CommWithPauses(
            text="Hello @BRK# ' @BRK# world @BRK# ... @BRK# A @BRK# ------ @BRK# end",
            voice_name="en-US-GuyNeural",
            break_string=" @BRK#".strip(),
            break_duration=1250,
            output_format_ext="mp3"
        )
        
        parsed = comm.parsed
        
        # Should keep: "Hello", "world", "A", "end"
        # Should filter: "'" (single punctuation), "..." (3 chars punctuation only), "------" (6 chars punctuation only)
        expected_chunks = ["Hello", "world", "A", "end"]
        self.assertEqual(parsed, expected_chunks)

    def test_parse_text_no_break_string(self):
        """Test that parse_text handles text without break strings"""
        comm = CommWithPauses(
            text="This is a test without breaks",
            voice_name="en-US-GuyNeural",
            break_string=" @BRK#".strip(),
            break_duration=1250,
            output_format_ext="mp3"
        )
        
        parsed = comm.parsed
        self.assertEqual(parsed, ["This is a test without breaks"])

    def test_punctuation_only_without_breaks_does_not_call_edge(self):
        comm = CommWithPauses(" ... ", "en-US-GuyNeural", "@BRK#")
        self.assertEqual(comm.parsed, [])
        with patch.object(comm, "generate_audio") as generate:
            self.assertEqual(asyncio.run(comm.get_audio_segment()).raw_data, b"")
        generate.assert_not_called()

    def test_punctuation_only_chapter_is_not_exported(self):
        provider = EdgeTTSProvider(get_edge_config())
        with patch.object(AudioSegment, "export") as export:
            with self.assertRaisesRegex(ValueError, "no meaningful text"):
                provider.text_to_speech("...", "chapter.mp3", AudioTags("t", "a", "b", 1))
        export.assert_not_called()

    def test_duplicate_text_before_last_segment_still_gets_a_pause(self):
        comm = CommWithPauses("same @BRK# other @BRK# same", "en-US-GuyNeural", "@BRK#")
        with (
            patch.object(comm, "generate_audio", side_effect=[b"aa", b"bb", b"aa"]),
            patch.object(comm, "generate_pause", return_value=b"00") as pause,
        ):
            segment = asyncio.run(comm.get_audio_segment())
        self.assertEqual(segment.raw_data, b"aa00bb00aa")
        self.assertEqual(pause.call_count, 2)

    def test_fixed_locale_names_match_supported_voices(self):
        languages = edge_tts_provider.get_edge_tts_supported_language()
        voices = edge_tts_provider.get_edge_tts_supported_voices()
        for locale, old_locale in (("fil-PH", "fil-P"), ("iu-Cans-CA", "iu-Ca"), ("iu-Latn-CA", "iu-La")):
            with self.subTest(locale=locale):
                self.assertIn(locale, languages)
                self.assertNotIn(old_locale, languages)
                self.assertTrue(any(voice.startswith(locale + "-") for voice in voices))

    def test_empty_or_undecodable_audio_is_retried_and_never_published(self):
        valid_audio = AudioSegment.silent(10, frame_rate=24000)
        for payload, decoded, message in (
            (b"", None, "received empty audio stream"),
            (b"invalid", OSError("corrupt MP3"), "Failed to decode EdgeTTS audio chunk"),
            (b"invalid", AudioSegment.empty(), "decoded empty audio"),
        ):
            with self.subTest(message=message):
                async def stream():
                    yield {"type": "audio", "data": payload}

                with (
                    patch.object(edge_tts_provider.edge_tts, "Communicate") as communicate,
                    patch.object(AudioSegment, "from_mp3", side_effect=[decoded] * 2),
                    patch.object(AudioSegment, "export") as export,
                    patch.object(edge_tts_provider, "MAX_RETRIES", 2),
                    patch.object(edge_tts_provider, "sleep") as sleep,
                ):
                    communicate.return_value.stream.side_effect = stream
                    provider = EdgeTTSProvider(get_edge_config())
                    with self.assertRaisesRegex(RuntimeError, message) as error:
                        provider.text_to_speech("Hello.", "chapter.mp3", AudioTags("t", "a", "b", 1))
                    if isinstance(decoded, Exception):
                        self.assertIs(error.exception.__cause__, decoded)

                self.assertEqual(communicate.call_count, 2)
                sleep.assert_called_once_with(1)
                export.assert_not_called()

        async def stream_once():
            yield {"type": "audio", "data": b"mp3"}

        with (
            patch.object(edge_tts_provider.edge_tts, "Communicate") as communicate,
            patch.object(AudioSegment, "from_mp3", side_effect=[OSError("corrupt MP3"), valid_audio]),
            patch.object(AudioSegment, "export") as export,
            patch.object(edge_tts_provider, "sleep"),
            patch.object(edge_tts_provider, "set_audio_tags"),
        ):
            communicate.return_value.stream.side_effect = stream_once
            provider.text_to_speech("Hello.", "chapter.mp3", AudioTags("t", "a", "b", 1))
        self.assertEqual(communicate.call_count, 2)
        export.assert_called_once()


class TestEdgeTtsChunkTimeout(unittest.TestCase):

    def _run(self, get_audio_segment):
        provider = EdgeTTSProvider(get_edge_config())
        with patch.object(edge_tts_provider, "CHUNK_TIMEOUT_SECONDS", 0.05), \
             patch.object(edge_tts_provider, "MAX_RETRIES", 2), \
             patch.object(edge_tts_provider, "sleep", lambda _: None), \
             patch.object(CommWithPauses, "get_audio_segment", get_audio_segment), \
             tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.mp3")
            provider.text_to_speech("Hello world.", out, AudioTags("t", "a", "b", 1))
            return os.path.exists(out)

    def test_stalled_chunk_times_out_and_raises_after_retries(self):
        calls = []

        async def hang(_self):
            calls.append(1)
            await asyncio.sleep(3600)

        with self.assertRaises(asyncio.TimeoutError):
            self._run(hang)
        self.assertEqual(len(calls), 2)

    def test_stalled_chunk_is_retried(self):
        calls = []

        async def hang_once(_self):
            calls.append(1)
            if len(calls) == 1:
                await asyncio.sleep(3600)
            return AudioSegment.silent(100, 24000)

        self.assertTrue(self._run(hang_once))
        self.assertEqual(len(calls), 2)

    def test_cancellation_interrupts_retry_backoff_before_second_attempt(self):
        config = get_edge_config()
        cancel = config._cancel_event = threading.Event()
        waiting = threading.Event()
        wait_for_cancel = cancel.wait
        provider = EdgeTTSProvider(config)

        def backoff(timeout):
            waiting.set()
            # Use a long wait so returning within the test timeout proves cancellation woke it.
            return wait_for_cancel(timeout * 30)

        with (
            patch.object(cancel, "wait", side_effect=backoff) as wait,
            patch.object(edge_tts_provider, "sleep", side_effect=AssertionError("backoff must be interruptible")),
            patch.object(CommWithPauses, "get_audio_segment", side_effect=OSError("network unavailable")) as attempt,
            tempfile.TemporaryDirectory() as tmp,
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            out = os.path.join(tmp, "out.mp3")
            future = executor.submit(provider.text_to_speech, "Hello world.", out, AudioTags("t", "a", "b", 1))
            try:
                self.assertTrue(waiting.wait(timeout=5))
            finally:
                cancel.set()
            with self.assertRaisesRegex(InterruptedError, "Conversion cancelled"):
                future.result(timeout=5)

            wait.assert_called_once_with(1)
            attempt.assert_awaited_once()
            self.assertFalse(os.path.exists(out))

    def test_retry_backoff_is_capped(self):
        provider = EdgeTTSProvider(get_edge_config())
        with (
            patch.object(edge_tts_provider, "MAX_RETRIES", 9),
            patch.object(edge_tts_provider, "sleep") as sleep,
            patch.object(CommWithPauses, "get_audio_segment", side_effect=OSError("offline")) as attempt,
            self.assertRaisesRegex(OSError, "offline"),
        ):
            provider.text_to_speech("Hello.", "chapter.mp3", AudioTags("t", "a", "b", 1))
        self.assertEqual(attempt.await_count, 9)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2, 4, 8, 16, 32, 60, 60])

    def test_interruption_and_validation_errors_are_not_retried(self):
        provider = EdgeTTSProvider(get_edge_config())
        for error in (InterruptedError, asyncio.CancelledError, ValueError):
            with (
                self.subTest(error=error),
                patch.object(edge_tts_provider, "sleep") as sleep,
                patch.object(CommWithPauses, "get_audio_segment", side_effect=error) as attempt,
                self.assertRaises(error),
            ):
                provider.text_to_speech("Hello.", "chapter.mp3", AudioTags("t", "a", "b", 1))
            attempt.assert_awaited_once()
            sleep.assert_not_called()


if __name__ == '__main__':
    unittest.main()
