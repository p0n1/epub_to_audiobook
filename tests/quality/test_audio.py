"""Offline conversions with real encoding, validation and packaging."""

import json
import shutil
import subprocess
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from mutagen.mp3 import MP3

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.audio_io import merge_audio_segments
from audiobook_generator.core.conversion_service import ConversionService
from audiobook_generator.tts_providers.base_tts_provider import (
    BaseTTSProvider,
    CostEstimate,
)
from tests.quality.books import write_book
from tests.test_utils import wav_tone


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
class AudioQualityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_resume_partial_epub_and_package_repaired_chapters(self):
        source, output = self.root / "book.epub", self.root / "book output"
        write_book(source)
        config = GeneralConfig(input_file=str(source), output_folder=str(output), title_mode="auto",
                               newline_mode="double", chapter_start=1, chapter_end=-1, worker_count=1,
                               tts="offline", output_m4b=True)
        calls = []

        def synthesize(text, path, tags):
            calls.append(tags.idx)
            audio = wav_tone(2400 * tags.idx, 440, rate=24000).getvalue()
            if tags.idx == 2 and calls.count(2) == 1:
                audio = audio[:len(audio) // 2]
            Path(path).write_bytes(audio)

        provider = Mock(spec=BaseTTSProvider)
        provider.get_break_string.return_value = " "
        provider.get_cost_estimate.return_value = CostEstimate("free")
        provider.get_output_file_extension.return_value = "wav"
        provider.text_to_speech.side_effect = synthesize
        service = ConversionService(tts_provider_factory=lambda _: provider)

        first = service.convert(config)
        self.assertEqual(first.status, "partial", first.failed_chapters)
        self.assertEqual(first.completed_chapters, [1, 3])
        self.assertFalse(list(output.glob("*.m4b")))
        manifest = output / ".eta_manifest.json"
        partial = json.loads(manifest.read_bytes())
        self.assertFalse(partial["book_ready"])
        chapters = partial["chapters"]
        self.assertEqual(chapters["2"]["status"], "failed")
        self.assertFalse((output / chapters["2"]["filename"]).exists())

        intact = output / chapters["1"]["filename"]
        original = intact.read_bytes()
        # A different but playable WAV of identical size must fail the manifest hash check.
        damaged = output / chapters["3"]["filename"]
        third = damaged.read_bytes()
        damaged.write_bytes(wav_tone(7200, 880, rate=24000).getvalue())
        config.skip_existing = True
        resumed = service.convert(config)
        self.assertEqual(calls, [1, 2, 3, 2, 3])
        self.assertEqual(resumed.skipped_chapters, [1])
        self.assertEqual(intact.read_bytes(), original)
        self.assertEqual(damaged.read_bytes(), third)
        self.assertTrue(resumed.book_ready, resumed.failed_chapters)
        self.assertTrue(json.loads(manifest.read_bytes())["book_ready"])

        probe = subprocess.check_output(["ffprobe", "-v", "error", "-show_chapters", "-of", "json",
                                         resumed.m4b_path], timeout=30)
        timeline = [(c["tags"]["title"], float(c["start_time"]), float(c["end_time"]))
                    for c in json.loads(probe)["chapters"]]
        self.assertEqual(timeline, [("Fog", 0, 0.1), ("Bell", 0.1, 0.3), ("Harbor", 0.3, 0.6)])

    def test_merged_xing_mp3_duration_matches_decoded_audio(self):
        # A stale Xing header can give players the length of just the first segment (#42).
        segments = []
        for seconds in (1, 2):
            path = self.root / f"{seconds}.mp3"
            subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-c:a", "libmp3lame",
                            "-q:a", "4", "-write_xing", "1", str(path)], check=True, timeout=30,
                           input=wav_tone(seconds * 24000, 440, rate=24000).getvalue())
            data = path.read_bytes()
            self.assertIn(b"Xing", data[:512])
            segments.append(BytesIO(data))

        merged = self.root / "merged.mp3"
        merge_audio_segments(segments, merged, "mp3", ["one", "two"])
        pcm = subprocess.check_output(["ffmpeg", "-v", "error", "-xerror", "-i", str(merged),
                                       "-f", "s16le", "-"], timeout=30)
        seconds = len(pcm) / (2 * 24000)
        self.assertEqual(seconds, 3.0)
        # MPEG-2 Layer III has 576 samples per frame. Allow for encoder delay and padding.
        self.assertAlmostEqual(MP3(merged).info.length, seconds, delta=3 * 576 / 24000)
