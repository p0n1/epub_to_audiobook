import hashlib
import json
import os
import subprocess
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from audiobook_generator.book_parsers.base_book_parser import BaseBookParser
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core import audio_io, job_manifest
from audiobook_generator.core.conversion_service import ConversionService
from audiobook_generator.core.cover_image import CoverImage
from audiobook_generator.core.job_manifest import directory_lock
from audiobook_generator.tts_providers.base_tts_provider import (
    BaseTTSProvider,
    CostEstimate,
)
from audiobook_generator.tts_providers.openai_tts_provider import OpenAITTSProvider
from audiobook_generator.utils.pauses import BREAK_MARKER, MarkedText
from tests.test_utils import wav_tone


class ManifestTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "book.epub"
        self.source.write_bytes(b"book")
        self.folder = self.root / "out"
        self.path = self.folder / ".eta_manifest.json"
        self.config = GeneralConfig(input_file=str(self.source), output_folder=str(self.folder),
                                    chapter_start=1, chapter_end=-1, output_text=True, tts="edge",
                                    voice_name="original", instructions="secret", proxy="secret")
        self.parser = Mock(spec=BaseBookParser)
        self.parser.get_book_title.return_value = "Test Book"
        self.parser.get_book_author.return_value = "Author"
        self.parser.get_book_cover.return_value = CoverImage(b"cover", "image/png")
        self.parser.get_chapters.return_value = [("A", "one"), ("B", "second"), ("C", "third"), ("D", " ")]
        self.provider = Mock(spec=BaseTTSProvider)
        self.provider.get_break_string.return_value = " "
        self.provider.get_cost_estimate.side_effect = lambda n: CostEstimate("estimated", n / 100)
        self.provider.get_output_file_extension.return_value = "mp3"
        self.speak = self.provider.text_to_speech
        self.speak.side_effect = lambda text, path, tags: Path(path).write_bytes(wav_tone(80, 440).getvalue())
        self.service = ConversionService(lambda _: self.parser, lambda _: self.provider)

    def convert(self, **kwargs):
        return self.service.convert(self.config, **kwargs)

    def manifest(self):
        return json.loads(self.path.read_bytes())

    def snapshot(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.folder.iterdir()}

    def test_caption_mode_legacy_fingerprint_and_conflicts(self):
        self.config.chapter_end = 1
        self.convert()
        legacy = self.manifest()
        self.assertNotIn("caption_mode", legacy["synthesis"])
        self.assertEqual(legacy["synthesis_fingerprint"],
                         "e517fac4e1083d4a65bb939178686421723723f24d1890068466d4517bae2811")
        self.config.skip_existing = True
        self.convert()
        self.speak.assert_called_once()
        for mode in ("remove", "keep"):
            self.config.caption_mode = mode
            with self.assertRaises(job_manifest.ManifestConflict) as error:
                self.convert()
            self.assertEqual(error.exception.changed_fields, ("caption_mode",))
            self.config.skip_existing = False
            self.convert()
            self.config.skip_existing = True

    def test_max_chapter_chars_manifest_conflicts_and_reuse(self):
        self.config.chapter_end = 1
        self.convert()
        legacy = self.manifest()
        self.assertNotIn("max_chapter_chars", legacy["synthesis"])
        self.assertEqual(legacy["synthesis_fingerprint"],
                         "e517fac4e1083d4a65bb939178686421723723f24d1890068466d4517bae2811")
        for limit in (120, 200, None):
            self.config.max_chapter_chars = limit
            self.config.skip_existing = True
            with self.assertRaises(job_manifest.ManifestConflict) as error:
                self.convert()
            self.assertEqual(error.exception.changed_fields, ("max_chapter_chars",))
            self.config.skip_existing = False
            self.convert()
            self.speak.reset_mock()
            self.config.skip_existing = True
            self.convert()
            self.speak.assert_not_called()

    def test_audio_tools_before_confirmation(self):
        self.parser.get_chapters.return_value = [("A", "x" * 3100)]
        confirm = Mock(return_value=True)
        for tts, package, missing in (("edge", False, "ffmpeg"), ("edge", True, "ffprobe"),
                                      ("openai", False, "ffprobe"), ("azure", False, "ffprobe")):
            self.config.tts = tts
            self.config.output_m4b = package
            with self.subTest(tts=tts, package=package), patch("subprocess.run") as run:
                run.side_effect = lambda args, missing=missing, **kw: Mock(returncode=int(args[0] == missing))
                with self.assertRaisesRegex(RuntimeError, missing):
                    self.convert(confirm_callback=confirm)
                confirm.assert_not_called()
                self.speak.assert_not_called()
                self.assertFalse(self.path.exists())

    @patch.dict("os.environ", PATH="")
    def test_preview_and_conversion_with_unverified_legacy_audio(self):
        self.folder.mkdir()
        audio = self.folder / "0001_A.mp3"
        original = wav_tone(80, 440).getvalue()
        audio.write_bytes(original)
        self.config.skip_existing = True
        self.config.preview = True
        self.assertEqual(self.convert().status, "succeeded")
        self.assertTrue((self.folder / "0001_A.txt").exists())
        self.config.preview = False
        with self.assertRaisesRegex(RuntimeError, "ffmpeg"):
            self.convert()
        self.speak.assert_not_called()
        self.assertEqual(audio.read_bytes(), original)
        self.assertFalse(self.path.exists())

    def test_marked_text_implicit_output_hash_and_legacy_upgrade(self):
        paragraphs = ("Literal @BRK# text", "Second paragraph")
        marked = MarkedText(paragraphs)
        plain = "\n\n".join(paragraphs)
        self.parser.get_chapters.return_value = [("A", marked)]
        self.config.implicit_output = True
        self.config.preview = True
        self.assertEqual(self.convert().status, "succeeded")
        text_path = self.folder / "0001_A.txt"
        self.assertEqual(text_path.read_text(), plain)
        self.assertEqual(text_path.read_text().count(BREAK_MARKER), 1)

        self.config.preview = False
        self.assertEqual(self.convert().status, "succeeded")
        self.assertEqual(self.convert().status, "succeeded")
        self.config.skip_existing = True
        self.assertEqual(self.convert().status, "succeeded")

        text_path.write_text("tampered")
        with self.assertRaises(job_manifest.UnsafeDefaultOutput):
            self.convert()

        text_path.write_text(marked)
        saved = self.manifest()
        saved["output_hashes"][text_path.name] = hashlib.sha256(marked.encode()).hexdigest()
        self.path.write_text(json.dumps(saved))
        self.config.skip_existing = False
        self.assertEqual(self.convert().status, "succeeded")
        self.assertEqual(text_path.read_text(), plain)
        self.assertEqual(self.manifest()["output_hashes"][text_path.name], hashlib.sha256(plain.encode()).hexdigest())
        self.assertEqual(self.convert().status, "succeeded")

    @patch("audiobook_generator.core.audio_tools.available", side_effect=[False, True])
    def test_failed_reuse_probe_is_final(self, probe):
        self.folder.mkdir()
        audio = self.folder / "0001_A.mp3"
        audio.write_bytes(wav_tone(80, 220).getvalue())
        before = self.snapshot()
        self.config.skip_existing = True
        with self.assertRaisesRegex(RuntimeError, "ffmpeg"):
            self.convert()
        probe.assert_called_once_with("ffmpeg")
        self.speak.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_cancel_during_tool_check(self):
        self.config.output_m4b = True
        for available in (False, True):
            cancel = threading.Event()
            events = []
            with patch("audiobook_generator.core.audio_tools.available",
                       side_effect=lambda _, c=cancel, ok=available: c.set() or ok) as probe:
                result = self.convert(cancel_event=cancel, on_event=events.append)
            self.assertEqual(result.status, "cancelled")
            self.assertEqual([e.event_type for e in events], ["cancelled"])
            probe.assert_called_once_with("ffmpeg")
            self.speak.assert_not_called()

    @patch("audiobook_generator.core.audio_tools.available", side_effect=lambda tool: tool == "ffmpeg")
    def test_cancel_during_merge_check(self, probe):
        self.config.tts = "openai"
        cancel = threading.Event()

        def split(text, language):
            cancel.set()
            return ["one", "two"]

        with patch("audiobook_generator.tts_providers.openai_tts_provider.synthesis_chunks", split):
            result = self.convert(cancel_event=cancel)
        self.assertEqual(result.status, "cancelled")
        self.speak.assert_not_called()

    @patch("audiobook_generator.core.audio_tools.available", side_effect=lambda tool: tool == "ffmpeg")
    def test_probe_only_for_pending_multi_chunk_audio(self, probe):
        for tts, text in (("azure", "a @BRK#" * 41 + "end"), ("openai", "a" * 1797 + "\n\nb")):
            with self.subTest(tts=tts):
                self.config.tts = tts
                self.config.language = "en-US"
                self.config.skip_existing = False
                self.parser.get_chapters.return_value = [("A", text), ("B", "short")]
                with self.assertRaisesRegex(RuntimeError, "ffprobe"):
                    self.convert()
                with patch("audiobook_generator.core.audio_tools.available", return_value=True):
                    self.assertEqual(self.convert(chapter_indices=[1]).status, "succeeded")
                self.config.skip_existing = True
                result = self.convert()
                self.assertEqual(result.skipped_chapters, [1])
                self.assertEqual(result.completed_chapters, [2])

    def test_audio_tools_only_when_needed(self):
        with patch.dict("os.environ", PATH=""):
            self.config.preview = True
            self.assertEqual(self.convert().status, "succeeded")
            self.assertTrue(list(self.folder.glob("*.txt")))
            self.speak.assert_not_called()
            self.config.preview = False
            self.config.tts = "azure"
            self.provider.get_output_file_extension.return_value = "pcm"
            self.assertEqual(self.convert().status, "succeeded")

    def test_chapter_only_and_reuse_without_probe(self):
        for tts in ("edge", "gemini", "piper"):
            self.config.tts = tts
            with patch("subprocess.run") as run:
                run.return_value.returncode = 0
                self.assertEqual(self.convert().status, "succeeded")
                self.assertEqual([c.args[0][0] for c in run.call_args_list], ["ffmpeg"])
        self.config.skip_existing = True
        self.speak.reset_mock()
        with patch.dict("os.environ", PATH=""):
            self.assertEqual(self.convert().skipped_chapters, [1, 2, 3])
            self.config.output_m4b = True
            with self.assertRaisesRegex(RuntimeError, "ffmpeg"):
                self.convert()
        self.speak.assert_not_called()

    def test_running_chapter_and_final_commits_precede_events(self):
        events = []

        def capture(event):
            data = self.manifest()
            events.append(event.event_type)
            if event.event_type == "started":
                self.assertEqual(data["status"], "running")
                self.assertIsNone(data["completed_at"])
                self.assertFalse(data["book_ready"])
                self.assertEqual(data["selected_chapters"], [1, 2, 3])
            if event.event_type == "chapter_completed":
                record = data["chapters"][str(event.chapter_idx)]
                self.assertTrue(record["verified"])
                self.assertEqual(record["status"], "completed")
                audio = (self.folder / record["filename"]).read_bytes()
                self.assertEqual(record["audio_sha256"], hashlib.sha256(audio).hexdigest())
            if event.event_type == "completed":
                self.assertTrue(data["book_ready"])
                self.assertEqual(data["status"], "succeeded")
                self.assertTrue(data["completed_at"])

        result = self.convert(on_event=capture)
        self.assertEqual(events[-1], "completed")
        self.assertTrue(result.book_ready)
        self.assertEqual(result.manifest_path, str(self.path))
        self.assertNotIn("secret", self.path.read_text())
        self.assertEqual(self.manifest()["source_fingerprint"], hashlib.sha256(b"book").hexdigest())

    def test_resume_only_bills_and_repairs_missing_or_corrupt_audio(self):
        self.convert()
        self.config.skip_existing = True
        self.config.worker_count = 3
        self.config.log_file = "changed"
        self.config.proxy = "new proxy"
        self.speak.reset_mock()
        self.assertEqual(self.convert().skipped_chapters, [1, 2, 3])
        self.provider.get_cost_estimate.assert_called_with(0)
        self.speak.assert_not_called()
        (self.folder / "0001_A.mp3").write_bytes(b"bad")
        (self.folder / "0003_C.mp3").unlink()
        result = self.convert()
        self.assertEqual(result.completed_chapters, [1, 3])
        self.assertTrue(result.book_ready)
        self.assertEqual(self.speak.call_count, 2)
        self.provider.get_cost_estimate.assert_called_with(8)

    def test_text_change_and_interrupted_record_recovery(self):
        self.convert()
        data = self.manifest()
        data.update(status="running", book_ready=False, completed_at=None)
        del data["chapters"]["2"]
        self.path.write_text(json.dumps(data))
        self.parser.get_chapters.return_value[0] = ("A", "different")
        self.config.skip_existing = True
        result = self.convert()
        self.assertEqual(result.completed_chapters, [1, 2])
        self.assertEqual(result.skipped_chapters, [3])

    def test_conflicts_leave_all_outputs_untouched(self):
        self.convert()
        self.speak.reset_mock()
        self.parser.get_book_cover.return_value = CoverImage(b"changed", "image/png")
        self.parser.get_chapters.return_value[0] = ("A", "changed")
        before = self.snapshot()
        self.config.skip_existing = True
        for key in ("voice_name", "model_name", "instructions", "newline_mode", "language"):
            with self.subTest(key=key), patch.object(self.config, key, "sensitive"):
                with self.assertRaisesRegex(ValueError, "new output directory") as error:
                    self.convert()
                self.assertNotIn("sensitive", str(error.exception))
                self.assertEqual(self.snapshot(), before)
        self.source.write_bytes(b"different book")
        for skip in (True, False):
            self.config.skip_existing = skip
            with self.assertRaisesRegex(ValueError, "source book"):
                self.convert()
            self.assertEqual(self.snapshot(), before)
        self.speak.assert_not_called()

    def test_rules_are_compared_by_content(self):
        rules = self.root / "rules"
        rules.write_text("a==b")
        self.config.search_and_replace_file = str(rules)
        self.convert()
        self.config.skip_existing = True
        rules.write_text("a==c")
        with self.assertRaisesRegex(ValueError, "rules_sha256"):
            self.convert()

    def test_corrupt_schema_and_path_traversal(self):
        self.convert()
        self.config.skip_existing = True
        data = self.manifest()
        data["chapters"]["1"]["filename"] = "../other.mp3"
        for invalid in ("{", "[]", '{"schema_version": 9}', json.dumps(data)):
            self.path.write_text(invalid)
            before = self.snapshot()
            with self.assertRaisesRegex(ValueError, "Manifest conflict"):
                self.convert()
            self.assertEqual(self.snapshot(), before)

    @patch.dict("os.environ", {"OPENAI_API_KEY": "test", "OPENAI_BASE_URL": "https://api.openai.com/v1"})
    @patch.object(OpenAITTSProvider, "client")
    def test_openai_bad_response_preserves_audio_and_retries_only_failure(self, client):
        self.config.tts = "openai"
        self.config.output_format = "wav"
        self.config.proxy = None
        self.service = ConversionService(lambda _: self.parser, OpenAITTSProvider)
        create = client.audio.speech.create
        create.return_value.content = wav_tone(800, 440).getvalue()
        self.assertTrue(self.convert().book_ready)
        path = self.folder / "0002_B.wav"
        original = path.read_bytes()

        create.return_value.content = b'{"error":"not audio"}'
        failed = self.convert(chapter_indices=[2])
        self.assertEqual(failed.status, "failed")
        self.assertFalse(failed.book_ready)
        self.assertFalse(self.manifest()["book_ready"])
        self.assertEqual(self.manifest()["chapters"]["2"]["status"], "failed")
        self.assertEqual(path.read_bytes(), original)

        self.config.skip_existing = True
        create.reset_mock()
        create.return_value.content = wav_tone(800, 220).getvalue()
        retry = self.convert()
        self.assertEqual(retry.skipped_chapters, [1, 3])
        self.assertEqual(retry.completed_chapters, [2])
        self.assertTrue(retry.book_ready)
        self.assertNotEqual(path.read_bytes(), original)
        create.assert_called_once()

    def test_tail_damage_preserves_output_and_retries_only_failed_chapter(self):
        self.convert()
        path = self.folder / "0002_B.mp3"
        original = path.read_bytes()
        tone = wav_tone(40000, 440).getvalue()
        self.speak.side_effect = lambda text, path, tags: Path(path).write_bytes(tone[:len(tone) * 2 // 3])
        failed = self.convert(chapter_indices=[2])
        self.assertEqual(failed.status, "failed")
        self.assertFalse(failed.book_ready)
        self.assertEqual(path.read_bytes(), original)
        self.config.skip_existing = True
        self.speak.side_effect = lambda text, path, tags: Path(path).write_bytes(tone)
        retry = self.convert()
        self.assertEqual(retry.completed_chapters, [2])
        self.assertTrue(retry.book_ready)

    def _legacy_manifest_with_truncated_chapter(self, idx):
        self.convert()
        data = self.manifest()
        self.assertEqual(data["schema_version"], 1)
        for record in data["chapters"].values():
            record.pop("audio_validation_version", None)
            self.assertIs(record["audio_validated"], True)
        record = data["chapters"][str(idx)]
        tone = wav_tone(40000, 440).getvalue()
        bad = tone[:len(tone) * 2 // 3]
        (self.folder / record["filename"]).write_bytes(bad)
        record.update(audio_sha256=hashlib.sha256(bad).hexdigest(), size_bytes=len(bad))
        self.path.write_text(json.dumps(data))
        self.config.skip_existing = True
        self.speak.reset_mock()

    def test_schema_one_rechecks_unselected_audio_and_only_bills_damage(self):
        self._legacy_manifest_with_truncated_chapter(3)
        with patch("audiobook_generator.core.job_manifest.validate_playable_audio",
                   wraps=audio_io.validate_playable_audio) as validate:
            result = self.convert(chapter_indices=[1])
            self.assertFalse(result.book_ready)
            self.assertFalse(self.manifest()["book_ready"])
            self.assertEqual(result.skipped_chapters, [1])
            self.speak.assert_not_called()
            self.assertEqual(validate.call_count, 3)
            validate.reset_mock()
            retry = self.convert()
            self.assertEqual(retry.completed_chapters, [3])
            self.assertEqual(retry.skipped_chapters, [1, 2])
            self.provider.get_cost_estimate.assert_called_with(5)
            self.speak.assert_called_once()
            self.assertTrue(retry.book_ready)
            self.assertLessEqual(validate.call_count, 1)
            validate.reset_mock()
            self.assertTrue(self.convert().book_ready)
            validate.assert_not_called()

    def test_version_two_rechecks_opus_missing_eos_with_matching_hash(self):
        source = self.root / "tone.wav"
        source.write_bytes(wav_tone(40000, 440).getvalue())
        path = source.with_suffix(".opus")
        audio_io.transcode_audio_file(source, path, "opus")
        original = path.read_bytes()
        self.provider.get_output_file_extension.return_value = "opus"
        self.speak.side_effect = lambda text, path, tags: Path(path).write_bytes(original)
        self.convert()
        data = self.manifest()
        record = data["chapters"]["2"]
        bad = original[:original.rindex(b"OggS")]
        (self.folder / record["filename"]).write_bytes(bad)
        record.update(audio_validation_version=2, audio_sha256=hashlib.sha256(bad).hexdigest(),
                      size_bytes=len(bad))
        self.path.write_text(json.dumps(data))
        self.config.skip_existing = True
        result = self.convert()
        self.assertEqual(result.completed_chapters, [2])
        self.assertEqual(result.skipped_chapters, [1, 3])

    def test_selected_legacy_true_with_matching_bad_hash_is_not_reused(self):
        self._legacy_manifest_with_truncated_chapter(2)
        with patch("audiobook_generator.core.job_manifest.validate_playable_audio",
                   wraps=audio_io.validate_playable_audio) as validate:
            result = self.convert()
            self.assertEqual(validate.call_count, 3)
        self.assertEqual(result.completed_chapters, [2])
        self.assertEqual(result.skipped_chapters, [1, 3])
        self.provider.get_cost_estimate.assert_called_with(6)
        self.speak.assert_called_once()
        self.assertTrue(result.book_ready)

    def test_single_segment_provider_decodes_once(self):
        self.speak.side_effect = lambda text, path, tags: audio_io.merge_audio_segments(
            [wav_tone(40000, 440)], path, "mp3", ["one"])
        with patch.object(audio_io, "run_ffmpeg", wraps=audio_io.run_ffmpeg) as run:
            self.assertEqual(self.convert(chapter_indices=[1]).status, "succeeded")
            run.assert_called_once()

    def test_matching_old_hash_does_not_certify_corrupt_audio(self):
        self.convert()
        data = self.manifest()
        record = data["chapters"]["1"]
        record.pop("audio_validated")
        bad = b'{"error":"not audio"}'
        (self.folder / record["filename"]).write_bytes(bad)
        record.update(audio_sha256=hashlib.sha256(bad).hexdigest(), size_bytes=len(bad))
        self.path.write_text(json.dumps(data))
        self.config.skip_existing = True
        result = self.convert()
        self.assertEqual(result.completed_chapters, [1])
        self.assertTrue(result.book_ready)

    def test_custom_provider_cannot_publish_empty_wav_stream(self):
        self.convert()
        path = self.folder / "0001_A.mp3"
        original = path.read_bytes()
        self.speak.side_effect = lambda text, path, tags: Path(path).write_bytes(wav_tone(0, 440).getvalue())
        result = self.convert(chapter_indices=[1])
        self.assertEqual(result.status, "failed")
        self.assertFalse(result.book_ready)
        self.assertEqual(path.read_bytes(), original)

    def test_cancel_legacy_validation_before_publication(self):
        self.folder.mkdir()
        audio = self.folder / "0001_A.mp3"
        original = wav_tone(80, 440).getvalue()
        audio.write_bytes(original)
        self.config.skip_existing = True
        changed = wav_tone(80, 220).getvalue()
        for phase, outcomes in (("planning", [InterruptedError]), ("locked", [None, InterruptedError])):
            with self.subTest(phase=phase), patch(
                "audiobook_generator.core.job_manifest.validate_playable_audio", side_effect=outcomes,
            ) as validate:
                events = []
                # Changed bytes require a fresh decode under the publication lock.
                result = self.convert(on_event=events.append, on_plan=lambda *_: audio.write_bytes(changed))
                self.assertEqual(validate.call_count, len(outcomes))
                self.assertTrue(result.cancelled)
                self.assertEqual(result.status, "cancelled")
                self.assertEqual([e.event_type for e in events], ["cancelled"])
                self.assertIsNone(result.manifest_path)
                self.assertFalse(self.path.exists())
                self.assertEqual(audio.read_bytes(), original if phase == "planning" else changed)
                self.speak.assert_not_called()

    def test_cancel_unselected_validation_then_resume_without_synthesis(self):
        self.convert()
        self.config.skip_existing = True
        data = self.manifest()
        data["chapters"]["2"].pop("audio_validation_version")
        self.path.write_text(json.dumps(data))
        self.speak.reset_mock()
        with patch("audiobook_generator.core.job_manifest.validate_playable_audio", side_effect=InterruptedError):
            result = self.convert(chapter_indices=[1])
        self.assertTrue(result.cancelled)
        self.assertEqual(self.manifest()["status"], "cancelled")
        self.assertFalse(self.manifest()["book_ready"])
        with patch("audiobook_generator.core.job_manifest.validate_playable_audio",
                   side_effect=subprocess.TimeoutExpired("ffmpeg", 1)), self.assertRaises(subprocess.TimeoutExpired):
            self.convert()
        self.assertTrue(self.convert().book_ready)
        self.speak.assert_not_called()

    def test_legacy_audio_is_never_certified(self):
        self.folder.mkdir()
        (self.folder / "0001_A.mp3").write_bytes(wav_tone(80, 440).getvalue())
        (self.folder / "0002_B.mp3").write_bytes(b"garbage")
        self.config.skip_existing = True
        with self.assertLogs("audiobook_generator.core.job_manifest", "WARNING") as logs:
            result = self.convert()
        self.assertIn("unverified", str(logs.output))
        self.assertEqual(result.skipped_chapters, [1])
        self.assertFalse(result.book_ready)
        record = self.manifest()["chapters"]["1"]
        self.assertFalse(record["verified"])
        self.assertEqual(record["origin"], "legacy_unverified")
        self.assertEqual(self.convert().completed_chapters, [1])

    def test_symlink_is_rejected_before_any_write(self):
        self.folder.mkdir()
        link = self.folder / "0001_A.mp3"
        link.symlink_to(self.source)
        self.config.skip_existing = True
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.convert()
        self.assertTrue(link.is_symlink())
        self.assertFalse(self.path.exists())
        self.assertEqual(self.source.read_bytes(), b"book")

    def test_unverified_source_cannot_resume(self):
        self.source.unlink()
        self.convert()
        self.config.skip_existing = True
        self.assertEqual(self.manifest()["source_fingerprint"], "unverified")
        result = self.convert()
        self.assertEqual(result.skipped_chapters, [])
        self.assertFalse(result.book_ready)

    def test_partial_selections_accumulate_only_under_same_synthesis(self):
        self.assertFalse(self.convert(chapter_indices=[1, 3]).book_ready)
        self.assertTrue(self.convert(chapter_indices=[2]).book_ready)
        self.assertEqual(set(self.manifest()["chapters"]), {"1", "2", "3"})
        self.config.voice_name = "new"
        self.assertFalse(self.convert(chapter_indices=[2]).book_ready)
        self.assertEqual(set(self.manifest()["chapters"]), {"2"})

    def test_legacy_m4b_migration_ignores_unsafe_names_and_links(self):
        self.convert()
        old = self.manifest()
        self.config.implicit_output = self.config.skip_existing = True
        outside = self.root / "outside.m4b"
        outside.write_bytes(b"personal")
        (self.folder / "link.m4b").symlink_to(outside)
        (self.folder / "hard.m4b").hardlink_to(outside)
        for name in ("../outside.m4b", str(outside), "link.m4b", "hard.m4b",
                     "bad\\name.m4b", "bad:name.m4b", "bad\x00.m4b", ".m4b", "notes.txt"):
            with self.subTest(name=name):
                if name in (".m4b", "notes.txt") or (
                    os.name != "nt" and name in ("bad\\name.m4b", "bad:name.m4b")
                ):
                    (self.folder / name).write_bytes(b"personal")
                self.path.write_text(json.dumps(dict(old, m4b_filename=name)))
                self.convert()
                self.assertNotIn(name, self.manifest()["output_hashes"])

    @patch("audiobook_generator.core.conversion_service.package_m4b", side_effect=OSError("failed"))
    def test_legacy_m4b_failed_repack_keeps_original_digest(self, package):
        self.convert()
        target = self.folder / "Test_Book.m4b"
        target.write_bytes(b"original")
        self.path.write_text(json.dumps(dict(self.manifest(), m4b_filename=target.name)))
        self.config.implicit_output = self.config.skip_existing = self.config.output_m4b = True
        with self.assertRaises(OSError):
            self.convert()
        saved = self.manifest()
        self.assertEqual(saved["output_hashes"][target.name], hashlib.sha256(b"original").hexdigest())
        target.write_bytes(b"personal")
        saved.update(m4b_filename=target.name, m4b_sha256=hashlib.sha256(b"personal").hexdigest())
        self.path.write_text(json.dumps(saved))
        with self.assertRaises(job_manifest.UnsafeDefaultOutput):
            self.convert()
        package.assert_called_once()

    @patch("audiobook_generator.core.conversion_service.package_m4b")
    def test_legacy_m4b_survives_intermediate_conversion(self, package):
        def package_audio(files, path, **kwargs):
            Path(path).write_text(kwargs["bitrate"])
            return path

        package.side_effect = package_audio
        self.config.output_m4b = True
        target = Path(self.convert().m4b_path)
        self.assertNotIn("output_hashes", self.manifest())
        self.assertNotIn("m4b_sha256", self.manifest())
        original = target.read_bytes()
        self.speak.reset_mock()
        self.config.implicit_output = self.config.skip_existing = True
        self.config.output_m4b = False
        with patch.object(job_manifest, "file_digest", wraps=job_manifest.file_digest) as digest:
            self.assertTrue(self.convert().book_ready)
            self.assertEqual(sum(call.args[0] == target for call in digest.call_args_list), 1)
        self.assertEqual(self.manifest()["output_hashes"][target.name], hashlib.sha256(original).hexdigest())

        self.config.output_m4b = True
        self.config.m4b_bitrate = "96k"
        target.write_bytes(b"personal")
        with self.assertRaisesRegex(ValueError, "explicit"):
            self.convert()
        self.assertEqual(target.read_bytes(), b"personal")
        target.write_bytes(original)
        self.assertTrue(self.convert().book_ready)
        self.assertEqual(target.read_text(), "96k")
        self.speak.assert_not_called()

    @patch("audiobook_generator.core.conversion_service.package_m4b")
    def test_subset_identity_and_bitrate_only_repackaging(self, package):
        self.config.implicit_output = True
        def package_audio(files, path, **kwargs):
            Path(path).write_text(kwargs["bitrate"])
            return path

        package.side_effect = package_audio
        self.config.output_m4b = True
        full = self.convert()
        self.assertTrue(full.book_ready)
        self.assertEqual(Path(full.m4b_path).name, "Test_Book.m4b")
        old = self.manifest()["packaging_fingerprint"]
        self.config.skip_existing = True
        self.config.m4b_bitrate = "96k"
        self.speak.reset_mock()
        self.assertTrue(self.convert().book_ready)
        self.assertNotEqual(old, self.manifest()["packaging_fingerprint"])
        subset = self.convert(chapter_indices=[3, 1])
        self.assertRegex(subset.m4b_path, r"_chapters_1-3_[0-9a-f]+\.m4b$")
        self.assertFalse(subset.book_ready)
        self.assertEqual(subset.status, "succeeded")
        self.assertEqual(self.convert(chapter_indices=[1, 3]).m4b_path, subset.m4b_path)
        self.assertEqual(Path(full.m4b_path).read_text(), "96k")
        self.speak.assert_not_called()

    @patch("audiobook_generator.core.conversion_service.package_m4b", side_effect=OSError("failed"))
    def test_packaging_failure_committed_before_event(self, package):
        self.config.output_m4b = True
        observed = []
        with self.assertRaises(OSError):
            self.convert(on_event=lambda e: observed.append((e.event_type, self.manifest()["status"])))
        self.assertEqual(observed[-1], ("failed", "failed"))
        self.assertFalse(self.manifest()["book_ready"])

    def test_read_only_paths(self):
        self.service.inspect_book(self.config)
        self.convert(confirm_callback=lambda _: False)
        cancel = threading.Event()
        cancel.set()
        self.convert(cancel_event=cancel)
        with self.assertRaises(ValueError):
            self.convert(chapter_indices=[9])
        self.assertFalse(self.folder.exists())
        self.config.preview = True
        self.convert()
        self.assertFalse(self.path.exists())
        self.assertTrue((self.folder / "0001_A.txt").is_file())

    def test_implicit_targets_rechecked_after_confirmation(self):
        self.convert()
        self.config.implicit_output = True
        self.config.filename_template = "Notes{idx}"
        self.speak.reset_mock()
        original = self.path.read_bytes()
        target = self.folder / "Notes1.mp3"

        def confirm(inspection):
            target.write_bytes(b"personal")
            return True

        with self.assertRaisesRegex(ValueError, "explicit"):
            self.convert(confirm_callback=confirm)
        self.assertEqual(target.read_bytes(), b"personal")
        self.assertEqual(self.path.read_bytes(), original)
        self.speak.assert_not_called()

    def test_implicit_auxiliary_targets_and_recovery(self):
        self.convert()  # Legacy CLI manifest without output hashes.
        self.config.implicit_output = True
        self.config.voice_name = "different"
        (self.folder / "Notes.txt").write_text("personal")
        self.assertTrue(self.convert().book_ready)
        self.config.skip_existing = True
        (self.folder / "0001_A.mp3").write_bytes(b"damaged")
        self.assertEqual(self.convert().completed_chapters, [1])
        self.speak.reset_mock()
        for name in ("0001_A.txt", "cover.png", "Test_Book.m4b"):
            with self.subTest(name=name):
                self.config.output_m4b = name.endswith(".m4b")
                target = self.folder / name
                original = target.read_bytes() if target.exists() else b""
                target.write_bytes(b"personal")
                before = self.snapshot()
                with self.assertRaisesRegex(ValueError, "explicit"):
                    self.convert()
                self.assertEqual(before, self.snapshot())
                target.write_bytes(original)
        self.speak.assert_not_called()

    def test_plan_rechecked_after_confirmation(self):
        self.convert()
        self.config.skip_existing = True
        (self.folder / "0002_B.mp3").unlink()
        original = self.path.read_bytes()

        def confirm(inspection):
            self.assertEqual(inspection.estimated_cost, 0.06)
            (self.folder / "0001_A.mp3").unlink()
            return True

        with self.assertRaisesRegex(ValueError, "plan changed"):
            self.convert(confirm_callback=confirm)
        self.assertEqual(self.path.read_bytes(), original)

    def test_directory_lock_contention_and_release(self):
        self.folder.mkdir()
        with directory_lock(self.folder), self.assertRaisesRegex(ValueError, "locked"):
            self.convert()
        self.assertFalse(self.path.exists())
        self.assertTrue(self.convert().book_ready)

    def test_resolved_endpoint_changes_but_credentials_do_not(self):
        from types import SimpleNamespace

        self.config.tts = "openai"
        endpoint = SimpleNamespace(url="https://example.invalid/v1", key="sensitive")
        self.provider.prepare_worker_config.side_effect = lambda c: setattr(c, "_openai_endpoint", endpoint)
        self.convert()
        self.config.skip_existing = True
        endpoint.key = "rotated"
        self.assertEqual(self.convert().skipped_chapters, [1, 2, 3])
        self.assertNotIn("rotated", self.path.read_text())
        self.assertNotIn("example.invalid", self.path.read_text())
        endpoint.url = "https://example.invalid/v2"
        with self.assertRaisesRegex(ValueError, "endpoint"):
            self.convert()

    @patch.dict("os.environ", {"PIPER_HOST": ""})
    def test_piper_docker_legacy_fingerprint(self):
        from audiobook_generator.core.job_manifest import synthesis_options

        self.config.tts = "piper"
        self.config.piper_docker_image = "lscr.io/linuxserver/piper:latest"
        self.assertNotIn("piper_docker_env_version", synthesis_options(self.config, None))
        self.config.piper_noise_scale = 0.667
        self.config.piper_noise_w_scale = 0.333
        self.config.piper_length_scale = 1.0
        self.assertNotIn("piper_docker_env_version", synthesis_options(self.config, None))
        for key, value in (("piper_noise_scale", 0), ("piper_noise_w_scale", 0.8), ("piper_length_scale", 1.2)):
            with self.subTest(key=key), patch.object(self.config, key, value):
                self.assertIn("piper_docker_env_version", synthesis_options(self.config, None))
                with patch.dict("os.environ", {"PIPER_HOST": "server"}):
                    self.assertNotIn("piper_docker_env_version", synthesis_options(self.config, None))
                with patch.object(self.config, "piper_path", "piper"):
                    self.assertNotIn("piper_docker_env_version", synthesis_options(self.config, None))

    @patch.dict("os.environ", {"PIPER_HOST": ""})
    def test_piper_docker_rejects_pre_fix_audio_with_ignored_noise(self):
        from audiobook_generator.core.job_manifest import fingerprint

        self.config.tts = "piper"
        self.config.piper_docker_image = "lscr.io/linuxserver/piper:latest"
        self.config.piper_noise_w_scale = 0.0
        self.convert()
        previous = self.manifest()
        previous["synthesis"].pop("piper_docker_env_version", None)
        previous["synthesis_fingerprint"] = fingerprint(previous["synthesis"])
        self.path.write_text(json.dumps(previous))
        self.config.skip_existing = True
        with self.assertRaisesRegex(ValueError, "synthesis changed"):
            self.convert()

    def test_piper_model_and_acoustic_changes(self):
        self.config.tts = "piper"
        model = self.root / "voice.onnx"
        model.write_bytes(b"model")
        self.config.model_name = str(model)
        self.config.piper_path = "piper"
        self.convert()
        self.config.skip_existing = True
        with patch.object(self.config, "piper_length_scale", 1.2), self.assertRaisesRegex(ValueError, "length_scale"):
            self.convert()
        model.write_bytes(b"updated")
        with self.assertRaisesRegex(ValueError, "model_sha256"):
            self.convert()

    def test_piper_uppercase_model_and_sidecar_are_fingerprinted(self):
        self.config.tts = "piper"
        self.config.piper_path = "piper"
        model = self.root / "voice.ONNX"
        metadata = self.root / "voice.ONNX.json"
        model.write_bytes(b"voice")
        metadata.write_bytes(b'{"num_speakers": 1}')
        self.config.model_name = str(model)
        self.convert()
        self.config.skip_existing = True
        before = self.snapshot()
        model.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "model_sha256"):
            self.convert()
        model.write_bytes(b"voice")
        metadata.write_bytes(b'{"num_speakers": 2}')
        with self.assertRaisesRegex(ValueError, "metadata_sha256"):
            self.convert()
        self.assertEqual(self.snapshot(), before)

    def test_no_success_event_if_final_commit_fails(self):
        import os

        replace = os.replace
        events = []

        def fail_final(source, target):
            if Path(target) == self.path and json.loads(Path(source).read_bytes())["status"] == "succeeded":
                raise OSError("disk full")
            replace(source, target)

        with patch("os.replace", side_effect=fail_final), self.assertRaisesRegex(OSError, "disk full"):
            self.convert(on_event=lambda event: events.append(event.event_type))
        self.assertEqual(events[-1], "failed")
        self.assertNotIn("completed", events)
        self.assertFalse(self.manifest()["book_ready"])
        self.config.skip_existing = True
        self.assertTrue(self.convert().book_ready)

    def test_partial_failure_and_cancellation_reset_readiness(self):
        self.convert()

        def fail_first(text, path, tags):
            if tags.idx == 1:
                raise OSError("failure")
            Path(path).write_bytes(wav_tone(80, 440).getvalue())

        self.speak.side_effect = fail_first
        self.assertEqual(self.convert().status, "partial")
        data = self.manifest()
        self.assertEqual(data["status"], "partial")
        self.assertFalse(data["book_ready"])
        self.assertEqual(data["chapters"]["1"]["status"], "failed")
        cancel = threading.Event()

        def stop(event):
            if event.event_type == "started":
                cancel.set()

        self.convert(cancel_event=cancel, on_event=stop)
        self.assertEqual(self.manifest()["status"], "cancelled")
        self.assertFalse(self.manifest()["book_ready"])
