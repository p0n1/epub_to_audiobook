import asyncio
import json
import os
import subprocess
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

from mutagen.id3 import ID3

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.core.cover_image import CoverImage
from audiobook_generator.tts_providers import piper_tts_provider as piper
from audiobook_generator.utils import docker_helper
from tests.test_utils import wav_tone


class TestPiperTtsProvider(unittest.TestCase):
    def setUp(self):
        environment = patch.dict("os.environ", {"PIPER_HOST": "", "PIPER_PORT": ""})
        environment.start()
        self.addCleanup(environment.stop)
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        directory = temp_dir.name
        self.executable = Path(directory) / "piper"
        self.executable.touch()
        self.executable.chmod(0o700)
        self.model_name = "en_US-lessac-medium"
        self.config = GeneralConfig(SimpleNamespace(
            piper_path=str(self.executable), model_name=self.model_name
        ))
        self.provider = piper.PiperTTSProvider(self.config)
        self.model_path = Path(directory) / f"{self.model_name}.onnx"
        self.metadata_path = self.model_path.with_suffix(".onnx.json")
        self.wav_path = Path(directory) / "chapter.wav"

    def test_unset_local_options_are_omitted(self):
        cmd = self.provider._build_local_cmd(self.model_path, self.wav_path)

        self.assertEqual(cmd, [str(self.executable), "--model", str(self.model_path), "-f", str(self.wav_path)])

    def test_local_noise_options_use_exact_flags_and_keep_zero(self):
        self.config.piper_noise_scale = 0.0
        self.config.piper_noise_w_scale = 0.8

        cmd = self.provider._build_local_cmd(self.model_path, self.wav_path)

        self.assertEqual(cmd[3:7], ["--noise_scale", "0.0", "--noise_w", "0.8"])

    def test_local_speaker_depends_on_model_metadata(self):
        self.config.piper_speaker = 0
        for speaker_count, expects_speaker in ((None, True), (1, False), (3, True)):
            with self.subTest(speaker_count=speaker_count):
                if speaker_count is not None:
                    self.metadata_path.write_text(json.dumps({"num_speakers": speaker_count}), encoding="utf-8")

                cmd = self.provider._build_local_cmd(self.model_path, self.wav_path)

                if expects_speaker:
                    self.assertEqual(cmd[3:5], ["--speaker", "0"])
                else:
                    self.assertNotIn("--speaker", cmd)

    def test_cjk_pause_punctuation(self):
        self.config.language = "zh-CN"
        with patch.object(self.provider, "_text_to_speech_local") as local:
            self.provider.text_to_speech("开头\n\n「好！」\n\n正文", "chapter.mp3", None)
        self.assertEqual(local.call_args.args[0], "开头。\n\n「好！」\n\n正文")

    def test_pause_replacement_preserves_line_breaks_for_both_backends(self):
        text = "One — two\nthree–four―five…six (seven)\r\neight"
        expected = "One; two\nthree; four; five; six; seven; \r\neight"
        with (
            self.assertLogs("audiobook_generator.synthesis", "DEBUG") as logs,
            patch.object(self.provider, "_text_to_speech_local") as local,
            patch.object(self.provider, "_text_to_speech_docker") as docker,
        ):
            self.provider.text_to_speech(text, "chapter.mp3", None)
            self.config.piper_path = None
            self.provider.text_to_speech(text, "chapter.mp3", None)

        local.assert_called_once_with(expected, "chapter.mp3", None)
        docker.assert_called_once_with(expected, "chapter.mp3", None)
        self.assertIn(f"Piper mode=local chars={len(expected)}", str(logs.output))
        self.assertIn(f"Piper mode=wyoming chars={len(expected)}", str(logs.output))
        self.assertNotIn("One", str(logs.output))
        self.assertEqual(self.provider.get_break_string(), ". ")

    def test_local_subprocess_failure_stops_conversion(self):
        failure = subprocess.CalledProcessError(1, ["piper"])
        with (
            patch.object(self.provider, "download_voice_model", return_value=self.model_path),
            patch.object(piper.subprocess, "run", side_effect=failure) as run,
            patch.object(piper.audio_io, "transcode_audio_file") as from_wav,
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                self.provider.text_to_speech("Hello world.", "chapter.mp3", None)

        self.assertEqual(run.call_args.kwargs, {"input": b"Hello world.", "check": True, "stdout": subprocess.DEVNULL})
        from_wav.assert_not_called()

    def test_local_mp3_export_preserves_tags_and_cover(self):
        output_file = self.wav_path.with_suffix(".mp3")
        target = self.wav_path.with_suffix(".bak")
        target.write_bytes(b"previous")
        output_file.symlink_to(target)
        cover = CoverImage(b"cover-image-bytes", "image/png")
        audio_tags = AudioTags("Chapter", "Author", "Book", 2, cover)

        def write_wav(cmd, *, input, check, stdout):
            self.assertEqual(stdout, subprocess.DEVNULL)
            with wave.open(cmd[-1], "wb") as wav:
                wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\0\0" * 800)

        with (
            patch.object(self.provider, "download_voice_model", return_value=self.model_path),
            patch.object(piper.subprocess, "run", side_effect=write_wav),
        ):
            self.provider._text_to_speech_local("Hello world.", str(output_file), audio_tags)

        tags = ID3(output_file)
        self.assertFalse(output_file.is_symlink())
        self.assertEqual(target.read_bytes(), b"previous")
        self.assertEqual(tags["TIT2"].text, ["Chapter"])
        self.assertEqual(tags["TPE1"].text, ["Author"])
        self.assertEqual(tags["TALB"].text, ["Book"])
        self.assertEqual(tags["TRCK"].text, ["2"])
        apic, = tags.getall("APIC")
        self.assertEqual(apic.data, cover.data)
        self.assertEqual(apic.mime, cover.mime)

    def test_download_uses_separate_model_and_metadata_files(self):
        model_response, metadata_response = MagicMock(), MagicMock()
        model_response.__enter__.return_value.iter_content.return_value = [b"model"]
        metadata_response.__enter__.return_value.iter_content.return_value = [b'{"num_speakers": 1}']
        base_url = f"{self.provider.base_voice_model_url}/en/en_US/lessac/medium"
        model_url = f"{base_url}/{self.model_name}.onnx?download=true"
        metadata_url = f"{base_url}/{self.model_name}.onnx.json?download=true"
        model_dir = self.executable.parent / "models"

        with (
            patch.dict("os.environ", {"PIPER_MODEL_DIR": str(model_dir)}),
            patch.object(piper.requests, "get", side_effect=[model_response, metadata_response]) as get,
        ):
            model_path = self.provider.download_voice_model()
            self.assertEqual(self.provider.download_voice_model(), model_path)

        metadata_path = model_path.with_suffix(".onnx.json")
        self.assertEqual(model_path, model_dir / f"{self.model_name}.onnx")
        self.assertEqual(model_path.read_bytes(), b"model")
        self.assertEqual(json.loads(metadata_path.read_bytes()), {"num_speakers": 1})
        self.assertEqual(get.call_args_list, [
            call(model_url, stream=True, timeout=60), call(metadata_url, stream=True, timeout=60)
        ])

        metadata_path.unlink()
        with (
            patch.dict("os.environ", {"PIPER_MODEL_DIR": str(model_dir)}),
            patch.object(piper.requests, "get", return_value=metadata_response) as get,
        ):
            self.assertEqual(self.provider.download_voice_model(), model_path)
        get.assert_called_once_with(metadata_url, stream=True, timeout=60)
        self.assertEqual(model_path.read_bytes(), b"model")
        self.assertTrue(metadata_path.is_file())

    def test_path_lookup_and_existing_local_onnx_model(self):
        self.config.piper_path = "piper-on-path"
        local_model = self.model_path.parent / "custom voice.onnx"
        local_model.touch()
        self.config.model_name = str(local_model)
        with (
            patch.object(piper.shutil, "which", return_value=str(self.executable)) as which,
            patch.object(piper.requests, "get") as get,
            patch.object(piper.subprocess, "run") as run,
            self.assertRaisesRegex(RuntimeError, "non-empty WAV"),
        ):
            self.provider.text_to_speech("Hello.", "chapter.mp3", None)
        which.assert_called_once_with("piper-on-path")
        self.assertEqual(run.call_args.args[0][:3], [str(self.executable), "--model", str(local_model)])
        get.assert_not_called()

    def test_local_model_validation(self):
        for model in (None, "", "libritts_r", "bad--medium", str(self.model_path)):
            self.config.model_name = model
            with self.subTest(model=model), self.assertRaisesRegex(
                piper.InvalidPiperModelError, r"lang-voice-quality.*epub-to-audiobook --tts piper --list_voices"
            ):
                self.provider.validate_config()
        self.model_path.touch()
        self.config.voice_name = "lessac"
        self.provider.validate_config()
        self.config.model_name = "en_US-libritts_r-medium"
        self.provider.validate_config()

    def test_voice_without_model_rejected_in_all_modes(self):
        self.config.voice_name = self.model_name
        self.config.model_name = None
        for path, host in (("piper", ""), ("", ""), ("piper", "remote")):
            self.config.piper_path = path
            with self.subTest(path=path, host=host), patch.dict(os.environ, {"PIPER_HOST": host}):
                with self.assertRaisesRegex(piper.InvalidPiperModelError, "--model_name.*--list_voices"):
                    self.provider.validate_config()

    def test_docker_requires_nonblank_model(self):
        self.config.piper_path = ""
        self.config.voice_name = None
        for model in (None, "", "   "):
            self.config.model_name = model
            with self.subTest(model=model), self.assertRaises(piper.InvalidPiperModelError):
                self.provider.validate_config()

    def test_custom_models_in_docker_and_wyoming(self):
        self.config.model_name = "custom-voice"
        with patch.dict(os.environ, {"PIPER_HOST": "remote"}):
            self.provider.validate_config()
            self.config.model_name = None
            self.provider.validate_config()
        self.config.piper_path = ""
        self.config.voice_name = "custom"
        self.config.model_name = "custom-voice"
        self.provider.validate_config()
        for control in ("\n", "\r", "\0", "\t"):
            self.config.model_name = "custom" + control + "voice"
            with self.subTest(control=control), self.assertRaises(piper.InvalidPiperModelError):
                self.provider.validate_config()

    def test_invalid_model_name_fails_before_downloading(self):
        with patch.object(piper.requests, "get") as get:
            for model in ("arbitrary", "bad--medium", "a-b-c-d", "a-b-../../file"):
                with self.subTest(model=model), self.assertRaisesRegex(ValueError, "lang-voice-quality"):
                    self.config.model_name = model
                    self.provider.download_voice_model()
        get.assert_not_called()

    def test_bare_command_uses_path_and_rejects_linked_child_output(self):
        workdir = self.executable.parent / "work"
        workdir.mkdir()
        (workdir / "piper").symlink_to(self.executable)
        self.config.piper_path = "piper"
        self.model_path.touch()
        self.config.model_name = str(self.model_path)
        original_dir = Path.cwd()
        self.addCleanup(os.chdir, original_dir)
        os.chdir(workdir)

        def child(cmd, **kwargs):
            self.assertEqual(cmd[0], str(self.executable))
            Path(cmd[-1]).symlink_to(self.wav_path)

        self.wav_path.write_bytes(b"external")
        with (
            patch.dict("os.environ", {"PATH": str(self.executable.parent)}),
            patch.object(piper.subprocess, "run", side_effect=child),
            patch.object(piper.audio_io, "transcode_audio_file") as decode,
            self.assertRaisesRegex(RuntimeError, "non-empty WAV"),
        ):
            self.provider.text_to_speech("Hello.", "chapter.mp3", None)
        decode.assert_not_called()
        self.assertEqual(self.wav_path.read_bytes(), b"external")

    def test_cancellation_discards_partial_model_in_default_cache(self):
        cancel = self.config._cancel_event = Event()
        response = MagicMock()
        home = self.executable.parent

        def download():
            yield b"first"
            cancel.set()
            yield b"second"

        response.__enter__.return_value.iter_content.return_value = download()
        with (
            patch.dict("os.environ", {"PIPER_MODEL_DIR": ""}),
            patch.object(Path, "home", return_value=home),
            patch.object(piper.requests, "get", return_value=response) as get,
            self.assertRaisesRegex(InterruptedError, "Conversion cancelled"),
        ):
            self.provider.download_voice_model()
        get.assert_called_once()
        cache = home / ".cache" / "epub_to_audiobook" / "piper"
        self.assertTrue(cache.is_dir())
        self.assertEqual(list(cache.iterdir()), [])

    def test_local_cancellation_terminates_child_and_does_not_export(self):
        cancel = self.config._cancel_event = Event()
        self.model_path.touch()
        self.config.model_name = str(self.model_path)
        process = MagicMock(returncode=None)
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("piper", 2), 0]

        def start_child(cmd, *, stdin, stdout):
            self.assertEqual(stdout, subprocess.DEVNULL)
            self.assertEqual(stdin.read(), b"Hello.")
            cancel.set()
            context = MagicMock()
            context.__enter__.return_value = process
            return context

        with (
            patch.object(piper.subprocess, "Popen", side_effect=start_child),
            patch.object(piper.audio_io, "transcode_audio_file") as export,
            self.assertRaisesRegex(InterruptedError, "Conversion cancelled"),
        ):
            self.provider.text_to_speech("Hello.", "chapter.mp3", None)
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.call_args_list, [call(timeout=2), call()])
        export.assert_not_called()

    def test_docker_ignores_partial_name_and_starts_labeled_container_with_defaults(self):
        self.config.piper_path = None
        self.config.piper_docker_image = "lscr.io/linuxserver/piper:latest"
        self.config.piper_noise_w_scale = 0.0
        other = MagicMock(status="running")
        other.name = "other-piper"
        docker_client = MagicMock()
        docker_client.containers.list.return_value = [other]

        with (
            patch.object(docker_helper, "get_docker_client", return_value=docker_client),
            patch.object(piper, "get_docker_client", return_value=docker_client),
            patch.object(piper, "wait_until_initialised"),
            patch.object(piper, "AsyncTcpClient", autospec=True) as tcp_client,
            patch.object(self.provider, "_export_audio") as export,
        ):
            tcp_client.return_value.read_event.side_effect = [
                SimpleNamespace(type="audio-chunk", payload=b"\0\0"),
                SimpleNamespace(type="audio-stop"),
            ]
            self.provider.text_to_speech("Hello world.", "chapter.mp3", None)

        docker_client.containers.list.assert_called_once_with(all=True, filters={"name": "piper"})
        other.remove.assert_not_called()
        docker_run = docker_client.containers.run
        docker_run.assert_called_once()
        self.assertEqual(docker_run.call_args.kwargs["name"], "piper")
        self.assertEqual(docker_run.call_args.kwargs["labels"], {"managed_by": "epub_to_audiobook"})
        environment = docker_run.call_args.kwargs["environment"]
        self.assertEqual({k: str(v) for k, v in environment.items() if k.startswith("PIPER_")}, {
            "PIPER_VOICE": self.model_name,
            "PIPER_SPEAKER": "0",
            "PIPER_NOISE": "0.667",
            "PIPER_NOISEW": "0.0",
            "PIPER_LENGTH": "1.0",
        })
        export.assert_called_once()
        self.assertEqual(export.call_args.args[1:], ("chapter.mp3", None, (22050, 2, 1)))

    def test_custom_docker_preserves_legacy_options_and_unset_defaults(self):
        self.config.piper_docker_image = "custom/piper"
        self.config.piper_noise_scale = 0.0
        self.config.piper_sentence_silence = 0.0
        for cli in (True, False):
            env = piper.piper_docker_environment(self.config, cli=cli)
            self.assertEqual(env["PIPER_NOISE"], "0.0")
            self.assertEqual(env["PIPER_NOISE_SCALE"], "0.0")
            self.assertEqual(env["PIPER_SENTENCE_SILENCE"], "0.0")
            self.assertNotIn("PIPER_NOISEW", env)
            self.assertEqual(env.get("PIPER_NOISE_W_SCALE"), "0.8" if cli else None)

    def test_docker_replaces_legacy_environment_and_wrong_image(self):
        self.config.piper_path = None
        self.config.piper_docker_image = "linuxserver/piper:latest"
        container = MagicMock(status="running", labels=piper.PIPER_DOCKER_LABELS)
        settings = {"Image": self.config.piper_docker_image, "Env": [
            f"PIPER_VOICE={self.model_name}", "PIPER_SPEAKER=0", "PIPER_NOISE_SCALE=0.667",
            "PIPER_NOISE_W_SCALE=0.8", "PIPER_LENGTH_SCALE=1.0", "PIPER_SENTENCE_SILENCE=0.2",
        ]}
        container.attrs = {"Config": settings}
        with (
            patch.object(piper, "get_container", return_value=container),
            patch.object(piper, "get_docker_client") as client,
            patch.object(piper, "wait_until_initialised"),
        ):
            self.provider._ensure_docker_container(None)
            container.remove.assert_called_once_with(force=True)
            run = client.return_value.containers.run
            env = run.call_args.kwargs["environment"]
            self.assertEqual(str(env["PIPER_NOISEW"]), "0.333")
            settings["Env"] = [f"{k}={v}" for k, v in env.items()]
            self.provider._ensure_docker_container(None)
            run.assert_called_once()
            settings["Image"] = "other/piper"
            self.provider._ensure_docker_container(None)
            self.assertEqual(run.call_count, 2)

    def test_remote_wyoming_uses_host_and_port_without_docker(self):
        self.config.output_format = "wav"
        for port, expected_port in (("12345", 12345), ("", 10200)):
            with (
                self.subTest(port=port),
                self.assertLogs("audiobook_generator.synthesis", "DEBUG") as logs,
                patch.dict("os.environ", {"PIPER_HOST": "piper.invalid", "PIPER_PORT": port}),
                patch.object(piper, "get_container") as docker,
                patch.object(piper, "get_docker_client") as docker_client,
                patch.object(piper, "AsyncTcpClient", autospec=True) as tcp_client,
            ):
                tcp_client.return_value.read_event.side_effect = [
                    SimpleNamespace(type="audio-start", data={"rate": 16000, "width": 16, "channels": 1}),
                    SimpleNamespace(type="audio-chunk", payload=b"\0\0"),
                    SimpleNamespace(type="audio-chunk", payload=b"\1\0"),
                    SimpleNamespace(type="audio-stop"),
                ]
                self.provider.text_to_speech("Hello.", str(self.wav_path), None)
            self.assertIn("Piper Wyoming received bytes=4", str(logs.output))
            self.assertNotIn("piper.invalid", str(logs.output))
            tcp_client.assert_called_once_with("piper.invalid", expected_port)
            docker.assert_not_called()
            docker_client.assert_not_called()
            with wave.open(str(self.wav_path), "rb") as audio:
                self.assertEqual(audio.readframes(2), b"\0\0\1\0")
                self.assertEqual(audio.getparams()[:3], (1, 2, 16000))

    def test_invalid_output_format_is_rejected(self):
        for fmt in ("../mp3", "pcm", "bogus", "mp3/../../tmp"):
            self.config.output_format = fmt
            with self.subTest(fmt=fmt), self.assertRaisesRegex(ValueError, "output format"):
                piper.PiperTTSProvider(self.config)

    def test_wyoming_rejects_unsupported_widths(self):
        for width in (1, 3, 4, 8, 17, 24, 32):
            with (
                self.subTest(width=width),
                patch.dict("os.environ", {"PIPER_HOST": "piper.invalid"}),
                patch.object(piper, "AsyncTcpClient", autospec=True) as client,
                self.assertRaisesRegex(ValueError, "sample width"),
            ):
                client.return_value.read_event.return_value = SimpleNamespace(type="audio-start", data={"width": width})
                self.provider.text_to_speech("Hello", str(self.wav_path), None)
            self.assertFalse(self.wav_path.exists())

    def test_local_truncated_wav_does_not_replace_output(self):
        def truncated(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(wav_tone(40000, 440).getvalue()[:44 + 32768 * 2])

        output = self.wav_path.with_suffix(".mp3")
        self.config.output_format = "mp3"
        output.write_bytes(b"original")
        with (
            patch.object(self.provider, "download_voice_model", return_value=self.model_path),
            patch.object(piper.subprocess, "run", side_effect=truncated),
            self.assertRaisesRegex(ValueError, "Truncated WAV"),
        ):
            self.provider.text_to_speech("Hello", str(output), None)
        self.assertEqual(output.read_bytes(), b"original")

    def test_local_header_only_wav_does_not_replace_output(self):
        def empty(cmd, **kwargs):
            with wave.open(cmd[-1], "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))

        self.wav_path.write_bytes(b"original")
        with (
            patch.object(self.provider, "download_voice_model", return_value=self.model_path),
            patch.object(piper.subprocess, "run", side_effect=empty),
            self.assertRaisesRegex(RuntimeError, "empty WAV"),
        ):
            self.provider.text_to_speech("Hello", str(self.wav_path), None)
        self.assertEqual(self.wav_path.read_bytes(), b"original")

    def test_wyoming_error_eof_and_empty_audio_are_conversion_errors(self):
        for event, message in (
            (SimpleNamespace(type="error", data={"reason": "voice unavailable"}), "Wyoming error.*voice unavailable"),
            (None, "connection closed before audio-stop"),
            (SimpleNamespace(type="audio-stop"), "returned empty audio"),
        ):
            with (
                self.subTest(event=event),
                patch.dict("os.environ", {"PIPER_HOST": "piper.invalid"}),
                patch.object(piper, "AsyncTcpClient", autospec=True) as tcp_client,
                patch.object(piper.audio_io, "export_pcm_file_to_audio") as export,
                self.assertRaisesRegex(RuntimeError, message),
            ):
                tcp_client.return_value.read_event.return_value = event
                self.provider.text_to_speech("Hello.", "chapter.mp3", None)
            tcp_client.return_value.read_event.assert_awaited_once()
            tcp_client.return_value.__aexit__.assert_awaited_once()
            export.assert_not_called()

    def test_wyoming_stalled_reads_time_out_or_are_cancelled(self):
        for cancel_read, error in ((False, TimeoutError), (True, InterruptedError)):
            with (
                self.subTest(cancel_read=cancel_read),
                patch.dict("os.environ", {"PIPER_HOST": "piper.invalid"}),
                patch.object(piper, "AsyncTcpClient", autospec=True) as tcp_client,
                patch.object(piper, "WYOMING_READ_TIMEOUT", 3 if cancel_read else 0.01),
                patch.object(piper.audio_io, "export_pcm_file_to_audio") as export,
            ):
                cancel = self.config._cancel_event = Event()

                async def stall(cancel=cancel, cancel_read=cancel_read):
                    if cancel_read:
                        cancel.set()
                    await asyncio.sleep(3600)

                tcp_client.return_value.read_event.side_effect = stall
                with self.assertRaises(error):
                    self.provider.text_to_speech("Hello.", "chapter.mp3", None)
            tcp_client.return_value.__aexit__.assert_awaited_once()
            export.assert_not_called()

    def test_docker_creation_is_serialized_across_providers(self):
        self.config.piper_docker_image = "linuxserver/piper"
        second_provider = piper.PiperTTSProvider(self.config)
        docker_client = MagicMock()
        container = MagicMock(status="running", labels=piper.PIPER_DOCKER_LABELS)
        container.attrs = {"Config": {"Image": self.config.piper_docker_image}}
        start = Barrier(2)
        creating = Event()
        release = Event()
        looked_up_twice = Event()

        def create(**kwargs):
            creating.set()
            self.assertTrue(release.wait(5))
            return container

        def lookup(name):
            if creating.is_set():
                looked_up_twice.set()
                return container if release.is_set() else None
            return None

        def check(provider):
            start.wait(5)
            provider.check_docker_values_match(None)

        docker_client.containers.run.side_effect = create
        with (
            patch.object(piper, "get_container", side_effect=lookup) as get_container,
            patch.object(piper, "get_docker_client", return_value=docker_client),
            patch.object(piper, "is_env_var_equal", return_value=True),
            patch.object(piper, "wait_until_initialised"),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            workers = [pool.submit(check, provider) for provider in (self.provider, second_provider)]
            try:
                self.assertTrue(creating.wait(5))
                self.assertFalse(looked_up_twice.wait(0.15))
            finally:
                release.set()
            for worker in workers:
                worker.result(timeout=5)
        self.assertEqual(get_container.call_count, 2)
        docker_client.containers.run.assert_called_once()
        container.remove.assert_not_called()

    def test_portuguese_voice_uses_latin_spelling(self):
        self.assertIn("tugão", piper.get_piper_supported_voices("pt_PT"))
        self.assertEqual(piper.get_piper_supported_qualities("pt_PT", "tugão"), ["medium"])

    def test_failed_docker_start_is_cleaned_up_and_can_be_retried(self):
        docker_client = MagicMock()
        first, second = MagicMock(), MagicMock()
        docker_client.containers.run.side_effect = [first, second]
        with (
            patch.object(piper, "get_container", return_value=None),
            patch.object(piper, "get_docker_client", return_value=docker_client),
            patch.object(piper, "wait_until_initialised", side_effect=[TimeoutError("not ready"), None]),
        ):
            with self.assertRaisesRegex(TimeoutError, "not ready"):
                self.provider.check_docker_values_match(None)
            self.assertFalse(self.provider.docker_values_checked)
            self.provider.check_docker_values_match(None)
        first.remove.assert_called_once_with(force=True)
        second.remove.assert_not_called()
        self.assertTrue(self.provider.docker_values_checked)

    def test_docker_rejects_unmanaged_piper_without_removing_it(self):
        self.config.piper_path = None
        for status, labels in (("running", None), ("exited", {"managed_by": "other"})):
            with self.subTest(status=status):
                container = MagicMock(status=status, labels=labels)
                container.name = "piper"
                docker_client = MagicMock()
                docker_client.containers.list.return_value = [container]
                with (
                    patch.object(docker_helper, "get_docker_client", return_value=docker_client),
                    patch.object(piper, "get_docker_client", return_value=docker_client),
                    patch.object(piper, "is_env_var_equal", return_value=False),
                    self.assertRaisesRegex(RuntimeError, "'piper' is unmanaged"),
                ):
                    self.provider.text_to_speech("Hello world.", "chapter.mp3", None)

                container.remove.assert_not_called()
                docker_client.containers.run.assert_not_called()
