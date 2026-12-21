import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import wave
from contextlib import suppress
from pathlib import Path
from threading import Lock

import requests
from wyoming.client import AsyncTcpClient
from wyoming.tts import Synthesize

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core import audio_io
from audiobook_generator.core.audio_io import check_cancelled
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.core.diagnostics import InvalidPiperModelError
from audiobook_generator.core.synthesis_log import progress, with_chapter
from audiobook_generator.tts_providers.base_tts_provider import BaseTTSProvider
from audiobook_generator.utils.docker_helper import (
    get_container,
    get_container_env_value,
    get_docker_client,
    is_env_var_equal,
    remove_container,
    wait_until_initialised,
)
from audiobook_generator.utils.pauses import punctuate_paragraphs
from audiobook_generator.utils.utils import set_audio_tags

logger = logging.getLogger(__name__)

PIPER_DOCKER_LABELS = {"managed_by": "epub_to_audiobook"}
PIPER_DOCKER_LOCK = Lock()
WYOMING_READ_TIMEOUT = 60


def is_linuxserver_piper(image):
    return bool(re.fullmatch(
        r"(?:(?:lscr\.io|ghcr\.io|docker\.io|index\.docker\.io)/)?linuxserver/piper(?::[^@]+)?(?:@.+)?",
        image or "",
    ))


def piper_docker_environment(config: GeneralConfig, *, cli=False) -> dict[str, str]:
    linuxserver = is_linuxserver_piper(config.piper_docker_image)
    values = {"PIPER_VOICE": str(config.model_name)}
    for key, value, default, legacy in (
        ("PIPER_SPEAKER", config.piper_speaker, 0, "PIPER_SPEAKER"),
        ("PIPER_NOISE", config.piper_noise_scale, 0.667, "PIPER_NOISE_SCALE"),
        ("PIPER_NOISEW", config.piper_noise_w_scale, 0.333, "PIPER_NOISE_W_SCALE"),
        ("PIPER_LENGTH", config.piper_length_scale, 1.0, "PIPER_LENGTH_SCALE"),
    ):
        if linuxserver or value is not None:
            values[key] = str(default if value is None else value)
        # Custom images may still read the old names. Only the CLI supplied defaults.
        if not linuxserver and (cli or value is not None):
            legacy_default = 0.8 if key == "PIPER_NOISEW" else default
            values[legacy] = str(legacy_default if value is None else value)
    silence = config.piper_sentence_silence
    if not linuxserver and (cli or silence is not None):
        values["PIPER_SENTENCE_SILENCE"] = str(0.2 if silence is None else silence)
    return values


def _local_model(model_name: str | None) -> Path | tuple[str, str, str]:
    name = str(model_name or "")
    if name.lower().endswith(".onnx"):
        with suppress(OSError, RuntimeError, ValueError):
            path = Path(name).expanduser()
            if path.suffix.lower() == ".onnx" and path.is_file():
                return path
    parts = name.split("-")
    if len(parts) == 3 and all(part.replace("_", "").isalnum() for part in parts):
        return tuple(parts)
    raise InvalidPiperModelError(
        "Piper requires --model_name lang-voice-quality or an existing .onnx file. "
        "Run epub-to-audiobook --tts piper --list_voices."
    )


class PiperTTSProvider(BaseTTSProvider):
    def __init__(self, config: GeneralConfig):
        config.output_format = config.output_format or "mp3"
        self.price = 0.000
        self.docker_container_name = "piper"
        self.docker_port = 10200
        self.docker_values_checked = False
        self.base_voice_model_url = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0"
        super().__init__(config)

    def __str__(self) -> str:
        return f"PiperTTSProvider(config={self.config})"

    def validate_config(self):
        if self.config.output_format not in audio_io.FORMATS:
            raise ValueError(f"Unsupported Piper output format: {self.config.output_format}")

        model = self.config.model_name
        if self.config.voice_name and not model:
            raise InvalidPiperModelError(
                "Piper uses --model_name instead of --voice_name. "
                "Run epub-to-audiobook --tts piper --list_voices."
            )
        if os.environ.get("PIPER_HOST"):
            return
        if self.config.piper_path:
            _local_model(model)
        elif not model or not str(model).strip():
            raise InvalidPiperModelError("Piper Docker requires a nonblank --model_name.")
        elif re.search(r"[\x00-\x1f\x7f-\x9f]", str(model)):
            raise InvalidPiperModelError("Piper Docker --model_name cannot contain control characters.")

    @with_chapter
    def text_to_speech(self, text: str, output_file: str, audio_tags: AudioTags):
        text = punctuate_paragraphs(text, self.config.language)
        # Piper-specific text processing
        text = re.sub(r"[^\S\r\n]?[—–―…()][^\S\r\n]?", "; ", text)  # Add speech pause after: em dash, en dash, horizontal bar, ellipsis, (, )
        if self.config.piper_path and not os.environ.get("PIPER_HOST"):
            progress.info("Piper mode=local chars=%d", len(text))
            self._text_to_speech_local(text, output_file, audio_tags)
        else:
            progress.info("Piper mode=wyoming chars=%d", len(text))
            self._text_to_speech_docker(text, output_file, audio_tags)

    def check_docker_values_match(self, cancel_event):
        with PIPER_DOCKER_LOCK:
            check_cancelled(cancel_event)
            if self.docker_values_checked:
                return
            self._ensure_docker_container(cancel_event)
            self.docker_values_checked = True

    def _ensure_docker_container(self, cancel_event):
        config = self.config
        values = piper_docker_environment(config, cli=True)

        container = get_container(self.docker_container_name)
        if container is not None:
            if (container.labels or {}).get("managed_by") != PIPER_DOCKER_LABELS["managed_by"]:
                raise RuntimeError(f"Docker container {self.docker_container_name!r} is unmanaged")
            if (
                container.status != "running"
                or container.attrs["Config"].get("Image") != config.piper_docker_image
                or any(not is_env_var_equal(container, key, value) for key, value in values.items())
                or any(
                    key not in values and get_container_env_value(container, key) is not None
                    for key in ("PIPER_NOISE", "PIPER_NOISEW", "PIPER_LENGTH")
                )
            ):
                logger.info("Replacing stopped or misconfigured Piper Docker container")
                remove_container(container)
                container = None

        if container is None:
            check_cancelled(cancel_event)
            logger.info("Starting docker container")
            container = get_docker_client().containers.run(
                image=self.config.piper_docker_image,
                name=self.docker_container_name,
                detach=True,
                labels=PIPER_DOCKER_LABELS,
                ports={str(self.docker_port): self.docker_port},
                environment={
                    "PUID": 1000,
                    "PGID": 1000,
                    "TZ": "Etc/UTC",
                    **values,
                }
            )
            try:
                wait_until_initialised(container, "done.", cancel_event=cancel_event)
            except Exception:
                try:
                    remove_container(container)
                except Exception:
                    logger.exception("Could not remove Piper container after startup failed")
                raise

    async def synthesize_speech(self, text: str, host: str, port: int, audio_data) -> tuple[int, int, int]:
        sample_rate = 22050
        sample_width = 2
        channels = 1

        client = AsyncTcpClient(host, port)
        async with client:
            await client.write_event(Synthesize(text=text).event())
            while True:
                try:
                    response_event = await asyncio.wait_for(client.read_event(), WYOMING_READ_TIMEOUT)
                except TimeoutError as exc:
                    raise TimeoutError("Timed out waiting for Piper Wyoming audio") from exc
                if response_event is None:
                    raise RuntimeError("Piper Wyoming connection closed before audio-stop")
                if response_event.type == "error":
                    raise RuntimeError(f"Piper Wyoming error: {response_event.data}")
                if response_event.type == "audio-start":
                    sample_rate = response_event.data.get("rate", sample_rate)
                    sample_width = response_event.data.get("width", sample_width)
                    if sample_width == 16:
                        sample_width = 2
                    if sample_width != 2:
                        raise ValueError(f"Unsupported Piper sample width: {sample_width}")
                    channels = response_event.data.get("channels", channels)
                elif response_event.type == "audio-chunk":
                    audio_data.write(response_event.payload or b"")
                elif response_event.type == "audio-stop":
                    size = audio_data.tell()
                    if not size:
                        raise RuntimeError("Piper Wyoming returned empty audio")
                    progress.debug("Piper Wyoming received bytes=%d", size)
                    return sample_rate, sample_width, channels
                else:
                    logger.debug("Ignoring Wyoming event type: %s", response_event.type)

    def _text_to_speech_docker(self, text: str, output_file: str, audio_tags: AudioTags):
        cancel_event = getattr(self.config, "_cancel_event", None)
        check_cancelled(cancel_event)
        host = os.environ.get("PIPER_HOST")
        if host:
            port = int(os.environ.get("PIPER_PORT") or self.docker_port)
        else:
            host, port = "localhost", self.docker_port
            self.check_docker_values_match(cancel_event)

        async def synthesize(output):
            check_cancelled(cancel_event)
            if cancel_event is None:
                return await self.synthesize_speech(text, host, port, output)
            task = asyncio.create_task(self.synthesize_speech(text, host, port, output))
            try:
                while not task.done():
                    check_cancelled(cancel_event)
                    await asyncio.wait((task,), timeout=0.1)
                return task.result()
            finally:
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task

        with tempfile.TemporaryDirectory() as directory:
            pcm = Path(directory) / "speech.pcm"
            with pcm.open("wb") as output:
                params = asyncio.run(synthesize(output))
            self._export_audio(pcm, output_file, audio_tags, params)

    def _export_audio(self, source, output_file, audio_tags, pcm_params=None):
        cancel_event = getattr(self.config, "_cancel_event", None)
        check_cancelled(cancel_event)
        with audio_io.stage_atomic_output(output_file) as staged:
            if pcm_params:
                audio_io.export_pcm_file_to_audio(source, staged, self.config.output_format, *pcm_params,
                                                  cancel_event=cancel_event)
            else:
                audio_io.transcode_audio_file(source, staged, self.config.output_format, cancel_event=cancel_event)
            if audio_tags:
                set_audio_tags(staged, audio_tags)
            check_cancelled(cancel_event)

    def download_voice_model(self) -> Path:
        cancel_event = getattr(self.config, "_cancel_event", None)
        check_cancelled(cancel_event)
        model_name = self.config.model_name
        model = _local_model(model_name)
        if isinstance(model, Path):
            return model
        language_long, voice, quality = model
        language_short = language_long.split("_")[0]

        model_dir = os.environ.get("PIPER_MODEL_DIR")
        if model_dir:
            voice_model_root_path = Path(model_dir).expanduser()
        else:
            voice_model_root_path = Path.home() / ".cache" / "epub_to_audiobook" / "piper"
            executable = shutil.which(os.path.expanduser(self.config.piper_path)) if self.config.piper_path else None
            if executable:
                legacy_dir = Path(executable).parent / "espeak-ng-data" / "voices"
                legacy_model = legacy_dir / f"{model_name}.onnx"
                if legacy_model.is_file() and legacy_model.with_suffix(".onnx.json").is_file():
                    return legacy_model

        voice_model_root_path.mkdir(parents=True, exist_ok=True)
        voice_model_path = voice_model_root_path / f"{model_name}.onnx"
        metadata_path = voice_model_path.with_suffix(".onnx.json")
        model_url = f"{self.base_voice_model_url}/{language_short}/{language_long}/{voice}/{quality}"
        for file_path in (voice_model_path, metadata_path):
            if file_path.is_file():
                continue

            check_cancelled(cancel_event)
            url = f"{model_url}/{file_path.name}?download=true"
            logger.info("Downloading %s to %s", url, file_path)
            with tempfile.TemporaryDirectory(dir=voice_model_root_path) as download_dir:
                download_path = Path(download_dir) / file_path.name
                with requests.get(url, stream=True, timeout=60) as response:
                    response.raise_for_status()
                    with download_path.open("wb") as file:
                        for chunk in response.iter_content(chunk_size=8192):
                            check_cancelled(cancel_event)
                            file.write(chunk)
                check_cancelled(cancel_event)
                if download_path.stat().st_size == 0:
                    raise RuntimeError(f"Piper downloaded an empty voice file: {file_path.name}")
                download_path.replace(file_path)
            logger.info("Finished downloading %s", url)
        return voice_model_path

    def _build_local_cmd(self, voice_model_path, tmpfilename, executable=None):
        config = self.config
        cmd = [executable or config.piper_path, "--model", str(voice_model_path)]
        if config.piper_speaker is not None:
            num_speakers = None
            metadata_path = Path(f"{voice_model_path}.json")
            if metadata_path.is_file():
                with metadata_path.open(encoding="utf-8") as metadata:
                    num_speakers = json.load(metadata).get("num_speakers")
            if num_speakers is None or num_speakers > 1:
                cmd.extend(["--speaker", str(config.piper_speaker)])

        for option, value in (
            ("--noise_scale", config.piper_noise_scale),
            ("--noise_w", config.piper_noise_w_scale),
            ("--sentence_silence", config.piper_sentence_silence),
            ("--length_scale", config.piper_length_scale),
        ):
            if value is not None:
                cmd.extend([option, str(value)])

        cmd.extend(["-f", str(tmpfilename)])
        return cmd

    def _text_to_speech_local(self, text: str, output_file: str, audio_tags: AudioTags):
        cancel_event = getattr(self.config, "_cancel_event", None)
        check_cancelled(cancel_event)
        executable = shutil.which(os.path.expanduser(self.config.piper_path))
        if executable is None:
            raise FileNotFoundError(f"Piper executable not found at {self.config.piper_path}")

        voice_model_path = self.download_voice_model()
        with tempfile.TemporaryDirectory() as tmpdirname:
            logger.debug("created temporary directory %r", tmpdirname)

            tmpfilename = Path(tmpdirname) / "piper.wav"
            cmd = self._build_local_cmd(voice_model_path, tmpfilename, executable)
            logger.info("Running Piper TTS command: %s", cmd)
            check_cancelled(cancel_event)
            input_bytes = text.encode("utf-8")
            if cancel_event is None:
                subprocess.run(cmd, input=input_bytes, check=True, stdout=subprocess.DEVNULL)
            else:
                # A file-backed stdin lets Piper read at its own pace while we poll.
                with tempfile.TemporaryFile() as stdin:
                    stdin.write(input_bytes)
                    stdin.seek(0)
                    with subprocess.Popen(cmd, stdin=stdin, stdout=subprocess.DEVNULL) as process:
                        while process.poll() is None and not cancel_event.wait(0.1):
                            pass
                        if process.poll() is None:
                            process.terminate()
                            try:
                                process.wait(timeout=2)
                            except subprocess.TimeoutExpired:
                                process.kill()
                                process.wait()
                        check_cancelled(cancel_event)
                        if process.returncode != 0:
                            raise subprocess.CalledProcessError(process.returncode, cmd)

            check_cancelled(cancel_event)
            if tmpfilename.is_symlink() or not tmpfilename.is_file() or tmpfilename.stat().st_size == 0:
                raise RuntimeError("Piper executable did not produce a non-empty WAV file")
            logger.info(
                f"Piper TTS command completed, converting {tmpfilename} to {self.config.output_format} format"
            )

            with wave.open(str(tmpfilename), "rb") as wav:
                if not wav.readframes(1):
                    raise RuntimeError("Piper executable returned an empty WAV file")
            self._export_audio(tmpfilename, output_file, audio_tags)

            logger.info(f"Conversion completed, output file: {output_file}")

    def estimate_cost(self, total_chars):
        return 0  # Piper is free

    def is_free(self) -> bool:
        return True

    def get_break_string(self):
        return ". "

    def get_output_file_extension(self):
        return self.config.output_format


def get_piper_supported_languages():
    return list(voice_data.keys())

def get_piper_supported_voices(language: str):
    if language not in voice_data:
        raise ValueError(f"Language '{language}' is not supported.")
    return list(voice_data[language].keys())

def get_piper_supported_qualities(language: str, voice_name: str):
    if language not in voice_data:
        raise ValueError(f"Language '{language}' is not supported.")
    if voice_name not in voice_data[language]:
        raise ValueError(f"Voice '{voice_name}' is not supported for language '{language}'.")
    return list(voice_data[language][voice_name].keys())

def get_piper_supported_models(language: str):
    language = language.replace("-", "_")
    return [
        f"{language}-{voice}-{quality}"
        for voice in get_piper_supported_voices(language)
        for quality in get_piper_supported_qualities(language, voice)
    ]

def get_piper_supported_speakers(language: str, voice_name: str, quality: str):
    if language not in voice_data:
        raise ValueError(f"Language '{language}' is not supported.")
    if voice_name not in voice_data[language]:
        raise ValueError(f"Voice '{voice_name}' is not supported for language '{language}'.")
    if quality not in voice_data[language][voice_name]:
        raise ValueError(f"Quality '{quality}' is not supported for voice '{voice_name}' in language '{language}'.")
    if voice_data[language][voice_name][quality] is None:
        return ["0"]
    return list(range(voice_data[language][voice_name][quality] + 1))


voice_data = {
    "ar_JO": {
        "kareem": {"low": None, "medium": None}
    },
    "ca_ES": {
        "upc_ona": {"x_low": None, "medium": None},
        "upc_pau": {"x_low": None}
    },
    "cs_CZ": {
        "jirka": {"low": None, "medium": None}
    },
    "cy_GB": {
        "gwryw_gogleddol": {"medium": None}
    },
    "da_DK": {
        "talesyntese": {"medium": None}
    },
    "de_DE": {
        "eva_k": {"x_low": None},
        "karlsson": {"low": None},
        "kerstin": {"low": None},
        "mls": {"medium": None},
        "pavoque": {"low": None},
        "ramona": {"low": None},
        "thorsten": {"low": None, "medium": None, "high": None},
        "thorsten_emotional": {"medium": None}
    },
    "el_GR": {
        "rapunzelina": {"low": None}
    },
    "en_GB": {
        "alan": {"low": None, "medium": None},
        "alba": {"medium": None},
        "aru": {"medium": 11},
        "cori": {"medium": None, "high": None},
        "jenny_dioco": {"medium": None},
        "northern_english_male": {"medium": None},
        "semaine": {"medium": 3},
        "southern_english_female": {"low": None},
        "vctk": {"medium": 108}
    },
    "en_US": {
        "amy": {"low": None, "medium": None},
        "arctic": {"medium": 17},
        "bryce": {"medium": None},
        "danny": {"low": None},
        "hfc_female": {"medium": None},
        "hfc_male": {"medium": None},
        "joe": {"medium": None},
        "john": {"medium": None},
        "kathleen": {"low": None},
        "kristin": {"medium": None},
        "kusal": {"medium": None},
        "l2arctic": {"medium": 23},
        "lessac": {"low": None, "medium": None, "high": None},
        "libritts": {"high": 903},
        "libritts_r": {"medium": 903},
        "ljspeech": {"medium": None, "high": None},
        "norman": {"medium": None},
        "ryan": {"low": None, "medium": None, "high": None}
    },
    "es_ES": {
        "carlfm": {"x_low": None},
        "davefx": {"medium": None},
        "mls_10246": {"low": None},
        "mls_9972": {"low": None},
        "sharvard": {"medium": 1}
    },
    "es_MX": {
        "ald": {"medium": None},
        "claude": {"high": None}
    },
    "fa_IR": {
        "amir": {"medium": None},
        "gyro": {"medium": None}
    },
    "fi_FI": {
        "harri": {"low": None, "medium": None}
    },
    "fr_FR": {
        "gilles": {"low": None},
        "mls": {"medium": 124},
        "mls_1840": {"low": None},
        "siwis": {"low": None, "medium": None},
        "tom": {"medium": None},
        "upmc": {"medium": 1}
    },
    "hu_HU": {
        "anna": {"medium": None},
        "berta": {"medium": None},
        "imre": {"medium": None}
    },
    "is_IS": {
        "bui": {"medium": None},
        "salka": {"medium": None},
        "steinn": {"medium": None},
        "ugla": {"medium": None}
    },
    "it_IT": {
        "paola": {"medium": None},
        "riccardo": {"x_low": None}
    },
    "ka_GE": {
        "natia": {"medium": None}
    },
    "kk_KZ": {
        "iseke": {"x_low": None},
        "issai": {"high": 5},
        "raya": {"x_low": None}
    },
    "lb_LU": {
        "marylux": {"medium": None}
    },
    "ne_NP": {
        "google": {"x_low": 17, "medium": 17}
    },
    "nl_BE": {
        "nathalie": {"x_low": None, "medium": None},
        "rdh": {"x_low": None, "medium": None}
    },
    "nl_NL": {
        "mls": {"medium": 51},
        "mls_5809": {"low": None},
        "mls_7432": {"low": None}
    },
    "no_NO": {
        "talesyntese": {"medium": None}
    },
    "pl_PL": {
        "darkman": {"medium": None},
        "gosia": {"medium": None},
        "mc_speech": {"medium": None},
        "mls_6892": {"low": None}
    },
    "pt_BR": {
        "edresson": {"low": None},
        "faber": {"medium": None}
    },
    "pt_PT": {
        "tugão": {"medium": None}
    },
    "ro_RO": {
        "mihai": {"medium": None}
    },
    "ru_RU": {
        "denis": {"medium": None},
        "dmitri": {"medium": None},
        "irina": {"medium": None},
        "ruslan": {"medium": None}
    },
    "sk_SK": {
        "lili": {"medium": None}
    },
    "sl_SI": {
        "artur": {"medium": None}
    },
    "sr_RS": {
        "serbski_institut": {"medium": 1}
    },
    "sv_SE": {
        "nst": {"medium": None}
    },
    "sw_CD": {
        "lanfrica": {"medium": None}
    },
    "tr_TR": {
        "dfki": {"medium": None},
        "fahrettin": {"medium": None},
        "fettah": {"medium": None}
    },
    "uk_UA": {
        "lada": {"x_low": None},
        "ukrainian_tts": {"medium": 2}
    },
    "vi_VN": {
        "25hours_single": {"low": None},
        "vais1000": {"medium": None},
        "vivos": {"x_low": 64}
    },
    "zh_CN": {
        "huayan": {"x_low": None, "medium": None}
    }
}
