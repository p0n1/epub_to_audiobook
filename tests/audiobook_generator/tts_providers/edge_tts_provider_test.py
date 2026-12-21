import asyncio
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from pathlib import Path
from unittest.mock import MagicMock, patch

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core import audio_io
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.tts_providers import edge_tts_provider
from audiobook_generator.tts_providers.edge_tts_provider import (
    CommWithPauses,
    EdgeTTSProvider,
)
from audiobook_generator.utils.pauses import MarkedText


def get_edge_config():
    """Helper function to create a basic EdgeTTS config for testing"""
    args = MagicMock(
        input_file='../../../examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub',
        output_folder='output',
        preview=False,
        caption_mode="keep",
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

    def test_literal_marker_reaches_edge_without_extra_pause(self):
        provider = EdgeTTSProvider(get_edge_config())
        text = MarkedText(("Literal @BRK# here", "Next"))
        with patch.object(provider, "_write_chunk", side_effect=InterruptedError) as write:
            with self.assertRaises(InterruptedError):
                provider.text_to_speech(text, "chapter.mp3", AudioTags("t", "a", "b", 1))
        self.assertEqual(write.call_args.args[0].parsed, ["Literal @BRK# here", "Next"])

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
        with patch.object(comm, "generate_audio") as generate, tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "empty.pcm"
            asyncio.run(comm.write_pcm(path))
            self.assertEqual(path.read_bytes(), b"")
        generate.assert_not_called()

    def test_punctuation_only_chapter_is_not_exported(self):
        provider = EdgeTTSProvider(get_edge_config())
        with patch.object(audio_io, "export_pcm_file_to_audio") as export:
            with self.assertRaisesRegex(ValueError, "no meaningful text"):
                provider.text_to_speech("...", "chapter.mp3", AudioTags("t", "a", "b", 1))
        export.assert_not_called()

    def test_duplicate_text_before_last_segment_still_gets_a_pause(self):
        repeated = (
            "The last ferry had already left the pier when we reached the harbor, "
            "and the lights of the village were fading into the mist across the bay."
        )
        middle = (
            "We carried our bags back up the hill and found a small inn where the "
            "owner promised to wake us in time for the first crossing in the morning."
        )
        text = "@BRK#".join([repeated, middle, repeated])
        comm = CommWithPauses(text, "en-US-GuyNeural", "@BRK#", 1250)

        async def generate(text, path, cancel_event):
            path.write_bytes({repeated: b"aa", middle: b"bb"}[text])

        with patch.object(comm, "generate_audio", generate), tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "speech.pcm"
            asyncio.run(comm.write_pcm(path))
            pause = bytes(48 * 1250)
            self.assertEqual(path.read_bytes(), b"aa" + pause + b"bb" + pause + b"aa")

    def test_pause_at_chunk_boundary_but_not_at_length_split(self):
        provider = EdgeTTSProvider(get_edge_config())
        with patch.object(edge_tts_provider, "split_text", side_effect=[["first", "next"], ["..."], ["last"]]):
            chunks = list(provider._split_chunks("first next@BRK#...@BRK#last", "@BRK#", 6))
        self.assertEqual(chunks, [("first", False), ("next", False), ("last", True)])

    def test_fixed_locale_names_match_supported_voices(self):
        languages = edge_tts_provider.get_edge_tts_supported_language()
        voices = edge_tts_provider.get_edge_tts_supported_voices()
        for locale, old_locale in (("fil-PH", "fil-P"), ("iu-Cans-CA", "iu-Ca"), ("iu-Latn-CA", "iu-La")):
            with self.subTest(locale=locale):
                self.assertIn(locale, languages)
                self.assertNotIn(old_locale, languages)
                self.assertTrue(any(voice.startswith(locale + "-") for voice in voices))

    def test_empty_or_undecodable_audio_is_retried_and_never_published(self):
        for payload, decoded, message in (
            (b"", None, "received empty audio stream"),
            (b"invalid", OSError("corrupt MP3"), "Failed to decode EdgeTTS audio chunk"),
            (b"invalid", 0, "decoded empty audio"),
        ):
            with self.subTest(message=message):
                async def stream(payload=payload):
                    yield {"type": "audio", "data": payload}

                with (
                    patch.object(edge_tts_provider.edge_tts, "Communicate") as communicate,
                    patch.object(audio_io, "async_decode_audio_to_pcm_file", side_effect=[decoded] * 2),
                    patch.object(audio_io, "export_pcm_file_to_audio") as export,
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

    def test_partial_attempt_is_rolled_back_before_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "chapter.mp3"
            chunks = {}
            for name, frames, frequency in (("First", 3600, 440), ("Second", 4800, 880)):
                path = Path(tmp) / f"{name}.mp3"
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                f"sine=frequency={frequency}:sample_rate=24000",
                                "-af", f"atrim=end_sample={frames}", str(path)], check=True)
                chunks[name] = path.read_bytes()

            calls = []

            def communicate(text, *args, **kwargs):
                calls.append(text)

                async def stream():
                    payload = b"broken" if len(calls) == 2 else chunks[text]
                    yield {"type": "audio", "data": payload[:25]}
                    yield {"type": "audio", "data": payload[25:]}

                return MagicMock(stream=stream)

            config = get_edge_config()
            config.break_duration = 100
            with (
                patch.object(edge_tts_provider.edge_tts, "Communicate", communicate),
                patch.object(edge_tts_provider, "sleep") as delay,
                patch.object(audio_io, "export_pcm_file_to_audio", wraps=audio_io.export_pcm_file_to_audio) as encode,
                self.assertLogs("audiobook_generator.synthesis", "DEBUG") as logs,
            ):
                EdgeTTSProvider(config).text_to_speech("First @BRK# Second", str(output), AudioTags("t", "a", "b", 1))
            self.assertIn("Edge chunk=1/1 chars=11", str(logs.output))
            self.assertIn("Edge chunks=1 streams=4 paragraphs=2", str(logs.output))
            self.assertIn("FFmpeg encode format=mp3 codec=libmp3lame", str(logs.output))
            self.assertTrue(all(r.chapter_idx == 1 for r in logs.records))
            self.assertEqual(calls, ["First", "Second"] * 2)
            delay.assert_called_once_with(1)
            encode.assert_called_once()
            self.assertEqual(encode.call_args.kwargs["bitrate"], "48k")
            pcm = output.with_suffix(".pcm")
            self.assertEqual(audio_io.decode_audio_to_pcm_file(output, pcm), (3600 + 2400 + 4800) * 2)
            samples = memoryview(pcm.read_bytes()).cast("h")
            self.assertLess(max(map(abs, samples[4100:5500])), 20)
            for part, frequency in ((samples[:3600], 440), (samples[6000:], 880)):
                cycles = sum(a < 0 <= b for a, b in pairwise(part))
                self.assertAlmostEqual(cycles, len(part) * frequency / 24000, delta=2)

    def test_cancelling_decode_reaps_child_and_discards_partial_output(self):
        async def run(path):
            started = asyncio.Event()
            spawn = asyncio.create_subprocess_exec

            async def slow_decoder(*command, **kwargs):
                nonlocal child
                child = await spawn(sys.executable, "-c", "import time; time.sleep(60)", **kwargs)
                Path(command[-1]).write_bytes(b"partial")
                started.set()
                return child

            child = None
            with patch.object(asyncio, "create_subprocess_exec", slow_decoder):
                task = asyncio.create_task(audio_io.async_decode_audio_to_pcm_file("source.mp3", path))
                await asyncio.wait_for(started.wait(), 5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 3)
                self.assertIsNotNone(child.returncode)

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(Path(tmp) / "out.pcm"))
            self.assertEqual(list(Path(tmp).iterdir()), [])


class TestEdgeBatching(unittest.TestCase):
    lines = [f"{i}. Who goes there upon the watch tonight?" for i in range(20)]

    def render(self, parts, duration=1250, language="en-US"):
        config = get_edge_config()
        config.language = language
        config.break_duration = duration

        async def stream():
            yield {"type": "audio", "data": b"fake"}

        async def decode(source, decoded, **kwargs):
            return decoded.write_bytes(b"aa")

        def capture_pcm(source, destination, *args, **kwargs):
            shutil.copyfile(source, destination)

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(edge_tts_provider.edge_tts, "Communicate") as communicate,
            patch.object(audio_io, "async_decode_audio_to_pcm_file", decode),
            patch.object(audio_io, "export_pcm_file_to_audio", capture_pcm),
            patch.object(edge_tts_provider, "set_audio_tags"),
        ):
            communicate.return_value.stream.side_effect = stream
            path = Path(tmp) / "chapter.mp3"
            EdgeTTSProvider(config).text_to_speech(MarkedText(tuple(parts)), str(path), AudioTags("t", "a", "b", 1))
            return [call.args[0] for call in communicate.call_args_list], path.read_bytes()

    def test_zero_pause_uses_one_stream(self):
        parts = self.lines[:10]
        calls, pcm = self.render(parts, 0)
        self.assertEqual(calls, ["\n\n".join(parts)])
        self.assertEqual(pcm, b"aa")

    def test_zero_pause_with_literal_marker_respects_chunk_limit(self):
        for language, limit, x, y in (
            ("en-US", 3000, "x", "y"),
            ("zh-CN", 1800, "甲", "乙"),
            ("ZH-CN", 1800, "甲", "乙"),
        ):
            with self.subTest(language=language):
                half = limit // 2
                first = "@BRK#" + x * (half - 6)
                for parts in ([first, y * half], [first, y, y * (half - 3)]):
                    calls, pcm = self.render(parts, 0, language)
                    self.assertLessEqual(max(map(len, calls)), limit)
                    self.assertEqual("\n\n".join(calls), "\n\n".join(parts))
                    self.assertEqual(pcm, b"aa" * len(calls))

    def test_short_run_threshold_across_chunks(self):
        for left, right, pause in ((2, 1, 500), (1, 2, 500), (2, 2, 500), (1, 1, 1250)):
            with self.subTest(left=left, right=right):
                prose = "p" * (2980 - 100 * left)
                lines = [char * 100 for char in "abcd"[:left + right]]
                calls, pcm = self.render([prose, *lines])
                self.assertEqual(calls, [prose, "\n\n".join(lines[:left]), "\n\n".join(lines[left:])])
                self.assertEqual(pcm, b"aa" + bytes(48 * 1250) + b"aa" + bytes(48 * pause) + b"aa")

    def test_short_paragraph_pauses_stay_capped_across_chunks(self):
        parts = ["x" * 100] * 30
        calls, pcm = self.render(parts, 1250)
        self.assertEqual("\n\n".join(calls), "\n\n".join(parts))
        self.assertLessEqual(max(map(len, calls)), 600)
        pauses = pcm.split(b"aa")[1:-1]
        self.assertEqual(len(pauses), len(calls) - 1)
        self.assertEqual([len(pause) for pause in pauses], [48 * 500] * len(pauses))

    def test_short_lines_keep_separators_and_cap_batch_pauses(self):
        chinese = [f"{i} 关关雎鸠，在河之洲。窈窕淑女，君子好逑。" for i in range(20)]
        for language, parts, budget, duration in (
            ("en-US", self.lines, 600, 1250),
            ("zh-CN", chinese, 240, 200),
        ):
            with self.subTest(language=language):
                calls, pcm = self.render(parts, duration, language)
                self.assertLessEqual(len(calls), 4)
                self.assertTrue(all(len(call) <= budget for call in calls))
                self.assertEqual("\n\n".join(calls), "\n\n".join(parts))
                pause = bytes(48 * min(duration, 500))
                self.assertEqual(pcm, pause.join([b"aa"] * len(calls)))

    def test_prose_and_isolated_headings_keep_full_pauses(self):
        prose = ["A long paragraph. " * 13 for _ in range(3)]
        for headings in ([], ["Chapter I"], ["Chapter I", "Subtitle"]):
            with self.subTest(headings=headings):
                parts = headings + prose
                calls, pcm = self.render(parts)
                self.assertEqual(calls, [part.strip() for part in parts])
                self.assertEqual(pcm, bytes(48 * 1250).join([b"aa"] * len(parts)))

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires ffmpeg")
    def test_batching_reduces_mp3_silence(self):
        # Keep voiced duration constant at 200 ms per line, regardless of batching.
        tone = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / 24000)))
                        for i in range(4800))

        async def generate(text, path, cancel_event):
            path.write_bytes(tone * len(text.split("\n\n")))

        def measure(pcm):
            mp3 = pcm.with_suffix(".mp3")
            audio_io.export_pcm_file_to_audio(pcm, mp3, "mp3", bitrate="48k")
            result = subprocess.run(
                ["ffmpeg", "-nostats", "-i", str(mp3), "-af", "silencedetect=n=-45dB:d=0.1",
                 "-f", "s16le", "-"],
                check=True, capture_output=True,
            )
            seconds = len(result.stdout) / 48000
            silence = sum(map(float, re.findall(rb"silence_duration: ([0-9.]+)", result.stderr)))
            self.assertAlmostEqual(seconds - silence, 4, delta=0.1)
            return seconds, silence, silence / seconds

        with tempfile.TemporaryDirectory() as tmp:
            baseline = Path(tmp) / "baseline.pcm"
            old_streams = len(self.lines)
            baseline.write_bytes(bytes(48 * 1250).join([tone] * old_streams))
            old_seconds, old_silence, old_ratio = measure(baseline)

            pcm = Path(tmp) / "speech.pcm"
            comm = CommWithPauses("@BRK#".join(self.lines), "en-US-GuyNeural", "@BRK#", 1250)
            with patch.object(comm, "generate_audio", side_effect=generate) as synth:
                asyncio.run(comm.write_pcm(pcm))
            streams = synth.await_count
            seconds, silence, ratio = measure(pcm)

        self.assertEqual(old_streams, 20)
        self.assertAlmostEqual(old_silence, 19 * 1.25, delta=0.1)
        self.assertLessEqual(streams, old_streams / 5)
        self.assertLess(seconds, old_seconds / 2)
        self.assertLess(silence, old_silence / 5)
        self.assertLess(ratio, old_ratio / 2)


class TestEdgeTtsChunkTimeout(unittest.TestCase):
    def test_no_audio_retries_are_scoped_to_each_chapter(self):
        barrier = threading.Barrier(2)

        async def fail(*args):
            barrier.wait(timeout=3)
            raise TimeoutError("sk-CANARY private response")

        def chapter(idx):
            provider = EdgeTTSProvider(get_edge_config())
            with self.assertRaises(TimeoutError):
                provider.text_to_speech("Hello world.", "CANARY.mp3", AudioTags("CANARY", "a", "b", idx))
            CommWithPauses("Hello", "en-US-GuyNeural", "@BRK#", 1250)

        with (
            self.assertLogs("audiobook_generator.synthesis", "DEBUG") as logs,
            patch.object(edge_tts_provider, "MAX_RETRIES", 2),
            patch.object(edge_tts_provider, "sleep") as delay,
            patch.object(CommWithPauses, "write_pcm", fail),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            list(pool.map(chapter, [2, 3]))
        self.assertEqual(delay.call_count, 2)
        self.assertTrue(all(r.synthesis_event is True and not r.exc_info for r in logs.records))
        self.assertNotIn("CANARY", str(logs.output))
        self.assertNotIn("Hello world.", str(logs.output))
        for idx in (2, 3):
            messages = [r.message for r in logs.records if r.chapter_idx == idx]
            self.assertIn("Edge chunk=1/1 chars=12", messages)
            self.assertIn("Edge chunk=1/1 retry=1/1 wait=1s code=timeout", messages)
        self.assertEqual(sum(r.chapter_idx is None for r in logs.records), 2)

    def test_no_audio_received_is_not_retried(self):
        from edge_tts.exceptions import NoAudioReceived

        async def fail(*args):
            raise NoAudioReceived("no audio")

        provider = EdgeTTSProvider(get_edge_config())
        with patch.object(edge_tts_provider, "MAX_RETRIES", 6), patch.object(edge_tts_provider, "sleep") as delay, \
             patch.object(CommWithPauses, "write_pcm", fail), tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(NoAudioReceived):
                provider.text_to_speech("Hello world.", os.path.join(tmp, "out.mp3"), AudioTags("t", "a", "b", 1))
        self.assertEqual(delay.call_count, 0)

    def test_retry_log_never_includes_provider_error_or_text(self):
        async def fail(*args):
            raise TimeoutError("private payload and credentials")

        with self.assertLogs("audiobook_generator.synthesis", "DEBUG") as logs, self.assertRaises(TimeoutError):
            self._run(fail)
        output = " ".join(logs.output)
        self.assertNotIn("private payload", output)
        self.assertNotIn("Hello world.", output)
        self.assertIn("timeout", output)
        self.assertIn("retry=1/1 wait=1s", output)

    def _run(self, write_pcm):
        provider = EdgeTTSProvider(get_edge_config())
        with patch.object(edge_tts_provider, "CHUNK_TIMEOUT_SECONDS", 0.05), \
             patch.object(edge_tts_provider, "MAX_RETRIES", 2), \
             patch.object(edge_tts_provider, "sleep", lambda _: None), \
             patch.object(CommWithPauses, "write_pcm", write_pcm), \
             tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.mp3")
            provider.text_to_speech("Hello world.", out, AudioTags("t", "a", "b", 1))
            return os.path.exists(out)

    def test_stalled_chunk_times_out_and_raises_after_retries(self):
        calls = []

        async def hang(_self, path, cancel_event):
            calls.append(1)
            await asyncio.sleep(3600)

        with self.assertRaises(asyncio.TimeoutError):
            self._run(hang)
        self.assertEqual(len(calls), 2)

    def test_stalled_chunk_is_retried(self):
        calls = []

        async def hang_once(_self, path, cancel_event):
            calls.append(1)
            if len(calls) == 1:
                await asyncio.sleep(3600)
            path.write_bytes(bytes(4800))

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
            patch.object(CommWithPauses, "write_pcm", side_effect=OSError("network unavailable")) as attempt,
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
            patch.object(CommWithPauses, "write_pcm", side_effect=OSError("offline")) as attempt,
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
                patch.object(CommWithPauses, "write_pcm", side_effect=error) as attempt,
                self.assertRaises(error),
            ):
                provider.text_to_speech("Hello.", "chapter.mp3", AudioTags("t", "a", "b", 1))
            attempt.assert_awaited_once()
            sleep.assert_not_called()


if __name__ == '__main__':
    unittest.main()
