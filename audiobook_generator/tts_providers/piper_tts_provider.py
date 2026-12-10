import asyncio
import json
import logging
import re
import subprocess
import tempfile
from pathlib import Path

import requests
from pydub import AudioSegment
from wyoming.client import AsyncTcpClient
from wyoming.tts import Synthesize

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.tts_providers.base_tts_provider import BaseTTSProvider
from audiobook_generator.utils.docker_helper import get_container, get_docker_client, is_env_var_equal, \
    remove_container, wait_until_initialised
from audiobook_generator.utils.utils import set_audio_tags

logger = logging.getLogger(__name__)

PIPER_DOCKER_LABELS = {"managed_by": "epub_to_audiobook"}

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
        pass

    def text_to_speech(self, text: str, output_file: str, audio_tags: AudioTags):
        # Piper-specific text processing
        text = re.sub(r"[^\S\r\n]?[—–―…()][^\S\r\n]?", "; ", text)  # Add speech pause after: em dash, en dash, horizontal bar, ellipsis, (, )
        logger.debug(f"After Piper-specific text processing: <{text[:100]}>")

        if self.config.piper_path:
            logger.info("Local Piper installation selected")
            self._text_to_speech_local(text, output_file, audio_tags)
        else:
            logger.info("Docker Piper selected")
            self._text_to_speech_docker(text, output_file, audio_tags)

    def _text_to_speech_docker(self, text: str, output_file: str, audio_tags: AudioTags):
        config = self.config
        values = {"PIPER_VOICE": str(config.model_name)}
        for key, value, default in (
            ("PIPER_SPEAKER", config.piper_speaker, 0),
            ("PIPER_NOISE_SCALE", config.piper_noise_scale, 0.667),
            ("PIPER_NOISE_W_SCALE", config.piper_noise_w_scale, 0.8),
            ("PIPER_LENGTH_SCALE", config.piper_length_scale, 1.0),
            ("PIPER_SENTENCE_SILENCE", config.piper_sentence_silence, 0.2),
        ):
            values[key] = type(default)(value) if value is not None else default

        def start_docker_container():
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
            wait_until_initialised(container, "done.")

        def check_docker_values_match():
            if self.docker_values_checked:
                return
            logger.info("Checking docker values match")
            container = get_container(self.docker_container_name)
            if container is None:
                start_docker_container()
            else:
                if (container.labels or {}).get("managed_by") != PIPER_DOCKER_LABELS["managed_by"]:
                    raise RuntimeError(f"Docker container {self.docker_container_name!r} is unmanaged")
                if container.status != "running" or any(
                    not is_env_var_equal(container, key, str(value))
                    for key, value in values.items()
                ):
                    logger.info("Replacing stopped or misconfigured Piper Docker container")
                    remove_container(container)
                    start_docker_container()
            self.docker_values_checked = True

        async def synthesize_speech(input_text: str):
            client = AsyncTcpClient('localhost', 10200)
            synthesize = Synthesize(text=input_text)
            request_event = synthesize.event()

            audio_data = bytearray()
            sample_rate = 22050  # Default sample rate
            sample_width = 2  # Default to 16-bit audio
            channels = 1  # Default to mono

            async with client:
                await client.write_event(request_event)

                while True:
                    response_event = await client.read_event()
                    if response_event is None:
                        break

                    if response_event.type == "audio-start":
                        sample_rate = response_event.data.get("rate", sample_rate)
                        sample_width = response_event.data.get("width", sample_width)
                        if sample_width > 4:
                            sample_width = sample_width // 8
                        channels = response_event.data.get("channels", channels)
                    elif response_event.type == "audio-chunk" and response_event.payload:
                        audio_data.extend(response_event.payload)
                    elif response_event.type == "audio-stop":
                        return AudioSegment(
                            data=bytes(audio_data),
                            sample_width=sample_width,
                            frame_rate=sample_rate,
                            channels=channels,
                        )
                    else:
                        logger.error(f"Unknown event type: {response_event.type}")
            return None, sample_rate, sample_width, channels

        # Start Text to Speech with Docker Piper
        check_docker_values_match()
        audio_segment = asyncio.run(synthesize_speech(text))
        audio_segment.export(output_file, format=self.config.output_format)
        if audio_tags:
            set_audio_tags(output_file, audio_tags)


    def download_voice_model(self) -> Path:
        model_name = self.config.model_name
        voice_model_root_path = Path(self.config.piper_path).parent / "espeak-ng-data" / "voices"
        voice_model_root_path.mkdir(parents=True, exist_ok=True)
        voice_model_path = voice_model_root_path / f"{model_name}.onnx"
        metadata_path = voice_model_path.with_suffix(".onnx.json")
        if voice_model_path.is_file() and metadata_path.is_file():
            return voice_model_path

        language_long, voice, quality = model_name.split("-", 2)
        language_short = language_long.split("_")[0]
        model_url = f"{self.base_voice_model_url}/{language_short}/{language_long}/{voice}/{quality}"
        for file_path in (voice_model_path, metadata_path):
            if file_path.is_file():
                continue

            url = f"{model_url}/{file_path.name}?download=true"
            logger.info("Downloading %s to %s", url, file_path)
            with tempfile.TemporaryDirectory(dir=voice_model_root_path) as download_dir:
                download_path = Path(download_dir) / file_path.name
                with requests.get(url, stream=True) as response:
                    response.raise_for_status()
                    with download_path.open("wb") as file:
                        for chunk in response.iter_content(chunk_size=8192):
                            file.write(chunk)
                download_path.replace(file_path)
            logger.info("Finished downloading %s", url)
        return voice_model_path

    def _build_local_cmd(self, voice_model_path, tmpfilename):
        config = self.config
        cmd = [config.piper_path, "--model", str(voice_model_path)]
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
        if not Path(self.config.piper_path).exists():
            raise FileNotFoundError(f"Piper executable not found at {self.config.piper_path}")

        voice_model_path = self.download_voice_model()
        with tempfile.TemporaryDirectory() as tmpdirname:
            logger.debug("created temporary directory %r", tmpdirname)

            tmpfilename = Path(tmpdirname) / "piper.wav"
            cmd = self._build_local_cmd(voice_model_path, tmpfilename)
            logger.info("Running Piper TTS command: %s", cmd)
            subprocess.run(cmd, input=text.encode("utf-8"), check=True)

            logger.info(
                f"Piper TTS command completed, converting {tmpfilename} to {self.config.output_format} format"
            )

            # Convert the wav file to the desired format
            with tmpfilename.open("rb") as wav_file:
                audio = AudioSegment.from_wav(wav_file)
            audio.export(output_file, format=self.config.output_format).close()
            if audio_tags:
                set_audio_tags(output_file, audio_tags)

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
        "tugаo": {"medium": None}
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
