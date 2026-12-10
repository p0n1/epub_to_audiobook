import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.tts_providers import piper_tts_provider as piper


class TestPiperTtsProvider(unittest.TestCase):
    def setUp(self):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        directory = temp_dir.name
        self.executable = Path(directory) / "piper"
        self.executable.touch()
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

    def test_pause_replacement_preserves_line_breaks_for_both_backends(self):
        text = "One — two\nthree–four―five…six (seven)\r\neight"
        expected = "One; two\nthree; four; five; six; seven; \r\neight"
        with (
            patch.object(self.provider, "_text_to_speech_local") as local,
            patch.object(self.provider, "_text_to_speech_docker") as docker,
        ):
            self.provider.text_to_speech(text, "chapter.mp3", None)
            self.config.piper_path = None
            self.provider.text_to_speech(text, "chapter.mp3", None)

        local.assert_called_once_with(expected, "chapter.mp3", None)
        docker.assert_called_once_with(expected, "chapter.mp3", None)
        self.assertEqual(self.provider.get_break_string(), ". ")

    def test_local_subprocess_failure_stops_conversion(self):
        failure = subprocess.CalledProcessError(1, ["piper"])
        with (
            patch.object(self.provider, "download_voice_model", return_value=self.model_path),
            patch.object(piper.subprocess, "run", side_effect=failure) as run,
            patch.object(piper.AudioSegment, "from_wav") as from_wav,
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                self.provider.text_to_speech("Hello world.", "chapter.mp3", None)

        self.assertEqual(run.call_args.kwargs, {"input": b"Hello world.", "check": True})
        from_wav.assert_not_called()

    def test_download_uses_separate_model_and_metadata_files(self):
        model_response, metadata_response = MagicMock(), MagicMock()
        model_response.__enter__.return_value.iter_content.return_value = [b"model"]
        metadata_response.__enter__.return_value.iter_content.return_value = [b'{"num_speakers": 1}']
        base_url = f"{self.provider.base_voice_model_url}/en/en_US/lessac/medium"
        model_url = f"{base_url}/{self.model_name}.onnx?download=true"
        metadata_url = f"{base_url}/{self.model_name}.onnx.json?download=true"

        with patch.object(piper.requests, "get", side_effect=[model_response, metadata_response]) as get:
            model_path = self.provider.download_voice_model()
            self.assertEqual(self.provider.download_voice_model(), model_path)

        metadata_path = model_path.with_suffix(".onnx.json")
        self.assertEqual(model_path, self.executable.parent / "espeak-ng-data" / "voices" / f"{self.model_name}.onnx")
        self.assertEqual(model_path.read_bytes(), b"model")
        self.assertEqual(json.loads(metadata_path.read_bytes()), {"num_speakers": 1})
        self.assertEqual(get.call_args_list, [call(model_url, stream=True), call(metadata_url, stream=True)])

        metadata_path.unlink()
        with patch.object(piper.requests, "get", return_value=metadata_response) as get:
            self.assertEqual(self.provider.download_voice_model(), model_path)
        get.assert_called_once_with(metadata_url, stream=True)
        self.assertEqual(model_path.read_bytes(), b"model")
        self.assertTrue(metadata_path.is_file())

    def test_docker_uses_defaults_for_none_and_preserves_explicit_zero(self):
        self.config.piper_path = None
        self.config.piper_noise_w_scale = 0.0

        with (
            patch.object(piper, "get_container", return_value=None),
            patch.object(piper, "get_docker_client") as docker_client,
            patch.object(piper, "wait_until_initialised"),
            patch.object(piper, "is_env_var_equal", return_value=True) as matches,
            patch.object(piper, "AsyncTcpClient", autospec=True) as tcp_client,
            patch.object(piper.AudioSegment, "export") as export,
        ):
            tcp_client.return_value.read_event.return_value = SimpleNamespace(type="audio-stop")
            self.provider.text_to_speech("Hello world.", "chapter.mp3", None)

        docker_run = docker_client.return_value.containers.run
        environment = docker_run.call_args.kwargs["environment"]
        for key, value in {
            "PIPER_SPEAKER": 0,
            "PIPER_NOISE_SCALE": 0.667,
            "PIPER_NOISE_W_SCALE": 0.0,
            "PIPER_LENGTH_SCALE": 1.0,
            "PIPER_SENTENCE_SILENCE": 0.2,
        }.items():
            self.assertEqual(environment[key], value)
            matches.assert_any_call(docker_run.return_value, key, str(value))
        export.assert_called_once_with("chapter.mp3", format="mp3")
