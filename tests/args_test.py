import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from importlib import metadata
from pathlib import Path
from unittest.mock import patch

from openai import OpenAIError

from audiobook_generator.tts_providers.base_tts_provider import get_tts_provider
from main import handle_args, main


class TestHandleArgs(unittest.TestCase):
    def test_cli_defaults_and_explicit_language_or_voice(self):
        from audiobook_generator.config.general_config import GeneralConfig

        self.assertFalse(GeneralConfig().auto_language)
        for flags, language, voice, auto in (
            ([], "en-US", None, True),
            (["--language=en-US"], "en-US", None, False),
            (["--language", "zh-TW"], "zh-TW", None, False),
            (["--voice_name", "zh-CN-YunxiNeural"], "en-US", "zh-CN-YunxiNeural", False),
        ):
            with self.subTest(flags=flags), patch("sys.argv", ["program", "book.epub", "--preview", *flags]):
                config = handle_args()
                self.assertEqual((config.tts, config.log), ("edge", "INFO"))
                self.assertEqual((config.language, config.voice_name, config.auto_language), (language, voice, auto))

    def test_intermixed_paths_and_option_values(self):
        argv = ["program", "book.epub", "--language", "zh-TW", "--json", "out", "--filename_template", "Notes"]
        with patch("sys.argv", argv):
            config = handle_args()
        self.assertEqual((config.input_file, config.output_folder), ("book.epub", "out"))
        self.assertEqual((config.language, config.filename_template), ("zh-TW", "Notes"))
        self.assertTrue(config.json)

    def test_literal_paths_after_separator(self):
        for literal in ("--json", "--version"):
            for prefix in ([], ["book.epub"]):
                argv = ["program", *prefix, "--preview", "--", literal]
                with self.subTest(argv=argv), patch("sys.argv", argv):
                    config = handle_args()
                    self.assertFalse(config.json)
                    self.assertEqual(config.input_file, "book.epub" if prefix else literal)
                    self.assertEqual(config.output_folder, literal if prefix else None)

    def test_intermixed_usage_errors(self):
        for flags in (["--filename_template", "--", "out"], ["out", "--", "--version"]):
            with (
                self.subTest(flags=flags),
                patch("sys.argv", ["program", "book.epub", "--json", *flags]),
                patch("sys.stdout", new_callable=io.StringIO) as out,
                patch("sys.stderr"),
                self.assertRaises(SystemExit) as raised,
            ):
                handle_args()
            self.assertEqual(raised.exception.code, 2)
            self.assertEqual(out.getvalue(), "")

    def test_log_level_spellings_ignore_case(self):
        for flag in ("--log-level", "--log"):
            with self.subTest(flag=flag), patch("sys.argv", ["program", "book.epub", "out", flag, "dEbUg"]):
                self.assertEqual(handle_args().log, "DEBUG")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "opaque-MixedCase-CANARY"})
    def test_invalid_log_level_never_echoes_the_argument(self):
        for flag in ("--log", "--log-level"):
            with (
                self.subTest(flag=flag),
                patch("sys.argv", ["program", "book.epub", flag, os.environ["OPENAI_API_KEY"]]),
                patch("sys.stderr", new_callable=io.StringIO) as err,
            ):
                with self.assertRaises(SystemExit) as raised:
                    main()
                self.assertEqual(raised.exception.code, 2)
                self.assertNotIn("canary", err.getvalue().lower())
                self.assertIn("critical", err.getvalue().lower())

    @patch.dict(os.environ, {"GEMINI_API_KEY": "opaque-CANARY"}, clear=True)
    def test_stderr_filters_usage_errors_and_discovery_prints(self):
        with (
            patch("sys.argv", ["program", "--tts", "opaque-CANARY"]),
            patch("sys.stderr", new_callable=io.StringIO) as err,
            self.assertRaises(SystemExit) as raised,
        ):
            main()
        self.assertEqual(raised.exception.code, 2)
        self.assertNotIn("CANARY", err.getvalue())
        with (
            patch("sys.argv", ["program", "--list_voices", "--json", "--tts", "gemini"]),
            patch("sys.stdout", new_callable=io.StringIO) as out,
            patch("sys.stderr", new_callable=io.StringIO) as err,
            patch("audiobook_generator.cli.get_provider_spec") as spec,
        ):
            def discover(config):
                print("provider opaque-CANARY")
                print("Authorization: Basic CANARY", file=sys.stderr)
                print("Authorization:", "Bearer", "CANARY", file=sys.stderr)
                print("flushed Authorization:", "ApiKey", "CANARY", end="", flush=True)
                self.assertIn("flushed", err.getvalue())
                print("last part", end="")
                return []

            spec.return_value.list_voices.side_effect = discover
            self.assertEqual(main(), 0)
            self.assertEqual(json.loads(out.getvalue())["voices"], [])
            self.assertIn("provider [redacted]", err.getvalue())
            self.assertIn("last part", err.getvalue())
            self.assertNotIn("CANARY", err.getvalue())

    @patch.dict(os.environ, {"GEMINI_API_KEY": "opaque-CANARY"}, clear=True)
    def test_json_preview_filters_credentials_without_rewriting_the_book_or_settings(self):
        args = ["program", "book.epub", "--tts", "gemini", "--language", "sk-SK", "--log", "DEBUG",
                "--voice_name", "opaque-CANARY", "--model_name", "opaque-CANARY", "--preview", "--json"]
        with (
            patch("sys.argv", args),
            patch("sys.stdout", new_callable=io.StringIO) as out,
            patch("sys.stderr", new_callable=io.StringIO) as err,
            patch("audiobook_generator.core.audiobook_generator.get_book_parser") as factory,
        ):
            parser = factory.return_value
            parser.get_book_title.return_value = "Book opaque-CANARY"
            parser.get_book_author.return_value = "Author"
            parser.get_book_cover.return_value = None
            parser.get_chapters.return_value = [("Title", "Contents")]

            def inspect(config):
                self.assertEqual(config.voice_name, "opaque-CANARY")
                logging.getLogger("audiobook_generator.synthesis").debug(
                    "Edge chunk=1/3 key=opaque-CANARY", extra={"chapter_idx": 5, "synthesis_event": True},
                )
                logging.getLogger("httpx").debug("private request body")
                return parser

            factory.side_effect = inspect
            self.assertEqual(main(), 0, err.getvalue())
            data = json.loads(out.getvalue())
            self.assertEqual(data["book_title"], "Book opaque-CANARY")
            self.assertEqual(data["language"], "sk-SK")
            self.assertEqual((data["voice_name"], data["model_name"]), ("[redacted]", "[redacted]"))
            self.assertIn("chapter=5 Edge chunk=1/3", err.getvalue())
            self.assertNotIn("private request body", err.getvalue())
            self.assertNotIn("CANARY", err.getvalue())

    @patch.dict(os.environ, clear=True)
    @patch("audiobook_generator.cli.AudiobookGenerator")
    @patch("subprocess.run")
    def test_doctor_json(self, run, generator):
        run.return_value.returncode = 0
        run.return_value.stdout = b'{"streams": [{"codec_name": "pcm_s16le"}]}'
        with patch("sys.argv", ["program", "--json", "--doctor"]), patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main(), 0)
            self.assertEqual(json.loads(out.getvalue()), {
                "ok": True, "ffmpeg": True, "ffprobe": True,
                "python": {"version": ".".join(map(str, sys.version_info[:3])), "minimum": "3.11.5", "ok": True},
            })
        generator.assert_not_called()
        self.assertEqual([c.args[0][:2] for c in run.call_args_list], [["ffmpeg", "-version"], ["ffprobe", "-v"]])
        self.assertTrue(all(c.kwargs["timeout"] == 5 for c in run.call_args_list))

    @patch("audiobook_generator.cli.get_supported_tts_providers", side_effect=AssertionError)
    @patch("sys.version_info", (3, 11, 4))
    @patch("sys.argv", ["program", "--doctor", "--json"])
    @patch("subprocess.run")
    def test_doctor_old_python_without_provider_discovery(self, run, providers):
        run.return_value.returncode = 0
        run.return_value.stdout = b'{"streams": [{"codec_name": "pcm_s16le"}]}'
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main(), 1)
        data = json.loads(out.getvalue())
        self.assertFalse(data["ok"])
        self.assertFalse(data["python"]["ok"])

    def test_doctor_failure_and_usage(self):
        for flags in (["--preview"], ["--list_voices"], ["a", "b"], ["--tts", "azure"], ["--output_text"]):
            with patch("sys.argv", ["program", "--doctor", *flags]), patch("sys.stderr"), self.assertRaises(SystemExit) as exc:
                main()
            self.assertEqual(exc.exception.code, 2)
        for flags in ([], ["--json"]):
            with (
                patch("sys.argv", ["program", "--doctor", *flags]),
                patch("subprocess.run", side_effect=[PermissionError("/secret"), subprocess.TimeoutExpired("/secret", 5)]),
                patch("sys.stdout", new_callable=io.StringIO) as out,
            ):
                self.assertEqual(main(), 1)
                self.assertNotIn("/secret", out.getvalue())
                if flags:
                    data = json.loads(out.getvalue())
                    self.assertFalse(data["ok"] or data["ffmpeg"] or data["ffprobe"])
                else:
                    self.assertIn("PATH", out.getvalue())

    @patch("importlib.metadata.version", side_effect=metadata.PackageNotFoundError)
    def test_version(self, version):
        for flags in (["--version"], ["--tts", "edge", "--version"]):
            with (
                self.subTest(flags=flags),
                patch("sys.argv", ["program", *flags]),
                patch("sys.stdout", new_callable=io.StringIO) as out,
            ):
                with self.assertRaises(SystemExit) as raised:
                    main()
                self.assertEqual(raised.exception.code, 0)
                self.assertRegex(out.getvalue(), r"^epub-to-audiobook \d+\.")

    @patch("importlib.metadata.version", return_value="1.2.3")
    def test_version_json(self, version):
        for flags in (["--json", "--version"], ["--version", "--json"]):
            with (
                self.subTest(flags=flags),
                patch("sys.argv", ["program", *flags]),
                patch("sys.stdout", new_callable=io.StringIO) as out,
                patch("audiobook_generator.cli.get_supported_tts_providers") as providers,
            ):
                with self.assertRaises(SystemExit) as raised:
                    main()
                self.assertEqual(raised.exception.code, 0)
                self.assertEqual(json.loads(out.getvalue()), {"schema_version": 1, "version": "1.2.3"})
                providers.assert_not_called()

    def test_json_help_goes_to_stderr(self):
        for flags in (["--json", "--version", "--help"], ["--json", "--help"], ["-h", "--doctor", "--json"]):
            with (
                self.subTest(flags=flags),
                patch("sys.argv", ["program", *flags]),
                patch("sys.stdout", new_callable=io.StringIO) as out,
                patch("sys.stderr", new_callable=io.StringIO) as err,
            ):
                with self.assertRaises(SystemExit) as raised:
                    main()
                self.assertEqual(raised.exception.code, 0)
                self.assertEqual(out.getvalue(), "")
                self.assertIn("--help", err.getvalue())

    @patch("sys.argv", ["program", "--help", "--", "--json"])
    def test_json_after_separator_does_not_redirect_help(self):
        with patch("sys.stdout", new_callable=io.StringIO) as out, self.assertRaises(SystemExit) as raised:
            main()
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("--help", out.getvalue())

    @patch("sys.argv", ["program", "--version", "--json", "--doc"])
    def test_abbreviated_doctor_rejected_with_version(self):
        with (
            patch("sys.stdout", new_callable=io.StringIO) as out,
            patch("sys.stderr"),
            self.assertRaises(SystemExit) as raised,
        ):
            main()
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(out.getvalue(), "")

    def test_json_conversion_failure(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("sys.argv", ["program", str(Path(folder, "missing.epub")), folder, "--json"]),
            patch("sys.stdout", new_callable=io.StringIO) as out,
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            self.assertEqual(main(), 1)
            data = json.loads(out.getvalue())
            self.assertEqual(data["exit_code"], 1)
            self.assertFalse(data["ok"])
            self.assertTrue(data["errors"])
            self.assertIsNone(data["manifest"])
            self.assertEqual(data["diagnostics"], [
                dict(code="planning_failed", stage="planning", retryable=False, chapter_idx=None, subcode="unsupported_input")
            ])

    def test_json_preview_book_errors(self):
        from tests.quality.books import write_book

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_book(root / "book.epub")
            (root / "bad.epub").write_bytes(b"private-content")
            (root / "book.txt").touch()
            rules = root / "rules.txt"
            rules.write_text("[private-content==replacement", encoding="utf-8")
            binary_rules = root / "binary.txt"
            binary_rules.write_bytes(b"\xffprivate-content")
            for name, flags, subcode in (
                ("bad.epub", [], "invalid_epub"),
                ("missing.epub", [], "unsupported_input"),
                ("book.txt", [], "unsupported_input"),
                ("book.epub", ["--search_and_replace_file", str(rules)], None),
                ("book.epub", ["--search_and_replace_file", str(binary_rules)], None),
            ):
                with (
                    self.subTest(name=name, flags=flags),
                    patch("sys.argv", ["program", str(root / name), folder, "--preview", "--json", *flags]),
                    patch("sys.stdout", io.StringIO()) as out,
                    patch("sys.stderr", io.StringIO()) as err,
                ):
                    self.assertEqual(main(), 1, err.getvalue())
                    expected = dict(code="planning_failed", stage="planning", retryable=False, chapter_idx=None)
                    if subcode:
                        expected["subcode"] = subcode
                    data = json.loads(out.getvalue())
                    self.assertEqual(data["diagnostics"], [expected])
                    self.assertEqual(data["errors"], ["Conversion failed"])
                    self.assertNotIn("private-content", out.getvalue())

    def test_failed_conversion_has_no_stale_manifest(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, ".eta_manifest.json").write_text("{}")
            for output in (folder, str(Path(folder, "x" * 5000))):
                with (
                    self.subTest(output=output[:50]),
                    patch("sys.argv", ["program", str(Path(folder, "missing.epub")), output, "--json"]),
                    patch("sys.stdout", new_callable=io.StringIO) as out,
                ):
                    self.assertEqual(main(), 1)
                    self.assertIsNone(json.loads(out.getvalue())["manifest"])

    @patch("sys.argv", ["program", "--list_voices", "--json", "--tts", "gemini"])
    @patch("audiobook_generator.cli.get_provider_spec")
    def test_voice_fields_and_failure(self, spec):
        discover = spec.return_value.list_voices
        discover.return_value = [
            {"id": "v1", "token": "sk-CANARY", "extra": 1}, {"id": "v2", "name": " "},
            None, {"id": 1}, {"id": " "}, {"id": "bad", "name": ["sk-CANARY"]},
        ]
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main(), 0)
            self.assertEqual(json.loads(out.getvalue())["voices"], [
                {"id": "v1", "name": "v1"}, {"id": "v2", "name": "v2"},
            ])
        discover.side_effect = RuntimeError("sk-CANARY")
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main(), 1)
            self.assertEqual(json.loads(out.getvalue()), {
                "schema_version": 1, "ok": False, "tts": "gemini", "error": "voice_discovery_failed",
            })

    @patch.dict(os.environ, {"PIPER_HOST": ""})
    def test_piper_invalid_model_fails_during_planning(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("audiobook_generator.core.audiobook_generator.get_book_parser") as parser,
            patch("audiobook_generator.tts_providers.piper_tts_provider.requests.get") as download,
        ):
            for flags in (["--preview"], []):
                args = ["program", "book.epub", folder, "--tts", "piper", "--json",
                        "--model_name", "libritts_r", *flags]
                with self.subTest(flags=flags), patch("sys.argv", args), patch("sys.stdout", io.StringIO()) as out:
                    self.assertEqual(main(), 1)
                    data = json.loads(out.getvalue())
                    self.assertEqual(data["diagnostics"], [dict(
                        code="planning_failed", stage="planning", retryable=False,
                        subcode="invalid_model", chapter_idx=None,
                    )])
            with (
                patch("sys.argv", ["program", "book.epub", "--tts", "piper", "--preview",
                                   "--voice_name", "en_US-lessac-medium"]),
                patch("sys.stderr", io.StringIO()) as err,
            ):
                self.assertEqual(main(), 1)
                self.assertIn("--model_name", err.getvalue())
                self.assertIn("--list_voices", err.getvalue())
            parser.return_value.get_chapters.assert_not_called()
            download.assert_not_called()

    @patch.dict(os.environ, {"PIPER_HOST": ""})
    def test_piper_model_discovery_round_trip(self):
        from audiobook_generator.tts_providers import piper_tts_provider as piper
        from audiobook_generator.tts_providers.registry import get_provider_spec

        args = ["program", "--tts", "piper", "--language", "en-US"]
        with (
            patch("sys.argv", [*args, "--list_voices", "--json"]),
            patch("sys.stdout", io.StringIO()) as out,
            patch("sys.stderr", io.StringIO()) as err,
        ):
            self.assertEqual(main(), 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["schema_version"], 1)
        self.assertNotIn("--model_name", err.getvalue())
        voices = piper.get_piper_supported_voices("en_US")
        self.assertIn("lessac", voices)
        models = [
            f"en_US-{voice}-{quality}"
            for voice in voices
            for quality in piper.get_piper_supported_qualities("en_US", voice)
        ]
        self.assertEqual(data["voices"], [{"id": model, "name": model} for model in models])
        model = data["voices"][0]["id"]
        with patch("sys.argv", [*args, "book.epub", "out", "--model_name", model]):
            config = handle_args()
        self.assertEqual(config.model_name, model)
        self.assertEqual(get_provider_spec("piper").list_voices(config), [
            {"id": voice, "name": voice} for voice in voices
        ])
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, {"PIPER_MODEL_DIR": folder}),
            patch.object(piper.requests, "get") as download,
        ):
            path = Path(folder, f"{model}.onnx")
            path.touch()
            path.with_suffix(".onnx.json").touch()
            provider = piper.PiperTTSProvider(config)
            provider.validate_config()
            self.assertEqual(provider.download_voice_model(), path)
            download.assert_not_called()

    def test_piper_discovery_model_hint(self):
        with (
            patch("sys.argv", ["program", "--tts", "piper", "--list_voices"]),
            patch("sys.stdout", io.StringIO()) as out,
            patch("sys.stderr", io.StringIO()) as err,
        ):
            self.assertEqual(main(), 0)
        models = out.getvalue().splitlines()
        self.assertIn("en_US-lessac-medium", models)
        self.assertIn(f"--model_name {models[0]}", err.getvalue())
        self.assertNotIn("--model_name", out.getvalue())

    def test_piper_child_stdout_isolated(self):
        from tests.audiobook_generator.server.helpers import synthetic

        with tempfile.TemporaryDirectory() as folder:
            book = Path(folder, "sample.epub")
            book.write_bytes(synthetic())
            model = book.with_suffix(".onnx")
            model.touch()
            fake = book.with_suffix(".py")
            fake.write_text("""
import sys, wave
print("Piper noise")
with wave.open(sys.argv[sys.argv.index("-f") + 1], "wb") as out:
    out.setparams((1, 2, 16000, 0, "NONE", ""))
    out.writeframes(bytes(32000))
""")
            script = """
import sys
from audiobook_generator.tts_providers.piper_tts_provider import PiperTTSProvider
from main import main
fake = sys.argv.pop(1)
original = PiperTTSProvider._build_local_cmd
def command(*args):
    exe, *options = original(*args)
    return [exe, fake, *options]
PiperTTSProvider._build_local_cmd = command
raise SystemExit(main())
"""
            env = os.environ.copy()
            env.pop("PIPER_HOST", None)
            result = subprocess.run(
                [sys.executable, "-c", script, str(fake), str(book), folder, "--json", "--tts", "piper",
                 "--piper_path", sys.executable, "--model_name", str(model), "--chapter_end", "1"],
                capture_output=True, env=env, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)["ok"])

    def test_json_discovery(self):
        for flag in ("--list_providers", "--list_voices"):
            with patch("sys.argv", ["program", flag, "--json", "--tts", "gemini"]), patch(
                "sys.stdout", new_callable=io.StringIO
            ) as out:
                self.assertEqual(main(), 0)
                data = json.loads(out.getvalue())
                self.assertEqual(data["schema_version"], 1)
                if flag == "--list_providers":
                    self.assertTrue(next(p for p in data["providers"] if p["name"] == "gemini")["supports_list_voices"])
                else:
                    self.assertEqual(data["tts"], "gemini")
                    self.assertIn("Kore", [v["id"] for v in data["voices"]])

    @patch.dict(os.environ, clear=True)
    def test_discovered_formats_can_be_previewed_offline(self):
        from tests.quality.books import write_book

        with patch("sys.argv", ["program", "--list_providers", "--json"]), patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(main(), 0)
            providers = {item["name"]: item for item in json.loads(out.getvalue())["providers"]}
        self.assertEqual(set(providers), {"edge", "azure", "piper", "openai", "gemini"})
        self.assertIn("mp3", providers["azure"]["output_formats"])
        self.assertIn("audio-24khz-48kbitrate-mono-mp3", providers["azure"]["output_format_choices"])
        with tempfile.TemporaryDirectory() as folder:
            book = Path(folder, "book.epub")
            write_book(book)
            for name, spec in providers.items():
                self.assertTrue(spec["output_format_choices"])
                for value in spec["output_format_choices"]:
                    args = ["program", str(book), "--tts", name, "--preview", "--json", "--output_format", value]
                    if name == "piper":
                        args.extend(["--model_name", "en_US-lessac-medium"])
                    with (
                        self.subTest(name=name, value=value),
                        patch("sys.argv", args),
                        patch("sys.stdout", io.StringIO()) as stdout,
                        patch("sys.stderr", io.StringIO()) as stderr,
                    ):
                        self.assertEqual(main(), 0, stderr.getvalue())
                        self.assertEqual(json.loads(stdout.getvalue())["tts"], name)

    @patch("sys.argv", ["program", "--list_voices", "--json"])
    @patch("audiobook_generator.cli.get_provider_spec")
    def test_unsupported_discovery(self, spec):
        spec.return_value.list_voices = None
        self.assertEqual(main(), 2)

    def test_preview_arguments(self):
        for flags in ([], ["--json"]):
            with patch("sys.argv", ["program", "book.epub", "--preview", *flags]):
                config = handle_args()
                self.assertTrue(config.preview)
                self.assertEqual(config.json, bool(flags))
                self.assertIsNone(config.output_folder)

    def test_plain_preview_ignores_stale_implicit_manifest_but_resume_reads_it(self):
        from tests.quality.books import write_book

        with tempfile.TemporaryDirectory() as folder:
            book = Path(folder, "Book.epub")
            write_book(book)
            output = Path(folder, "Book_audiobook")
            output.mkdir()
            manifest = output / ".eta_manifest.json"
            manifest.write_text("invalid", encoding="utf-8")
            for flags, expected in (([], 0), (["--skip_existing"], 1)):
                with (
                    self.subTest(flags=flags),
                    patch("sys.argv", ["program", str(book), "--preview", "--json", *flags]),
                    patch("sys.stdout", new_callable=io.StringIO) as out,
                    patch("sys.stderr", new_callable=io.StringIO) as err,
                ):
                    self.assertEqual(main(), expected, err.getvalue())
                    self.assertEqual("chapters" in json.loads(out.getvalue()), expected == 0)
            self.assertEqual(manifest.read_text(encoding="utf-8"), "invalid")

    def test_implicit_text_export_cannot_replace_notes_after_an_earlier_export(self):
        from tests.quality.books import write_book

        with tempfile.TemporaryDirectory() as folder, patch("sys.stderr", io.StringIO()), patch("sys.stdout", io.StringIO()):
            book = Path(folder, "Book.epub")
            write_book(book, "ja")
            output = Path(folder, "Book_audiobook")
            args = ["program", str(book), "--preview", "--output_text", "--json"]
            with patch("sys.argv", args):
                self.assertEqual(main(), 0)
            notes = output / "Notes.txt"
            notes.write_text("my notes", encoding="utf-8")
            with patch("sys.argv", [*args, "--filename_template", "Notes"]):
                with self.assertRaises(SystemExit) as raised:
                    main()
                self.assertEqual(raised.exception.code, 2)
            self.assertEqual(notes.read_text(encoding="utf-8"), "my notes")
            with patch("sys.argv", ["program", str(book), "--skip_existing"]):
                self.assertEqual(handle_args().output_folder, str(output))
            with patch("sys.argv", ["program", str(book), str(output), "--output_text"]):
                self.assertEqual(handle_args().output_folder, str(output))

    def test_implicit_manifest_does_not_own_new_targets(self):
        from audiobook_generator.tts_providers.edge_tts_provider import EdgeTTSProvider
        from tests.quality.books import write_book
        from tests.test_utils import wav_tone

        def synthesize(text, path, tags):
            Path(path).write_bytes(wav_tone(80, 440).getvalue())

        def run(*flags, code=0):
            with (
                patch("sys.argv", ["program", str(book), "--json", *flags]),
                patch("sys.stdout", new_callable=io.StringIO) as out,
                patch("sys.stderr", new_callable=io.StringIO) as err,
            ):
                self.assertEqual(main(), code, err.getvalue())
                data = json.loads(out.getvalue())
                if "--preview" in flags:
                    self.assertEqual(data["skipped_chapters"], [])
                else:
                    self.assertEqual(data["ok"], code == 0)
                if code:
                    self.assertIn("explicit", err.getvalue())

        with tempfile.TemporaryDirectory() as folder, patch.object(
            EdgeTTSProvider, "text_to_speech", side_effect=synthesize
        ) as speak:
            book = Path(folder, "Book.epub")
            write_book(book, "ja")
            output = Path(folder, "Book_audiobook")
            run()
            manifest = output / ".eta_manifest.json"
            original = manifest.read_bytes()
            notes = output / "Notes.mp3"
            notes.write_bytes(b"personal")
            flags = ["--filename_template", "Notes"]
            run(*flags, "--preview", "--skip_existing")
            for extra in ([], ["--skip_existing"]):
                run(*flags, *extra, code=1)
                self.assertEqual(notes.read_bytes(), b"personal")
                self.assertEqual(manifest.read_bytes(), original)
            self.assertEqual(speak.call_count, 1)
            run(str(output), *flags)
            self.assertNotEqual(notes.read_bytes(), b"personal")

    def test_default_output_preview_export_and_resume(self):
        from audiobook_generator.tts_providers.edge_tts_provider import EdgeTTSProvider
        from tests.quality.books import write_book
        from tests.test_utils import wav_tone

        def synthesize(text, path, tags):
            Path(path).write_bytes(wav_tone(80, 440).getvalue())

        with tempfile.TemporaryDirectory() as folder:
            book = Path(folder, "My.Book.epub")
            write_book(book)
            original = book.read_bytes()
            output = Path(folder, "My.Book_audiobook")
            args = ["program", str(book)]
            with (
                patch("sys.argv", [*args, "--preview"]),
                patch("sys.stderr", new_callable=io.StringIO) as err,
                patch("audiobook_generator.cli.generate_unique_log_path", side_effect=AssertionError),
            ):
                self.assertEqual(main(), 0, err.getvalue())
                self.assertRegex(err.getvalue(), r"(?m)^\d\d:\d\d:\d\d INFO Book title:")
            self.assertEqual(list(Path(folder).iterdir()), [book])
            with patch.object(EdgeTTSProvider, "text_to_speech", side_effect=synthesize) as speak:
                for flags in (["--preview", "--output_text"], [], ["--preview", "--skip_existing"],
                              ["--language", "en-US", "--skip_existing"]):
                    with (
                        self.subTest(flags=flags),
                        patch("sys.argv", [*args, "--json", *flags]),
                        patch("sys.stdout", new_callable=io.StringIO) as out,
                        patch("sys.stderr", new_callable=io.StringIO) as err,
                    ):
                        self.assertEqual(main(), 0, err.getvalue())
                        data = json.loads(out.getvalue())
                        if "--output_text" in flags:
                            speak.assert_not_called()
                            self.assertEqual(len(list(output.glob("*.txt"))), 3)
                        elif "--skip_existing" in flags:
                            self.assertEqual(data["skipped_chapters"], [1, 2, 3])
                        else:
                            self.assertEqual(data["output_folder"], str(output))
                            self.assertEqual(data["completed_chapters"], [1, 2, 3])
                self.assertEqual(speak.call_count, 3)
            self.assertEqual(book.read_bytes(), original)

    def test_implicit_destination_rejects_unrelated_files_and_symlinks(self):
        with tempfile.TemporaryDirectory() as folder:
            book = Path(folder, "Book.epub")
            output = Path(folder, "Book_audiobook")
            output.mkdir()
            saved = output / "keep.txt"
            saved.write_text("original", encoding="utf-8")
            with patch("sys.argv", ["program", str(book)]), patch("sys.stderr", io.StringIO()) as err:
                with self.assertRaises(SystemExit) as raised:
                    handle_args()
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("explicit", err.getvalue())
                self.assertIn("Book_audiobook", err.getvalue())
                self.assertIn("book.epub", err.getvalue())
            with patch("sys.argv", ["program", str(book), str(output)]):
                self.assertEqual(handle_args().output_folder, str(output))
            self.assertEqual(saved.read_text(encoding="utf-8"), "original")
            saved.rename(output / "001.mp3")
            for flags in ([], ["--preview"]):
                with (
                    self.subTest(flags=flags),
                    patch("sys.argv", ["program", str(book), "--skip_existing", *flags]),
                    patch("sys.stderr", io.StringIO()) as err,
                ):
                    with self.assertRaises(SystemExit) as raised:
                        handle_args()
                    self.assertEqual(raised.exception.code, 2)
                    self.assertIn("explicit", err.getvalue())
            target = output.rename(Path(folder, "other"))
            try:
                output.symlink_to(target, target_is_directory=True)
            except OSError:
                self.skipTest("Directory symlinks unavailable")
            (target / ".eta.lock").touch()
            with patch("sys.argv", ["program", str(book), "--skip_existing"]), patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    handle_args()
                self.assertEqual(raised.exception.code, 2)

    @patch("sys.argv", ["program", "--preview", "--", "--doctor"])
    def test_doctor_after_separator_is_filename(self):
        self.assertEqual(handle_args().input_file, "--doctor")

    def test_invalid_preview_arguments(self):
        for args in (["--json"], ["--preview"], ["book.epub", ""], ["", "out"], ["--preview", "--list_voices", "--json"],
                     ["--list_providers", "--list_voices"], ["--preview", "--output_text"]):
            with self.subTest(args=args), patch("sys.argv", ["program", *args]), patch("sys.stderr"):
                with self.assertRaises(SystemExit):
                    handle_args()

    def test_logs_report_their_location_and_keep_debug_details(self):
        from tests.quality.books import write_book

        script = Path(__file__).resolve().parents[1] / "main.py"
        with tempfile.TemporaryDirectory() as folder:
            book = Path(folder, "book.epub")
            write_book(book)
            result = subprocess.run(
                [sys.executable, str(script), str(book), "--preview", "--output_text"],
                cwd=folder, capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            log, = Path(folder, "logs").glob("*.log")
            location = next(line.split("Log file: ", 1)[1] for line in result.stderr.splitlines() if "Log file: " in line)
            self.assertTrue(log.samefile(location))
            self.assertNotIn("audiobook_generator.py:", result.stderr)
            self.assertIn("audiobook_generator.py:", log.read_text(encoding="utf-8"))

    @patch.dict(os.environ, clear=True)
    def test_conversion_requires_credentials_at_provider_creation(self):
        for tts, error in (("azure", ValueError), ("openai", OpenAIError), ("gemini", ValueError)):
            with self.subTest(tts=tts), patch("sys.argv", ["program", "book.epub", "out", "--tts", tts]):
                config = handle_args()
                with self.assertRaisesRegex(error, "KEY"):
                    get_tts_provider(config)

    @patch.dict(os.environ, clear=True)
    def test_keyless_preview(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("audiobook_generator.core.audiobook_generator.get_book_parser") as factory,
            patch("audiobook_generator.cli.generate_unique_log_path", return_value=Path(folder) / "test.log") as log,
            patch("audiobook_generator.cli.setup_logging") as setup,
        ):
            parser = factory.return_value
            parser.get_book_title.return_value = "Book"
            parser.get_book_author.return_value = "Author"
            parser.get_book_cover.return_value = None
            title = "第二章 · What’s next?"
            parser.get_chapters.return_value = [("One", "Hello"), (title, "World!")]
            for tts, kind, pause in (
                ("azure", "estimated", " @BRK#"),
                ("openai", "unknown", "   "),
                ("gemini", "unknown", "   "),
                ("edge", "free", " @BRK#"),
                ("piper", "free", ". "),
            ):
                model_args = ["--model_name", "en_US-lessac-medium"] if tts == "piper" else []
                args = ["program", "book.epub", folder, "--preview", "--tts", tts, *model_args]
                with self.subTest(tts=tts), patch("sys.argv", args):
                    self.assertEqual(main(), 0)
                    parser.get_chapters.assert_called_with(pause)
                for output in ([], [folder]):
                    log.reset_mock()
                    setup.reset_mock()
                    with (
                        self.subTest(tts=tts, output=output),
                        patch("sys.argv", ["program", "book.epub", *output, "--tts", tts, *model_args,
                                           "--preview", "--json", "--chapter_start", "2"]),
                        patch("sys.stdout", new_callable=io.StringIO) as stdout,
                        patch("sys.stderr", new_callable=io.StringIO) as stderr,
                    ):
                        self.assertEqual(main(), 0, stderr.getvalue())
                        log.assert_not_called()
                        setup.assert_not_called()
                        self.assertIn("Book title: Book", stderr.getvalue())
                        self.assertTrue(stdout.getvalue().isascii())
                        data = json.loads(stdout.getvalue())
                        cost = data.pop("cost_estimate")
                        self.assertEqual(cost["kind"], kind)
                        self.assertEqual(cost["amount"], {"estimated": 0.016, "free": 0.0, "unknown": None}[kind])
                        self.assertEqual(bool(cost["note"]), kind == "unknown")
                        self.assertEqual(data.pop("language"), "en-US")
                        voice = data.pop("voice_name")
                        model = data.pop("model_name")
                        if tts == "openai":
                            self.assertEqual((voice, model), ("alloy", "gpt-4o-mini-tts"))
                        self.assertEqual(data, dict(
                            schema_version=1, skipped_count=0, skipped_chapters=[], billable_count=1, billable_chars=6,
                            book_title="Book", book_author="Author", tts=tts, chapter_start=2, chapter_end=2,
                            book_language=None, language_source=None, suggested_language=None,
                            declared_language=None, book_language_warning=None,
                            total_chapters=2, selected_chapters=1, total_chars=6,
                            chapters=[dict(idx=2, title=title, char_count=6, action="synthesize")],
                        ))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_voice_listing_skips_conversion_and_logging(self):
        with (
            patch("audiobook_generator.cli.generate_unique_log_path") as log,
            patch("audiobook_generator.cli.setup_logging") as setup,
            patch("audiobook_generator.cli.AudiobookGenerator") as generator,
            patch("builtins.print") as output,
        ):
            for flags in ([], ["--preview"]):
                with patch("sys.argv", ["program", "--tts", "gemini", *flags, "--list_voices"]):
                    output.reset_mock()
                    self.assertEqual(main(), 0)
                    output.assert_any_call("Kore")
            log.assert_not_called()
            setup.assert_not_called()
            generator.assert_not_called()

    def test_compatible_listing(self):
        with patch("sys.argv", ["program", "--tts", "openai", "--openai_preset", "kokoro",
                                "--openai_base_url", "http://localhost/v1", "--list_voices"]):
            config = handle_args()
        self.assertTrue(config.list_voices)
        self.assertIsNone(config.input_file)
        self.assertIsNone(config.output_folder)
        self.assertEqual(config.openai_preset, "kokoro")
        self.assertEqual(config.openai_base_url, "http://localhost/v1")
        config.openai_base_url = "https://user@host"
        with patch("sys.stderr"):
            self.assertEqual(main(config), 1)

    def test_max_chapter_chars(self):
        argv = ["program", "book.epub", "out", "--json"]
        with patch("sys.argv", argv):
            self.assertIsNone(handle_args().max_chapter_chars)
        with patch("sys.argv", argv + ["--max_chapter_chars", "100"]):
            self.assertEqual(handle_args().max_chapter_chars, 100)
        for value in ("0", "-1", "99", "100.5"):
            with self.subTest(value=value), patch("sys.argv", argv + ["--max_chapter_chars", value]):
                with self.assertRaises(SystemExit) as error:
                    handle_args()
                self.assertEqual(error.exception.code, 2)

    # Test azure arguments
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--tts', 'azure'])
    def test_azure_args(self):
        config = handle_args()
        self.assertEqual(config.tts, 'azure')
        self.assertIsNone(config.filename_template)
        self.assertFalse(config.remove_urls)
        self.assertFalse(config.output_m4b)
        self.assertEqual(config.caption_mode, 'keep')
        self.assertEqual(config.footnote_mode, 'keep')
        self.assertEqual(config.zh_convert, 'none')

    @patch('sys.argv', [
        'program', 'input_file.epub', 'output_folder', '--remove_urls',
        '--caption_mode', 'remove', '--footnote_mode', 'inline', '--zh_convert', 't2s', '--filename_template', '{idx:04d} - {title}',
    ])
    def test_epub_cleanup_args(self):
        config = handle_args()
        self.assertEqual(config.filename_template, '{idx:04d} - {title}')
        self.assertTrue(config.remove_urls)
        self.assertEqual(config.caption_mode, 'remove')
        self.assertEqual(config.footnote_mode, 'inline')
        self.assertEqual(config.zh_convert, 't2s')

    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--output_m4b'])
    def test_output_m4b_arg(self):
        self.assertTrue(handle_args().output_m4b)

    # Test openai arguments
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--tts', 'openai'])
    def test_openai_args(self):
        config = handle_args()
        self.assertEqual(config.tts, 'openai')

    @patch('sys.argv', [
        'program', 'input_file.epub', 'output_folder', '--tts', 'piper',
        '--skip_existing', '--piper_noise_scale', '0.0', '--piper_noise_w_scale', '0.8',
    ])
    def test_resume_and_piper_noise_args(self):
        config = handle_args()
        self.assertTrue(config.skip_existing)
        self.assertEqual(config.piper_noise_scale, 0.0)
        self.assertEqual(config.piper_noise_w_scale, 0.8)

    # Test unsupported TTS provider
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--tts', 'unsupported_tts'])
    def test_unsupported_tts(self):
        with self.assertRaises(SystemExit):  # argparse exits with SystemExit on error
            handle_args()

    # Test missing required input_file argument
    @patch('sys.argv', ['program', '--tts', 'azure'])
    def test_missing_input_file(self):
        with self.assertRaises(SystemExit):
            handle_args()

    # Test invalid log level argument
    @patch('sys.argv', ['program', 'input_file.epub', 'output_folder', '--log', 'INVALID_LOG_LEVEL'])
    def test_invalid_log_level(self):
        with self.assertRaises(SystemExit):
            handle_args()


if __name__ == '__main__':
    unittest.main()
