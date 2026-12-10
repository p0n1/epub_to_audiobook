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
from pydub import AudioSegment

from audiobook_generator.core.audio_packager import (
    _run_ffmpeg,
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
    @patch("audiobook_generator.core.audio_packager.subprocess.run")
    def test_probe_timeout_is_bounded(self, run):
        run.side_effect = subprocess.TimeoutExpired("ffprobe", 60)
        with self.assertRaises(subprocess.TimeoutExpired):
            probe_audio_duration_ms("chapter.wav")
        self.assertEqual(run.call_args.kwargs["timeout"], 60)

    def test_captures_more_stderr_than_a_pipe_can_hold(self):
        cancel = Event()
        timeout = Timer(5, cancel.set)
        timeout.start()
        self.addCleanup(timeout.join)
        self.addCleanup(timeout.cancel)
        command = [sys.executable, "-c", "import sys; sys.stderr.write('x' * 262144); sys.exit(7)"]

        with (
            self.assertLogs("audiobook_generator.core.audio_packager", level="ERROR"),
            self.assertRaises(subprocess.CalledProcessError) as raised,
        ):
            _run_ffmpeg(command, cancel)

        self.assertEqual(raised.exception.returncode, 7)
        self.assertEqual(raised.exception.stderr, "x" * 262144)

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

    def test_package_requires_chapter_files(self):
        with TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.mp3"
            with self.assertRaises(FileNotFoundError) as raised:
                package_m4b([(1, "Chapter", str(missing))], "book.m4b", "Book", "Author")
            self.assertIn(str(missing), str(raised.exception))

    def test_cancellation_terminates_ffmpeg_and_discards_staged_audiobook(self):
        cancel = Event()
        with TemporaryDirectory() as directory:
            source = Path(directory) / "chapter.mp3"
            source.touch()
            output = Path(directory) / "Book.m4b"
            output.write_bytes(b"existing audiobook")
            previous_paths = set(Path(directory).iterdir())
            packager = "audiobook_generator.core.audio_packager"
            with (
                patch(f"{packager}._probe_audio_stream", return_value=(300, "mp3", "44100", "1")),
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

            packager = "audiobook_generator.core.audio_packager"
            with (
                patch(f"{packager}._probe_audio_stream", return_value=(300, "mp3", "44100", "1")),
                patch(f"{packager}._run_ffmpeg", side_effect=finish),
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
            with AudioSegment.silent(duration=duration, frame_rate=44100).export(path, format="mp3"):
                pass
            self.chapters.append((idx, title, str(path)))

    def test_round_trip_chapters_metadata_and_cover(self):
        cover = self.directory / "cover.PNG"
        cover.write_bytes(PNG_COVER)
        title = "A #Book; Café\\"
        author = "An=Author\\Name\nJr.\\"

        result = package_m4b(self.chapters[::-1], str(self.output), title, author, str(cover))

        self.assertEqual(result, str(self.output))
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_chapters", "-show_streams", "-of", "json", result],
            check=True, capture_output=True, text=True,
        )
        info = json.loads(probe.stdout)
        chapters = info["chapters"]
        self.assertEqual(len(chapters), len(self.chapters))
        start_ms = 0
        for chapter, (_, expected_title, source) in zip(chapters, self.chapters):
            duration_ms = probe_audio_duration_ms(source)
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

        package_m4b(chapters, str(self.output), "Book", "Author")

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

        decoded = AudioSegment.from_file(self.output, format="mp4")
        for chapter in info["chapters"]:
            with self.subTest(chapter=chapter["tags"]["title"]):
                start = round(float(chapter["start_time"]) * 1000)
                end = round(float(chapter["end_time"]) * 1000)
                self.assertAlmostEqual(end - start, 600, delta=30)
                segment = decoded[start + 50:end - 50]
                self.assertEqual(len(segment), end - start - 100)
                self.assertGreater(segment.rms, 500)

    def test_round_trip_jpeg_cover(self):
        png = self.directory / "source.png"
        png.write_bytes(PNG_COVER)
        cover = self.directory / "cover.JPEG"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(png), str(cover)], check=True)
        result = package_m4b(self.chapters, str(self.output), "Book", "Author", str(cover))
        embedded, = MP4(result).tags["covr"]
        self.assertEqual(embedded.imageformat, MP4Cover.FORMAT_JPEG)
        self.assertEqual(bytes(embedded), cover.read_bytes())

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
