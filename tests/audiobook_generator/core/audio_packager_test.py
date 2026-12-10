import base64
import json
import shutil
import subprocess
import unittest
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from mutagen.mp4 import MP4, MP4Cover
from pydub import AudioSegment

from audiobook_generator.core.audio_packager import (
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

        with self.assertRaises(subprocess.CalledProcessError):
            package_m4b(self.chapters, result, "Replacement Book", "Author", str(cover))

        self.assertEqual(self.output.read_bytes(), previous)
        self.assertEqual(set(self.directory.iterdir()), previous_paths)
