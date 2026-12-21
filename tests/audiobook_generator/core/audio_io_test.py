import ast
import io
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from audiobook_generator.core import audio_io, audio_tools
from tests.test_utils import wav_tone


class TestAudioIO(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output = self.root / "audio.wav"

    def test_no_pydub_imports(self):
        root = Path(__file__).resolve().parents[3]
        violations = []
        for directory in ("audiobook_generator", "tests"):
            for path in (root / directory).rglob("*.py"):
                tree = ast.parse(path.read_bytes(), filename=str(path))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        modules = [alias.name for alias in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        modules = [node.module or ""]
                    else:
                        continue
                    if any(module.split(".")[0] == "pydub" for module in modules):
                        violations.append(f"{path}:{node.lineno}")
        self.assertEqual(violations, [])

    def test_timeout_and_pre_cancel(self):
        command = [sys.executable, "-c", "import time; time.sleep(60)"]
        with self.assertRaises(subprocess.TimeoutExpired):
            audio_io.run_ffmpeg(command, timeout=0.05)
        cancel = Event()
        cancel.set()
        with patch.object(subprocess, "Popen") as spawn, self.assertRaises(InterruptedError):
            audio_io.probe_audio_stream("missing", cancel)
        spawn.assert_not_called()

    @unittest.skipUnless(shutil.which("ffprobe"), "requires ffprobe")
    def test_real_ffprobe_is_available(self):
        self.assertTrue(audio_tools.available("ffprobe"))

    @unittest.skipUnless(shutil.which("ffprobe"), "requires ffprobe")
    def test_old_ffprobe_packet_side_data_fallback_and_decode_merge(self):
        real_ffprobe = shutil.which("ffprobe")
        wrapper = self.root / "ffprobe"
        wrapper.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            f"real = {real_ffprobe!r}\n"
            "if any('packet_side_data' in arg for arg in sys.argv[1:]):\n"
            "    sys.stderr.write(\"No match for section 'packet_side_data'\\n\")\n"
            "    sys.stderr.write(\"Failed to set value ... for option 'show_entries': Invalid argument\\n\")\n"
            "    raise SystemExit(1)\n"
            "os.execv(real, [real, *sys.argv[1:]])\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        first = self.root / "first.wav"
        second = self.root / "second.wav"
        first.write_bytes(wav_tone(8000, 440).getvalue())
        second.write_bytes(wav_tone(8000, 660).getvalue())
        with patch.dict(os.environ, PATH=f"{self.root}{os.pathsep}{os.environ['PATH']}"):
            self.assertTrue(audio_tools.available("ffprobe"))
            stream = audio_io.probe_audio_stream(first)
            self.assertTrue(stream["skip_samples"])
            output = self.root / "merged.wav"
            audio_io.merge_audio_segments(
                [io.BytesIO(first.read_bytes()), io.BytesIO(second.read_bytes())],
                output, "wav", force_decode_merge=False,
            )
        audio_io.validate_playable_audio(output)

    @unittest.skipUnless(shutil.which("ffprobe"), "requires ffprobe")
    def test_broken_ffprobe_is_unavailable(self):
        wrapper = self.root / "ffprobe"
        wrapper.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "if '-show_data_hash' in sys.argv:\n"
            "    raise SystemExit(1)\n"
            "print('{}')\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        config = SimpleNamespace(preview=False, output_m4b=True, tts="azure")
        job = SimpleNamespace(
            config=config, standalone=False, indices=[1], skips=set(),
            expected={"1": {"filename": "chapter.wav"}}, ffmpeg_available=True,
            cancel_event=Event(),
        )
        with patch.dict(os.environ, PATH=f"{self.root}{os.pathsep}{os.environ['PATH']}"):
            self.assertFalse(audio_tools.available("ffprobe"))
            with self.assertRaises(audio_tools.AudioToolsUnavailable):
                audio_tools.require_tools(job, [])

    def test_interrupted_copy_never_retries_decode(self):
        stream = {"codec_name": "pcm_s16le", "skip_samples": False, "duration_ms": 100}
        self.output.write_bytes(b"old")
        with (
            patch.object(audio_io, "probe_audio_stream", return_value=stream),
            patch.object(audio_io, "run_ffmpeg", side_effect=InterruptedError) as run,
            patch.object(audio_io, "decode_chapters") as decode,
            self.assertRaises(InterruptedError),
        ):
            audio_io.merge_audio_segments([io.BytesIO(b"chunk")] * 2, self.output, "wav", ["a", "b"])
        run.assert_called_once()
        decode.assert_not_called()
        self.assertEqual(self.output.read_bytes(), b"old")
        self.assertEqual(list(self.root.iterdir()), [self.output])

    def test_truncated_tones_never_replace_existing_output(self):
        source = self.root / "tone.wav"
        source.write_bytes(wav_tone(40000, 440).getvalue())
        flac = source.with_suffix(".flac")
        audio_io.transcode_audio_file(source, flac, "flac")
        for path in (source, flac):
            with self.subTest(format=path.suffix):
                audio_io.validate_playable_audio(path)
                original = path.read_bytes()
                short = original[:len(original) * 2 // 3]
                with self.assertRaises(ValueError):
                    audio_io.merge_audio_segments([io.BytesIO(short)], path, path.suffix[1:], ["one"])
                self.assertEqual(path.read_bytes(), original)

    def test_truncation_on_packet_boundary_still_breaks_declared_length(self):
        self.output.write_bytes(wav_tone(40000, 440).getvalue())
        flac = self.output.with_suffix(".flac")
        audio_io.transcode_audio_file(self.output, flac, "flac")
        for path in (self.output, flac):
            with self.subTest(format=path.suffix):
                positions = subprocess.check_output([
                    "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                    "packet=pos", "-of", "csv=p=0", str(path),
                ], timeout=30)
                original = path.read_bytes()
                damaged = original[:int(positions.splitlines()[-3])]
                with self.assertRaises((ValueError, RuntimeError)):
                    audio_io.merge_audio_segments([io.BytesIO(original), io.BytesIO(damaged)],
                                                  path, path.suffix[1:], ["a", "b"])
                self.assertEqual(path.read_bytes(), original)
                path.write_bytes(damaged)
                with self.assertRaises(ValueError):
                    audio_io.validate_playable_audio(path)

    def test_opus_missing_final_ogg_page_never_replaces_output(self):
        self.output.write_bytes(wav_tone(40000, 440).getvalue())
        path = self.output.with_suffix(".opus")
        audio_io.transcode_audio_file(self.output, path, "opus")
        original = path.read_bytes()
        end = original.rindex(b"OggS")
        self.assertTrue(original[end + 5] & 4)
        for fmt, count in (("opus", 1), ("ogg", 2)):
            with self.subTest(fmt=fmt):
                ids = list(range(count))
                audio_io.merge_audio_segments([io.BytesIO(original)] * count, path, fmt, ids)
                published = path.read_bytes()
                chunks = [io.BytesIO(original)] * (count - 1) + [io.BytesIO(original[:end])]
                with self.assertRaises(ValueError):
                    audio_io.merge_audio_segments(chunks, path, fmt, ids)
                self.assertEqual(path.read_bytes(), published)

    def test_flac_merge_checks_both_bounds_of_declared_samples(self):
        path = self.output.with_suffix(".flac")

        def chunk(rate):
            self.output.write_bytes(wav_tone(8001, 440, rate).getvalue())
            audio_io.transcode_audio_file(self.output, path, "flac")
            return path.read_bytes()

        original = chunk(8000)
        for rate, delta in ((8000, 1), (11025, 2)):
            other = chunk(rate)
            audio_io.merge_audio_segments([io.BytesIO(original), io.BytesIO(other)], path, "flac", [1, 2])
            published = path.read_bytes()
            for declared in (8001 - delta, 8001 + delta):
                with self.subTest(rate=rate, declared=declared):
                    # Change only the low 32 bits of the STREAMINFO sample count.
                    damaged = original[:22] + declared.to_bytes(4, "big") + original[26:]
                    with self.assertRaisesRegex(ValueError, "FLAC"):
                        audio_io.merge_audio_segments([io.BytesIO(damaged), io.BytesIO(other)],
                                                      path, "flac", [1, 2])
                    self.assertEqual(path.read_bytes(), published)

    def test_flac_last_frame_checksum_is_checked_before_merge_and_publication(self):
        self.output.write_bytes(wav_tone(40000, 440).getvalue())
        path = self.output.with_suffix(".flac")
        audio_io.transcode_audio_file(self.output, path, "flac")
        original = path.read_bytes()
        damaged = original[:-1] + bytes([original[-1] ^ 1])
        for count in (1, 2):
            with self.subTest(count=count):
                with self.assertRaises((ValueError, RuntimeError)):
                    audio_io.merge_audio_segments([io.BytesIO(damaged)] * count, path, "flac", list(range(count)))
                self.assertEqual(path.read_bytes(), original)

    def test_full_validation_timeout_and_cancellation(self):
        self.output.write_bytes(wav_tone(40000, 440).getvalue())
        with self.assertRaises(subprocess.TimeoutExpired):
            audio_io.validate_playable_audio(self.output, timeout=0)
        cancel = Event()
        cancel.set()
        with patch.object(subprocess, "Popen") as spawn, self.assertRaises(InterruptedError):
            audio_io.validate_playable_audio(self.output, cancel)
        spawn.assert_not_called()

    def test_amr_requires_a_decodable_frame(self):
        path = self.output.with_suffix(".amr")
        header = b"#!AMR-WB\n"
        for payload in (b'{"error":"not audio"}', header):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                path.write_bytes(payload)
                audio_io.validate_playable_audio(path)
        # AMR-WB mode 0, good quality, 132 speech bits padded to 17 bytes.
        path.write_bytes(header + b"\x04" + bytes(17))
        audio_io.validate_playable_audio(path)

    def test_headerless_formats_are_never_decoded(self):
        for fmt in ("alaw", "mulaw", "g722", "pcm", "silk"):
            with self.subTest(fmt=fmt), patch.object(subprocess, "Popen") as spawn:
                audio_io.merge_audio_segments([io.BytesIO(b"ab"), io.BytesIO(b"cd")], self.output,
                                              fmt, ["a", "b"], force_decode_merge=True)
                self.assertEqual(self.output.read_bytes(), b"abcd")
                spawn.assert_not_called()
        for fmt, data in (("pcm", b"x"), ("silk", b""), ("alaw", b"")):
            with self.subTest(fmt=fmt), self.assertRaises(ValueError):
                audio_io.merge_audio_segments([io.BytesIO(b"ab"), io.BytesIO(data)], self.output, fmt, ["a", "b"])
            self.assertEqual(self.output.read_bytes(), b"abcd")

    def test_invalid_pcm_width_alignment_and_formats_are_rejected(self):
        pcm = self.root / "source.pcm"
        pcm.write_bytes(b"ab")
        with patch.object(subprocess, "Popen") as spawn:
            for options in ({"sample_width": 1}, {"channels": 2}):
                with self.assertRaises(ValueError):
                    audio_io.export_pcm_file_to_audio(pcm, self.output, "wav", **options)
            for fmt in ("../wav", "mp3/other", "", "unknown"):
                with self.subTest(fmt=fmt), self.assertRaises(ValueError):
                    audio_io.transcode_audio_file(pcm, self.output, fmt)
            spawn.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_invalid_decoded_pcm_preserves_destination(self):
        self.output.write_bytes(b"previous")
        for payload, error in ((b"", RuntimeError), (b"ab", ValueError)):
            def decode(command, cancel_event, payload=payload):
                Path(command[-1]).write_bytes(payload)

            with patch.object(audio_io, "run_ffmpeg", decode), self.assertRaises(error):
                audio_io.decode_audio_to_pcm_file("source.mp3", self.output, channels=2)
            self.assertEqual(self.output.read_bytes(), b"previous")

    def test_m4a_merge_trims_partial_aac_packets(self):
        source = self.root / "source.pcm"
        source.write_bytes(bytes(4800 * 2))
        path = self.root / "chunk.m4a"
        audio_io.export_pcm_file_to_audio(source, path, "m4a", sample_rate=48000)
        output = self.root / "book.m4a"
        audio_io.merge_audio_segments([io.BytesIO(path.read_bytes())] * 3, output, "m4a", ["a", "b", "c"])
        self.assertEqual(audio_io.probe_audio_stream(output)["duration_ms"], 300)

    def test_forced_decode_preserves_24_bit_flac(self):
        samples = bytes(range(240)) * 20
        chunk = self.root / "chunk.flac"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "s24le", "-ar", "24000", "-ac", "1",
                        "-i", "-", str(chunk)], input=samples, check=True, timeout=30)
        output = self.root / "book.flac"
        with self.assertLogs("audiobook_generator.synthesis", "DEBUG") as logs:
            audio_io.merge_audio_segments([io.BytesIO(chunk.read_bytes())] * 2, output, "flac", ["CANARY", "b"], True)
        self.assertIn("FFmpeg encode format=flac codec=flac", str(logs.output))
        self.assertIn("Merged chunks=2 format=flac elapsed=", str(logs.output))
        self.assertNotIn("CANARY", str(logs.output))
        self.assertNotIn(str(output), str(logs.output))
        decoded = subprocess.run(["ffmpeg", "-v", "error", "-i", str(output), "-f", "s24le", "-"],
                                 capture_output=True, check=True, timeout=30)
        self.assertEqual(decoded.stdout, samples * 2)

    def test_pcm_export_and_transcode_replace_symlinks(self):
        source = self.root / "source.pcm"
        source.write_bytes(b"\x01\x00" * 2400)
        self.output.symlink_to(source)
        audio_io.export_pcm_file_to_audio(source, self.output, "wav")
        self.assertFalse(self.output.is_symlink())
        self.assertEqual(source.read_bytes(), b"\x01\x00" * 2400)
        stream = audio_io.probe_audio_stream(self.output)
        self.assertEqual(stream["codec_name"], "pcm_s16le")
        self.assertEqual(stream["duration_ms"], 100)
        target = self.root / "out.flac"
        target.symlink_to(source)
        audio_io.transcode_audio_file(self.output, target, "flac")
        self.assertFalse(target.is_symlink())
        decoded = self.root / "decoded.pcm"
        self.assertEqual(audio_io.decode_audio_to_pcm_file(target, decoded), 4800)
        self.assertEqual(decoded.read_bytes(), source.read_bytes())
