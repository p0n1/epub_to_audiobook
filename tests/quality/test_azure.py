"""Offline Azure regressions for broken chunked responses (#8, #72)."""

import shutil
import subprocess
import unittest
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from requests.exceptions import ChunkedEncodingError

from audiobook_generator.core.audio_io import decode_audio_to_pcm_file
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.tts_providers import azure_tts_provider as azure
from audiobook_generator.utils.pauses import MarkedText
from tests.test_utils import get_azure_config, wav_tone


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
class TestAzureDisconnects(unittest.TestCase):
    frequencies = (440, 660, 880)

    @classmethod
    def setUpClass(cls):
        cls.audio = [
            subprocess.run(
                ["ffmpeg", "-v", "error", "-i", "pipe:0", "-b:a", "48k", "-f", "mp3", "pipe:1"],
                input=wav_tone(4800, frequency, rate=24000).getvalue(),
                capture_output=True, check=True, timeout=15,
            ).stdout
            for frequency in cls.frequencies
        ]

    def setUp(self):
        self.enterContext(patch.dict("os.environ", MS_TTS_REGION="test", MS_TTS_KEY="offline"))
        self.post = self.enterContext(patch.object(azure.requests, "post"))
        self.sleep = self.enterContext(patch.object(azure, "sleep"))
        self.output = Path(self.enterContext(TemporaryDirectory())) / "chapter.mp3"
        self.tags = AudioTags("Contents", "Ada Mar", "Tide Tables", 1)
        self.config = get_azure_config()

    def test_japanese_contents_retries_only_the_interrupted_middle_chunk(self):
        self.config.language = "ja-JP"
        self.config.voice_name = "ja-JP-NanamiNeural"
        entries = [f"第{i}章 & <Book {i}>" for i in range(1, 84)]
        text = MarkedText(["\x08" + entries[0], *entries[1:]])
        self.post.side_effect = [
            Mock(text="token"), Mock(content=self.audio[0]),
            ChunkedEncodingError("Response ended prematurely"),
            Mock(content=self.audio[1]), Mock(content=self.audio[2]),
        ]
        azure.AzureTTSProvider(self.config).text_to_speech(text, str(self.output), self.tags)

        first, failed, retry, last = [call.kwargs["data"] for call in self.post.call_args_list[1:]]
        self.assertEqual(failed, retry)
        self.sleep.assert_called_once()
        chunks = [ElementTree.fromstring(data) for data in (first, retry, last)]
        self.assertEqual([len(chunk.findall(".//{*}break")) for chunk in chunks], [40, 40, 2])
        spoken = [s.strip() for chunk in chunks for s in chunk.itertext() if s.strip()]
        self.assertEqual(spoken, entries)

        pcm = self.output.with_suffix(".pcm")
        decode_audio_to_pcm_file(self.output, pcm)
        samples = memoryview(pcm.read_bytes()).cast("h")
        # Streamed MP3s can retain up to three 576-sample frames of delay and padding per tone.
        self.assertGreaterEqual(len(samples), 3 * 4800)
        self.assertLessEqual(len(samples), 3 * (4800 + 3 * 576))
        for index, frequency in enumerate(self.frequencies):
            center = (2 * index + 1) * len(samples) // 6
            window = samples[center - 960:center + 960]  # Middle 80 ms at 24 kHz.
            cycles = sum(a < 0 <= b for a, b in pairwise(window))
            self.assertAlmostEqual(cycles, frequency * 0.08, delta=2)

    def test_invalid_chunk_length_exhausts_retries_without_replacing_existing_audio(self):
        self.output.write_bytes(self.audio[2])
        text = MarkedText([f"Chapter {i}" for i in range(1, 46)])
        self.post.side_effect = [
            Mock(text="token"), Mock(content=self.audio[0]),
            *(ChunkedEncodingError("InvalidChunkLength") for _ in range(azure.MAX_RETRIES)),
        ]
        with self.assertRaises(ChunkedEncodingError):
            azure.AzureTTSProvider(self.config).text_to_speech(text, str(self.output), self.tags)

        first, *attempts = [call.kwargs["data"] for call in self.post.call_args_list[1:]]
        self.assertNotEqual(first, attempts[0])
        self.assertEqual(attempts, [attempts[0]] * azure.MAX_RETRIES)
        self.assertEqual(self.sleep.call_count, azure.MAX_RETRIES - 1)
        self.assertEqual(self.output.read_bytes(), self.audio[2])
