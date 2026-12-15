import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

from mutagen.id3 import ID3NoHeaderError
from mutagen.wave import WAVE

from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.core.audiobook_generator import _ext_for_mime
from audiobook_generator.core.cover_image import CoverImage
from audiobook_generator.utils.utils import set_audio_tags
from tests.test_utils import wav_tone


class TestExtForMime(unittest.TestCase):

    def test_jpeg_returns_jpg(self):
        self.assertEqual(_ext_for_mime('image/jpeg'), 'jpg')

    def test_png(self):
        self.assertEqual(_ext_for_mime('image/png'), 'png')

    def test_svg_xml(self):
        self.assertEqual(_ext_for_mime('image/svg+xml'), 'svg')

    def test_none_defaults_to_jpg(self):
        self.assertEqual(_ext_for_mime(None), 'jpg')

    def test_empty_string_defaults_to_jpg(self):
        self.assertEqual(_ext_for_mime(''), 'jpg')

    def test_unknown_mime_defaults_to_jpg(self):
        self.assertEqual(_ext_for_mime('image/x-unknown-format'), 'jpg')


class TestAudioTagsDataclass(unittest.TestCase):

    def test_defaults_no_cover(self):
        tags = AudioTags(title="Ch1", author="Author", book_title="Book", idx=1)
        self.assertIsNone(tags.cover)

    def test_with_cover(self):
        cover = CoverImage(data=b'\xff\xd8\xff', mime='image/jpeg')
        tags = AudioTags(title="Ch1", author="Author", book_title="Book", idx=1, cover=cover)
        self.assertEqual(tags.cover.data, b'\xff\xd8\xff')
        self.assertEqual(tags.cover.mime, 'image/jpeg')


class TestSetAudioTagsCoverEmbedding(unittest.TestCase):
    """Verify that set_audio_tags writes an APIC frame iff cover is present."""

    def _make_tags(self, cover=None):
        return AudioTags(title="Ch", author="Auth", book_title="Book", idx=1, cover=cover)

    @patch('audiobook_generator.utils.utils.ID3')
    def test_apic_written_when_cover_present(self, mock_id3_cls):
        mock_tags = MagicMock()
        mock_id3_cls.return_value = mock_tags

        audio_tags = self._make_tags(cover=CoverImage(data=b'imgbytes', mime='image/jpeg'))
        set_audio_tags('fake.mp3', audio_tags)

        added_frames = [call.args[0] for call in mock_tags.add.call_args_list]
        frame_types = [type(f).__name__ for f in added_frames]
        self.assertIn('APIC', frame_types)

        apic = next(f for f in added_frames if type(f).__name__ == 'APIC')
        self.assertEqual(apic.data, b'imgbytes')
        self.assertEqual(apic.mime, 'image/jpeg')
        self.assertEqual(apic.type, 3)  # front cover

    @patch('audiobook_generator.utils.utils.ID3')
    def test_apic_not_written_when_no_cover(self, mock_id3_cls):
        mock_tags = MagicMock()
        mock_id3_cls.return_value = mock_tags

        audio_tags = self._make_tags()
        set_audio_tags('fake.mp3', audio_tags)

        added_frames = [call.args[0] for call in mock_tags.add.call_args_list]
        frame_types = [type(f).__name__ for f in added_frames]
        self.assertNotIn('APIC', frame_types)

    @patch('audiobook_generator.utils.utils.ID3')
    def test_standard_tags_always_written(self, mock_id3_cls):
        mock_tags = MagicMock()
        mock_id3_cls.return_value = mock_tags

        audio_tags = self._make_tags()
        set_audio_tags('fake.mp3', audio_tags)

        added_frames = [call.args[0] for call in mock_tags.add.call_args_list]
        frame_types = [type(f).__name__ for f in added_frames]
        for expected in ('TIT2', 'TPE1', 'TALB', 'TRCK'):
            self.assertIn(expected, frame_types)


class TestAudiobookGeneratorCoverSaving(unittest.TestCase):
    """Verify that AudiobookGenerator saves the cover image to the output folder."""

    def _make_config(self, output_folder):
        from audiobook_generator.config.general_config import GeneralConfig

        config = GeneralConfig(None)
        config.output_folder = output_folder
        config.chapter_start = 1
        config.chapter_end = -1
        config.no_prompt = True
        config.preview = False
        config.output_text = False
        config.output_m4b = False
        config.skip_existing = False
        config.worker_count = 1
        config.log = 'WARNING'
        config.log_file = None
        return config

    def _run_generator(self, output_folder, cover_return):
        config = self._make_config(output_folder)

        mock_parser = MagicMock()
        mock_parser.get_book_title.return_value = "Test Book"
        mock_parser.get_book_author.return_value = "Test Author"
        mock_parser.get_book_cover.return_value = cover_return
        mock_parser.get_chapters.return_value = [("Ch1", "Some text.")]

        mock_tts = MagicMock()
        mock_tts.get_break_string.return_value = ' '
        mock_tts.estimate_cost.return_value = 0.0
        mock_tts.get_output_file_extension.return_value = 'mp3'
        mock_tts.text_to_speech.side_effect = lambda text, path, tags: Path(path).write_bytes(wav_tone(80, 440).getvalue())

        with (
            patch('audiobook_generator.core.audiobook_generator.get_book_parser', return_value=mock_parser),
            patch('audiobook_generator.core.audiobook_generator.get_tts_provider', return_value=mock_tts),
        ):
            from audiobook_generator.core.audiobook_generator import AudiobookGenerator
            self.assertEqual(AudiobookGenerator(config).run(), 0)

    def test_cover_file_saved(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            self._run_generator(tmpdir, CoverImage(data=b'pngdata', mime='image/png'))

            cover_path = os.path.join(tmpdir, 'cover.png')
            self.assertTrue(os.path.exists(cover_path))
            with open(cover_path, 'rb') as f:
                self.assertEqual(f.read(), b'pngdata')

    def test_no_cover_file_when_epub_has_none(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            self._run_generator(tmpdir, None)

            cover_files = [f for f in os.listdir(tmpdir) if f.startswith('cover.')]
            self.assertEqual(cover_files, [])


class TestNonMp3AudioTags(unittest.TestCase):
    @patch("audiobook_generator.utils.utils.mutagen.File")
    @patch("audiobook_generator.utils.utils.ID3", side_effect=ID3NoHeaderError)
    def test_non_mp3_uses_easy_tags(self, id3, open_audio):
        set_audio_tags("chapter.opus", AudioTags("Chapter", "Author", "Book", 2))

        id3.assert_not_called()
        open_audio.assert_called_once_with("chapter.opus", easy=True)
        audio = open_audio.return_value
        self.assertEqual(dict(call.args for call in audio.__setitem__.call_args_list), {
            "title": ["Chapter"], "artist": ["Author"], "album": ["Book"], "tracknumber": ["2"],
        })
        audio.save.assert_called_once_with()

    @patch("audiobook_generator.utils.utils.mutagen.File")
    def test_unsupported_formats_warn_without_raising(self, open_audio):
        for error in (None, ID3NoHeaderError("missing header")):
            with self.subTest(error=error), self.assertLogs(
                "audiobook_generator.utils.utils", level="WARNING"
            ) as logs:
                open_audio.return_value = None
                open_audio.side_effect = error
                set_audio_tags("chapter.pcm", AudioTags("Chapter", "Author", "Book", 2))
            self.assertIn("chapter.pcm", logs.output[0])

    def test_wave_tags_use_riff_container(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chapter.wav"
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                audio.writeframes(b"\0\0" * 80)
            set_audio_tags(path, AudioTags("Chapter", "Author", "Book", 2))

            self.assertEqual(path.read_bytes()[:4], b"RIFF")
            tags = WAVE(path).tags
            self.assertEqual(tags["TIT2"].text, ["Chapter"])
            self.assertEqual(tags["TPE1"].text, ["Author"])
            self.assertEqual(tags["TALB"].text, ["Book"])
            self.assertEqual(tags["TRCK"].text, ["2"])

if __name__ == '__main__':
    unittest.main()
