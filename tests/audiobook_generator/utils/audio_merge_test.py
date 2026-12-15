import io
import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from audiobook_generator.core.audio_packager import probe_audio_duration_ms
from audiobook_generator.utils.utils import merge_audio_segments, save_segment_tmp
from tests.test_utils import wav_tone


class TestAudioMerge(unittest.TestCase):
    def test_empty_segments_leave_existing_output_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output.wav"
            output.write_bytes(b"original")
            with self.assertLogs("audiobook_generator.core.audio_io", level="WARNING"):
                merge_audio_segments([], output, "wav", [], False)
            self.assertEqual(output.read_bytes(), b"original")

    def test_single_segment_preserves_bytes_without_merging(self):
        with tempfile.TemporaryDirectory() as directory:
            for force_decode in (False, True):
                with self.subTest(force_decode=force_decode):
                    output = Path(directory) / "output.wav"
                    segment = wav_tone(800, 440)
                    with patch("audiobook_generator.core.audio_io._merge_containers") as merge:
                        merge_audio_segments([segment], output, "wav", ["one"], force_decode)
                    merge.assert_not_called()
                    self.assertEqual(output.read_bytes(), segment.getvalue())

    def test_invalid_single_response_preserves_existing_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output.mp3"
            original = wav_tone(800, 440).getvalue()
            output.write_bytes(original)
            with self.assertRaisesRegex(ValueError, "No decodable audio"):
                merge_audio_segments([io.BytesIO(b'{"error":"not audio"}')], output, "mp3", ["one"], False)
            self.assertEqual(output.read_bytes(), original)

    def test_save_segment_tmp_sanitizes_long_prefix(self):
        segment = wav_tone(800, 440)
        path = Path(save_segment_tmp(segment, "wav", "/📖" * 150))
        self.addCleanup(path.unlink, missing_ok=True)
        self.assertRegex(path.name, r"^[a-zA-Z0-9_-]+\.wav$")
        self.assertLess(len(path.name), 60)
        self.assertEqual(path.read_bytes(), segment.getvalue())

    def test_merge_preparation_cleans_previous_chunk_when_later_write_fails(self):
        valid = wav_tone(800, 440)
        closed = io.BytesIO()
        closed.close()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output.wav"
            with self.assertRaises(ValueError):
                merge_audio_segments([valid, closed], output, "wav", ["first", "second"], True)
            self.assertEqual(list(Path(directory).iterdir()), [])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
class TestFFmpegAudioMerge(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="audio merge's ")
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def test_wav_merge_retains_all_24000_frames(self):
        segments = [wav_tone(8000, 440), wav_tone(16000, 660)]
        output = self.directory / "output.wav"
        merge_audio_segments(segments, output, "wav", ["first", "second"], False)

        segments[1].seek(0)
        with wave.open(str(output), "rb") as audio, wave.open(segments[1], "rb") as second:
            self.assertEqual(audio.getnframes(), 24000)
            audio.setpos(8000)
            trailing_samples = audio.readframes(16000)
            self.assertTrue(any(trailing_samples))
            self.assertEqual(trailing_samples, second.readframes(16000))

    def test_wav_merge_resamples_incompatible_chunks(self):
        segments = [wav_tone(8000, 440), wav_tone(16000, 660, rate=16000)]
        output = self.directory / "output.wav"
        merge_audio_segments(segments, output, "wav", ["first", "second"], False)

        with wave.open(str(output), "rb") as audio:
            self.assertEqual(audio.getframerate(), 16000)
            self.assertAlmostEqual(audio.getnframes(), 32000, delta=1)
            audio.setpos(16000)
            self.assertTrue(any(audio.readframes(16000)))

    def test_mp3_merge_decodes_and_has_combined_duration(self):
        # Files without Xing headers expose the full, frame-aligned duration.
        chunks = []
        for idx, frequency in enumerate((440, 660), 1):
            source = self.directory / f"source_{idx}.wav"
            source.write_bytes(wav_tone(idx * 24000, frequency, rate=24000).getvalue())
            chunk = source.with_suffix(".mp3")
            subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(source), "-write_xing", "0", str(chunk)],
                capture_output=True, check=True, timeout=30,
            )
            chunks.append(chunk)

        output = self.directory / "output.mp3"
        merge_audio_segments([io.BytesIO(path.read_bytes()) for path in chunks],
                             output, "mp3", ["first", "second"], False)

        subprocess.run(
            ["ffmpeg", "-v", "error", "-xerror", "-i", str(output), "-f", "null", "-"],
            capture_output=True, check=True, timeout=30,
        )
        expected_ms = sum(probe_audio_duration_ms(str(path)) for path in chunks)
        self.assertAlmostEqual(probe_audio_duration_ms(str(output)), expected_ms, delta=1)

    def test_identical_flac_chunks_have_continuous_sample_positions(self):
        source = self.directory / "source.wav"
        source.write_bytes(wav_tone(8000, 440).getvalue())
        chunk = source.with_suffix(".flac")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(source), str(chunk)],
            capture_output=True, check=True, timeout=30,
        )
        output = self.directory / "output.flac"
        merge_audio_segments([io.BytesIO(chunk.read_bytes()) for _ in range(2)],
                             output, "flac", ["first", "second"], False)

        self.assertEqual(probe_audio_duration_ms(str(output)), 2000)
        decoded = subprocess.run(
            ["ffmpeg", "-v", "error", "-xerror", "-i", str(output), "-f", "s16le", "-"],
            capture_output=True, check=True, timeout=30,
        ).stdout
        with wave.open(str(source), "rb") as audio:
            self.assertEqual(decoded, audio.readframes(8000) * 2)

    def test_padded_chunks_retain_combined_decoded_length(self):
        for ext, codec in (("opus", "libopus"), ("ogg", "libopus"), ("webm", "libopus"),
                           ("mp3", "libmp3lame")):
            with self.subTest(ext=ext):
                chunks = []
                for index, frames in enumerate((4848, 6000)):
                    source = wav_tone(frames, 440 + index * 220, rate=48000)
                    path = self.directory / f"source_{index}.{ext}"
                    subprocess.run(
                        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-c:a", codec, str(path)],
                        input=source.getvalue(), capture_output=True, check=True, timeout=30,
                    )
                    chunks.append(io.BytesIO(path.read_bytes()))
                output = self.directory / f"output.{ext}"
                merge_audio_segments(chunks, output, ext, ["first", "second"], False)
                pcm = subprocess.run(
                    ["ffmpeg", "-v", "error", "-xerror", "-i", str(output), "-f", "s16le", "-"],
                    capture_output=True, check=True, timeout=30,
                ).stdout
                self.assertEqual(len(pcm), (4848 + 6000) * 2)

    def test_merges_replace_output_symlink_without_modifying_its_target(self):
        target = self.directory / "outside"
        target.write_bytes(b"original")
        for count, force_decode in ((1, False), (2, False), (2, True)):
            with self.subTest(count=count, force_decode=force_decode):
                output = self.directory / f"output_{count}_{force_decode}.wav"
                output.symlink_to(target)
                merge_audio_segments([wav_tone(800, 440) for _ in range(count)], output,
                                     "wav", ["chunk"] * count, force_decode)
                self.assertFalse(output.is_symlink())
                self.assertEqual(target.read_bytes(), b"original")
                with wave.open(str(output), "rb") as audio:
                    self.assertEqual(audio.getnframes(), count * 800)

    def test_raw_pcm_merge_preserves_samples(self):
        chunks = [b"\x01\x00" * 8, b"\x02\x00" * 16]
        output = self.directory / "output.pcm"
        merge_audio_segments([io.BytesIO(chunk) for chunk in chunks],
                             output, "pcm", ["first", "second"], False)
        self.assertEqual(output.read_bytes(), b"".join(chunks))

    def test_invalid_chunks_raise_with_stderr_and_preserve_existing_output(self):
        output = self.directory / "output.wav"
        output.write_bytes(b"original")

        with self.assertRaisesRegex(RuntimeError, r"(?s)FFmpeg:.*Invalid data"):
            merge_audio_segments([io.BytesIO(b"invalid"), wav_tone(8000, 440)],
                                 output, "wav", ["first", "second"], False)

        self.assertEqual(output.read_bytes(), b"original")
        self.assertEqual(list(self.directory.iterdir()), [output])
