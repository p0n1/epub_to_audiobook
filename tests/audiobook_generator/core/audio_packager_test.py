import base64
import json
import os
import shutil
import subprocess
import sys
import unittest
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Timer
from unittest.mock import patch

from mutagen.mp4 import MP4, MP4Cover

from audiobook_generator import cli
from audiobook_generator.core import audio_io
from audiobook_generator.core.audio_packager import (
    _check_m4b_size,
    build_concat_list,
    build_ffmetadata,
    escape_ffmetadata,
    package_m4b,
    probe_audio_duration_ms,
)

# One red RGB pixel in a PNG container.
PNG_COVER = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


class TestAudioPackager(unittest.TestCase):
    @patch("audiobook_generator.core.audio_io._run")
    def test_probe_timeout_is_bounded(self, run):
        run.side_effect = subprocess.TimeoutExpired("ffprobe", 60)
        with self.assertRaises(subprocess.TimeoutExpired):
            probe_audio_duration_ms("chapter.wav")
        self.assertEqual(run.call_args.args[2], 60)

    def test_stream_refreshes_timeout_for_each_chapter_and_encoder(self):
        with (
            patch.object(audio_io, "monotonic", side_effect=[0, 3000, 6000]),
            patch.object(audio_io, "_process") as process,
            patch.object(audio_io, "ThreadPoolExecutor") as pool,
            patch.object(audio_io, "_wait") as wait,
        ):
            process.return_value.__enter__.return_value = (process, None)
            transfer = pool.return_value.__enter__.return_value.submit.return_value
            transfer.done.return_value = True
            transfer.result.return_value = 2
            sources = [("one.wav", 0), ("two.wav", 0)]
            audio_io.stream_decode_to_aac(sources, "out.mp4", 22050, 1, "64k", None)
            self.assertEqual(
                [call.args[4] for call in wait.call_args_list],
                [start + audio_io.FFMPEG_TIMEOUT for start in (0, 3000, 6000)],
            )

    def test_captures_more_stderr_than_a_pipe_can_hold(self):
        cancel = Event()
        timeout = Timer(5, cancel.set)
        timeout.start()
        self.addCleanup(timeout.join)
        self.addCleanup(timeout.cancel)
        command = [sys.executable, "-c", "import sys; sys.stderr.write('x' * 262144); sys.exit(7)"]

        with self.assertRaises(subprocess.CalledProcessError) as raised:
            audio_io.run_ffmpeg(command, cancel)

        self.assertEqual(raised.exception.returncode, 7)
        self.assertEqual(raised.exception.stderr, "x" * 262144)

    def test_cli_bitrate_is_normalized_and_bounded(self):
        argv = ["convert", "input.epub", "output"]
        with patch.object(sys, "argv", argv):
            self.assertEqual(cli.handle_args().m4b_bitrate, "64k")
        for value, expected in (("32", "32k"), ("320k", "320k"), ("96K", "96k")):
            with patch.object(sys, "argv", argv + ["--m4b_bitrate", value]):
                self.assertEqual(cli.handle_args().m4b_bitrate, expected)
        for value in ("31k", "321", "0", "64k -i attack", "1M"):
            with (
                self.subTest(value=value),
                patch.object(sys, "argv", argv + ["--m4b_bitrate", value]),
                patch("sys.stderr"),
                self.assertRaises(SystemExit) as raised,
            ):
                cli.handle_args()
            self.assertEqual(raised.exception.code, 2)

    def test_escape_ffmetadata(self):
        self.assertEqual(
            escape_ffmetadata("A=B; C#D\\E\r\nF\rG\nH"),
            r"A\=B\; C\#D\\E" + "\\\nF\\\nG\\\nH",
        )

    def test_build_ffmetadata(self):
        self.assertEqual(
            build_ffmetadata([("First#", 300), ("Part=Two\nEnd", 500)], "Book;", "Author\\"),
            ";FFMETADATA1\ntitle=Book\\;\nartist=Author\\\\\nalbum=Book\\;\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=300\ntitle=First\\#\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=300\nEND=800\ntitle=Part\\=Two\\\nEnd\n",
        )

    def test_build_concat_list(self):
        root = Path.cwd().as_posix().replace("'", "'\\''")
        self.assertEqual(
            build_concat_list(["first chapter.mp3", "author's second chapter.mp3"]),
            f"file '{root}/first chapter.mp3'\nfile '{root}/author'\\''s second chapter.mp3'\n",
        )

    def test_concat_list_rejects_line_breaks(self):
        with self.assertRaisesRegex(ValueError, "line break"):
            build_concat_list(["chapter\nname.mp3"])

    def test_package_requires_chapters(self):
        with self.assertRaises(ValueError):
            package_m4b([], "book.m4b", "Book", "Author")

    def test_m4b_box_sizes_allow_extended_length_and_reject_invalid_bounds(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "book.m4b"
            prefix = (8).to_bytes(4, "big") + b"free"
            extended = (1).to_bytes(4, "big") + b"mdat"
            media = extended + (20).to_bytes(8, "big") + b"data"
            path.write_bytes(prefix + media)
            _check_m4b_size(path)
            for data in (prefix, bytes(4) + b"mdat", extended + (8).to_bytes(8, "big"), media[:-1], media + b"x"):
                with self.subTest(data=data), self.assertRaises(ValueError):
                    path.write_bytes(data)
                    _check_m4b_size(path)

    def test_package_requires_chapter_files(self):
        with TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.mp3"
            with self.assertRaises(FileNotFoundError) as raised:
                package_m4b([(1, "Chapter", str(missing))], "book.m4b", "Book", "Author")
            self.assertIn(str(missing), str(raised.exception))

    def _package_with_test_processes(self, encoder, decoder, *, cancel=False, timeout=5):
        event = Event()
        processes = []
        popen = subprocess.Popen

        def launch(command, **kwargs):
            script = encoder if "pipe:0" in command else decoder
            process = popen([sys.executable, "-c", script], **kwargs)
            processes.append(process)
            if cancel and len(processes) == 2:
                timer = Timer(0.2, event.set)
                timer.start()
                self.addCleanup(timer.join)
            return process

        with TemporaryDirectory() as directory:
            source = Path(directory) / "chapter.wav"
            source.touch()
            output = Path(directory) / "book.m4b"
            output.write_bytes(b"previous")
            stream = {"sample_rate": 44100, "channels": 2, "codec_name": "pcm_s16le"}
            with (
                patch.object(audio_io, "probe_audio_stream", return_value=stream),
                patch.object(audio_io, "FFMPEG_TIMEOUT", timeout),
                patch.object(subprocess, "Popen", side_effect=launch),
            ):
                try:
                    return package_m4b([(1, "One", source)], output, "Book", "Author", cancel_event=event)
                finally:
                    self.assertEqual(len(processes), 2)
                    for process in processes:
                        self.assertIsNotNone(process.returncode)
                    self.assertTrue(processes[0].stdin.closed)
                    self.assertTrue(processes[1].stdout.closed)
                    self.assertEqual(output.read_bytes(), b"previous")
                    self.assertEqual(set(Path(directory).iterdir()), {source, output})

    def test_stream_failure_reports_stderr_and_reaps_both_children(self):
        stall = "import time; time.sleep(10)"
        fail = "import sys; sys.stderr.write('No space left on device'); sys.exit(7)"
        flood = "import sys; sys.stdout.buffer.write(bytes(2**22))"
        for encoder, decoder in ((fail, flood), (stall, fail), ("import sys; sys.stdin.read(); " + fail, flood)):
            with (
                self.subTest(encoder=encoder),
                self.assertLogs("audiobook_generator.core.audio_packager", "ERROR"),
                self.assertRaises(subprocess.CalledProcessError) as raised,
            ):
                self._package_with_test_processes(encoder, decoder)
            self.assertEqual(raised.exception.returncode, 7)
            self.assertEqual(raised.exception.stderr, "No space left on device")

    def test_stream_rejects_empty_and_incomplete_chapters(self):
        for size, error in ((0, RuntimeError), (65538, ValueError)):
            with self.subTest(size=size), self.assertRaisesRegex(error, "PCM"):
                self._package_with_test_processes(
                    "import sys; sys.stdin.buffer.read()", f"import sys; sys.stdout.buffer.write(bytes({size}))",
                )

    def test_stream_cancellation_and_timeout_interrupt_blocked_pipes(self):
        stall = "import time; time.sleep(10)"
        for decoder in (stall, "import sys; sys.stdout.buffer.write(bytes(2**22))"):
            with self.subTest(decoder=decoder):
                self.assertIsNone(self._package_with_test_processes(stall, decoder, cancel=True))
        with self.assertRaises(subprocess.TimeoutExpired):
            self._package_with_test_processes(stall, stall, timeout=0.2)

    def test_cancellation_terminates_ffmpeg_and_discards_staged_audiobook(self):
        cancel = Event()
        with TemporaryDirectory() as directory:
            source = Path(directory) / "chapter.mp3"
            source.touch()
            output = Path(directory) / "Book.m4b"
            output.write_bytes(b"existing audiobook")
            previous_paths = set(Path(directory).iterdir())
            packager = "audiobook_generator.core.audio_io"
            with (
                patch(f"{packager}.probe_audio_stream", return_value={"sample_rate": 44100, "channels": 1}),
                patch(f"{packager}.stream_decode_to_aac", return_value=[13230]),
                patch(f"{packager}.subprocess.Popen") as popen,
            ):
                process = popen.return_value.__enter__.return_value
                process.poll.return_value = None

                def finish_waiting(timeout):
                    if not cancel.is_set():
                        staged_output = Path(popen.call_args.args[0][-1])
                        staged_output.write_bytes(b"partial audiobook")
                        cancel.set()
                        raise subprocess.TimeoutExpired("ffmpeg", timeout)
                    return -15

                process.wait.side_effect = finish_waiting
                result = package_m4b([(1, "Chapter", str(source))], str(output), "Book", "Author",
                                     cancel_event=cancel)

                process.terminate.assert_called_once_with()
                process.wait.assert_called_with(timeout=1)
            self.assertIsNone(result)
            self.assertEqual(output.read_bytes(), b"existing audiobook")
            self.assertEqual(set(Path(directory).iterdir()), previous_paths)

    def test_cancellation_after_ffmpeg_finishes_prevents_publication(self):
        cancel = Event()
        with TemporaryDirectory() as directory:
            source = Path(directory) / "chapter.mp3"
            source.touch()
            output = Path(directory) / "Book.m4b"
            output.write_bytes(b"existing audiobook")
            previous_paths = set(Path(directory).iterdir())

            def finish(command, cancel_event):
                Path(command[-1]).write_bytes(b"replacement audiobook")
                cancel_event.set()
                return True

            packager = "audiobook_generator.core.audio_io"
            with (
                patch(f"{packager}.probe_audio_stream", return_value={"sample_rate": 44100, "channels": 1}),
                patch(f"{packager}.stream_decode_to_aac", return_value=[13230]),
                patch(f"{packager}.run_ffmpeg", side_effect=finish),
            ):
                result = package_m4b([(1, "Chapter", str(source))], str(output), "Book", "Author",
                                     cancel_event=cancel)

            self.assertIsNone(result)
            self.assertEqual(output.read_bytes(), b"existing audiobook")
            self.assertEqual(set(Path(directory).iterdir()), previous_paths)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
class TestAudioPackagerRoundTrip(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="audiobook test '")
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.output = self.directory / "Book.m4b"
        self.chapters = []
        for idx, title, duration in [(1, "First #1; Café\\", 300), (2, "Second=2\\Final\nEnd", 500)]:
            path = self.directory / f"chapter {idx}.mp3"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            f"anullsrc=r=44100:cl=mono:d={duration / 1000}", str(path)], check=True)
            self.chapters.append((idx, title, str(path)))

    def test_round_trip_chapters_metadata_and_cover(self):
        cover = self.directory / "cover.PNG"
        cover.write_bytes(PNG_COVER)
        title = "A #Book; Café\\"
        author = "An=Author\\Name\nJr.\\"

        with self.assertLogs("audiobook_generator.synthesis", "INFO") as logs:
            result = package_m4b(self.chapters[::-1], str(self.output), title, author, str(cover))
        self.assertIn("FFmpeg packaging M4B chapters=2", str(logs.output))
        self.assertIn("M4B packaged chapters=2 elapsed=", str(logs.output))
        self.assertNotIn("Café", str(logs.output))
        self.assertNotIn(str(self.directory), str(logs.output))
        self.assertTrue(all(r.chapter_idx is None for r in logs.records))

        self.assertEqual(result, str(self.output))
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_chapters", "-show_streams", "-of", "json", result],
            check=True, capture_output=True, text=True,
        )
        info = json.loads(probe.stdout)
        chapters = info["chapters"]
        self.assertEqual(len(chapters), len(self.chapters))
        start_ms = 0
        for chapter, (_, expected_title, _) in zip(chapters, self.chapters, strict=True):
            duration_ms = 300 if start_ms == 0 else 500
            time_base = Fraction(chapter["time_base"])
            self.assertEqual(chapter["tags"]["title"], expected_title)
            self.assertEqual(int(chapter["start"]) * time_base * 1000, start_ms)
            self.assertGreater(int(chapter["end"]), int(chapter["start"]))
            start_ms += duration_ms
            self.assertEqual(int(chapter["end"]) * time_base * 1000, start_ms)

        audio, = [stream for stream in info["streams"] if stream["codec_type"] == "audio"]
        self.assertEqual(audio["codec_name"], "aac")
        attached_cover, = [stream for stream in info["streams"] if stream["disposition"]["attached_pic"]]
        self.assertEqual(attached_cover["codec_name"], "png")
        tags = MP4(result).tags
        self.assertEqual(tags["\xa9nam"], [title])
        self.assertEqual(tags["\xa9ART"], [author])
        self.assertEqual(tags["\xa9alb"], [title])
        embedded, = tags["covr"]
        self.assertEqual(embedded.imageformat, MP4Cover.FORMAT_PNG)
        self.assertEqual(bytes(embedded), PNG_COVER)

    def test_packaging_never_stages_pcm(self):
        popen = subprocess.Popen

        def observe(command, **kwargs):
            self.assertEqual(list(self.directory.rglob("*.pcm")), [])
            return popen(command, **kwargs)

        with patch.object(subprocess, "Popen", side_effect=observe) as launches:
            package_m4b(self.chapters, self.output, "Book", "Author")
        commands = [call.args[0] for call in launches.call_args_list]
        self.assertEqual(sum("pipe:1" in cmd for cmd in commands), len(self.chapters))
        self.assertEqual(sum("pipe:0" in cmd for cmd in commands), 1)
        remux, = [cmd for cmd in commands if "ffmetadata" in cmd]
        self.assertEqual(remux[remux.index("-c:a") + 1], "copy")

    def test_round_trip_with_no_usable_cover(self):
        svg = self.directory / "cover.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
        for cover in (None, str(svg), str(self.directory / "missing.jpg")):
            with self.subTest(cover=cover):
                result = package_m4b(self.chapters, str(self.output), "Book", "Author", cover)
                tags = MP4(result).tags
                self.assertEqual(tags["\xa9nam"], ["Book"])
                self.assertNotIn("covr", tags)

    def test_probe_accepts_relative_filename_beginning_with_dash(self):
        source = Path(self.chapters[0][2])
        source.rename(self.directory / "-dash.mp3")
        cwd = Path.cwd()
        try:
            os.chdir(self.directory)
            duration = probe_audio_duration_ms("-dash.mp3")
        finally:
            os.chdir(cwd)
        self.assertAlmostEqual(duration, 300, delta=50)

    def test_round_trip_mixed_codecs_sample_rates_and_channels(self):
        chapters = []
        formats = [("mp3", 44100, 1), ("wav", 16000, 1), ("wav", 48000, 2), ("flac", 32000, 2)]
        for idx, (extension, rate, channels) in enumerate(formats, 1):
            path = self.directory / f"tone {idx}.{extension}"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                 f"sine=frequency={200 * idx}:sample_rate={rate}:duration=0.6",
                 "-ac", str(channels), str(path)],
                check=True,
            )
            chapters.append((idx, f"Tone {idx}", str(path)))

        cover = self.directory / "cover.png"
        cover.write_bytes(PNG_COVER)
        package_m4b(chapters, str(self.output), "Book", "Author", cover)
        tags = MP4(self.output).tags
        self.assertEqual(tags["\xa9nam"], ["Book"])
        self.assertEqual(tags["\xa9ART"], ["Author"])
        self.assertEqual(bytes(tags["covr"][0]), PNG_COVER)

        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_chapters",
             "-show_entries", "stream=duration:chapter:chapter_tags=title", "-of", "json",
             "-i", str(self.output)],
            check=True, capture_output=True, text=True,
        )
        info = json.loads(probe.stdout)
        self.assertEqual([chapter["tags"]["title"] for chapter in info["chapters"]],
                         [title for _, title, _ in chapters])
        audio_duration = float(info["streams"][0]["duration"])
        chapter_end = float(info["chapters"][-1]["end_time"])
        self.assertAlmostEqual(audio_duration, chapter_end, delta=0.03)
        self.assertAlmostEqual(audio_duration, sum(probe_audio_duration_ms(path) for _, _, path in chapters) / 1000,
                               delta=0.05)

        decoded = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(self.output), "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
            check=True, capture_output=True,
        ).stdout
        decoded = memoryview(decoded).cast("h")
        for index, chapter in enumerate(info["chapters"]):
            with self.subTest(chapter=chapter["tags"]["title"]):
                start = round(float(chapter["start_time"]) * 1000)
                end = round(float(chapter["end_time"]) * 1000)
                self.assertEqual((start, end), (index * 600, (index + 1) * 600))
                segment = decoded[(start + 50) * 16:(end - 50) * 16]
                self.assertEqual(len(segment), (end - start - 100) * 16)
                self.assertGreater(sum(x*x for x in segment) / len(segment), 500**2)

    def test_short_mp3_timeline_rounds_only_cumulative_sample_counts(self):
        source = self.directory / "short.mp3"
        frames, rate = 4808, 48000
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=sample_rate={rate}",
                        "-af", f"atrim=end_sample={frames}", str(source)], check=True)
        chapters = [(i, f"Part {i}", str(source)) for i in range(25)]
        with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as run:
            package_m4b(chapters, self.output, "Book", "Author", bitrate="112k")
        command, = (call.args[0] for call in run.call_args_list if "-b:a" in call.args[0])
        self.assertEqual(command[command.index("-b:a") + 1], "112k")
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-show_streams",
                                "-of", "json", str(self.output)], capture_output=True, check=True)
        info = json.loads(probe.stdout)
        self.assertEqual(len(info["chapters"]), 25)
        for index, chapter in enumerate(info["chapters"]):
            for key, n in (("start", index), ("end", index + 1)):
                expected = round(Fraction(n * frames * 1000, rate))
                self.assertEqual(int(chapter[key]) * Fraction(chapter["time_base"]) * 1000, expected)
        self.assertAlmostEqual(float(info["streams"][0]["duration"]), 25 * frames / rate, delta=0.002)

    def test_webp_and_gif_covers_are_converted_to_jpeg(self):
        for suffix, data in (
            ("webp", "UklGRhoAAABXRUJQVlA4TA0AAAAvB8ABEAcQERGIiP4HAA=="),
            ("gif", "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"),
        ):
            with self.subTest(suffix=suffix):
                cover = self.directory / f"cover.{suffix}"
                cover.write_bytes(base64.b64decode(data))
                package_m4b(self.chapters, self.output, "Book", "Author", cover)
                embedded, = MP4(self.output).tags["covr"]
                self.assertEqual(embedded.imageformat, MP4Cover.FORMAT_JPEG)
                self.assertTrue(embedded.startswith(bytes.fromhex("ffd8")))

    def test_invalid_webp_warns_and_omits_cover(self):
        cover = self.directory / "invalid.webp"
        cover.write_bytes(b"invalid")
        with self.assertLogs("audiobook_generator.core.audio_packager", level="WARNING"):
            package_m4b(self.chapters, self.output, "Book", "Author", cover)
        self.assertNotIn("covr", MP4(self.output).tags)

    def test_round_trip_jpeg_cover(self):
        png = self.directory / "source.png"
        png.write_bytes(PNG_COVER)
        cover = self.directory / "cover.JPEG"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(png), str(cover)], check=True)
        result = package_m4b(self.chapters, str(self.output), "Book", "Author", str(cover))
        embedded, = MP4(result).tags["covr"]
        self.assertEqual(embedded.imageformat, MP4Cover.FORMAT_JPEG)
        self.assertEqual(bytes(embedded), cover.read_bytes())

    def test_truncated_direct_covers_preserve_existing_audiobook(self):
        jpeg = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", "-", "-c:v", "mjpeg", "-f", "image2pipe", "-"],
            input=PNG_COVER, capture_output=True, check=True, timeout=30,
        ).stdout
        self.output.write_bytes(b"previous")
        for suffix, image in (("png", PNG_COVER), ("jpg", jpeg)):
            with self.subTest(suffix=suffix):
                cover = self.directory / f"truncated.{suffix}"
                cover.write_bytes(image[:-12])
                with self.assertLogs("audiobook_generator.core.audio_packager", level="ERROR"), \
                        self.assertRaises(subprocess.CalledProcessError):
                    package_m4b(self.chapters, self.output, "Book", "Author", cover)
                self.assertEqual(self.output.read_bytes(), b"previous")

    def test_invalid_encoder_output_preserves_existing_audiobook(self):
        source = self.directory / "silence.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "anullsrc=r=16000:cl=mono:d=10", str(source)], check=True)
        chapters = [(1, "First", str(source))]
        package_m4b(chapters, self.output, "Existing Book", "Author")
        previous = self.output.read_bytes()
        previous_paths = set(self.directory.iterdir())

        # Losing whole AAC packets can look like clean EOF to FFmpeg.
        for data in (b"", b"broken audio", previous[:-128]):
            def encode(chapters, staged, *args, data=data):
                staged.write_bytes(data)

            with self.subTest(size=len(data)), patch("audiobook_generator.core.audio_packager._encode_book", encode):
                with self.assertRaises(ValueError):
                    package_m4b(chapters, self.output, "Replacement Book", "Author")
                self.assertEqual(self.output.read_bytes(), previous)
                self.assertEqual(set(self.directory.iterdir()), previous_paths)

    def test_cancellation_during_validation_preserves_existing_audiobook(self):
        cancel = Event()
        self.output.write_bytes(b"existing audiobook")
        previous_paths = set(self.directory.iterdir())

        def cancel_validation(staged, cancel_event):
            self.assertIs(cancel_event, cancel)
            cancel_event.set()

        with patch.object(audio_io, "validate_playable_audio", side_effect=cancel_validation):
            result = package_m4b(self.chapters, self.output, "Book", "Author", cancel_event=cancel)

        self.assertIsNone(result)
        self.assertEqual(self.output.read_bytes(), b"existing audiobook")
        self.assertEqual(set(self.directory.iterdir()), previous_paths)

    def test_ffmpeg_failure_preserves_existing_audiobook(self):
        result = package_m4b(self.chapters, str(self.output), "Existing Book", "Author")
        previous = self.output.read_bytes()
        cover = self.directory / "broken.png"
        cover.write_bytes(b"invalid PNG")
        previous_paths = set(self.directory.iterdir())

        with (
            self.assertLogs("audiobook_generator.core.audio_packager", level="ERROR") as logs,
            self.assertRaises(subprocess.CalledProcessError) as raised,
        ):
            package_m4b(self.chapters, result, "Replacement Book", "Author", str(cover))

        self.assertIn("png", raised.exception.stderr.lower())
        self.assertIn(raised.exception.stderr.strip(), logs.output[0])
        self.assertEqual(self.output.read_bytes(), previous)
        self.assertEqual(set(self.directory.iterdir()), previous_paths)
