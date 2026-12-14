import io
import json
import logging
import math
import os
from dataclasses import dataclass, field
from ipaddress import ip_address

import httpx
from openai import OpenAI, OpenAIError

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.audio_io import merge_audio_segments
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.tts_providers.base_tts_provider import (
    BaseTTSProvider,
    CostEstimate,
)
from audiobook_generator.tts_providers.registry import BUILTINS
from audiobook_generator.utils.pauses import punctuate_paragraphs
from audiobook_generator.utils.utils import set_audio_tags, split_text

logger = logging.getLogger(__name__)


def get_openai_supported_output_formats():
    return list(BUILTINS["openai"].capabilities.output_formats)

def get_openai_supported_voices():
    return ["alloy", "ash", "ballad", "coral", "echo", "fable", "onyx", "nova", "sage", "shimmer", "verse"]

def get_openai_supported_models():
    return ["gpt-4o-mini-tts", "tts-1", "tts-1-hd"]

def get_openai_instructions_example():
    return """Voice Affect: Calm, composed, and reassuring. Competent and in control, instilling trust.
Tone: Sincere, empathetic, with genuine concern for the customer and understanding of the situation.
Pacing: Slower during the apology to allow for clarity and processing. Faster when offering solutions to signal action and resolution.
Emotions: Calm reassurance, empathy, and gratitude.
Pronunciation: Clear, precise: Ensures clarity, especially with key details. Focus on key words like 'refund' and 'patience.' 
Pauses: Before and after the apology to give space for processing the apology."""


@dataclass(frozen=True)
class Preset:
    url: str
    model: str | None = None
    voice: str | None = None


PRESETS = {
    "kokoro": Preset("http://localhost:8880/v1", "tts-1", "af_bella"),
    "localai": Preset("http://localhost:8080/v1"),
    "chatterbox": Preset("http://localhost:8004/v1"),
}


@dataclass(frozen=True)
class Endpoint:
    url: str
    official: bool
    local_preset: bool
    key: str | None = field(repr=False)
    discovery_key: str | None = field(repr=False)


def resolve_endpoint(config: GeneralConfig) -> Endpoint:
    if resolved := getattr(config, "_openai_endpoint", None):
        return resolved
    preset = PRESETS.get(config.openai_preset)
    if config.openai_preset and not preset:
        raise ValueError("Unknown OpenAI preset")
    override = config.openai_base_url
    env_url = os.getenv("OPENAI_BASE_URL", "").strip()
    raw = override if override is not None else env_url or (preset.url if preset else "https://api.openai.com/v1")
    try:
        url = httpx.URL(raw.strip())
    except (httpx.InvalidURL, ValueError):
        raise ValueError("Invalid OpenAI base URL") from None
    if url.userinfo or "@" in raw.partition("://")[2].split("/")[0]:
        raise ValueError("Credentials in the OpenAI base URL are not allowed")
    if url.scheme not in ("http", "https") or not url.host or url.query or url.fragment:
        raise ValueError("Expected an HTTP(S) OpenAI base URL without query or fragment")
    host = url.raw_host.decode("ascii").removesuffix(".")
    official = url.scheme == "https" and host == "api.openai.com" and url.port in (None, 443)
    try:
        local = ip_address(host).is_loopback
    except ValueError:
        local = host in ("localhost", config.openai_preset)
    local_preset = bool(preset and local)
    compatible = os.getenv("OPENAI_COMPATIBLE_API_KEY") or None
    if official and override is None and not preset:
        key = os.getenv("OPENAI_API_KEY")
    elif compatible:
        key = compatible
    elif local_preset:
        key = "not-needed"
    elif override is None and env_url and not preset:
        # Keep the pre-preset environment pair for synthesis only.
        key = os.getenv("OPENAI_API_KEY")
    else:
        key = None
    return Endpoint(str(url).rstrip("/"), official, local_preset, key, compatible)


def list_openai_compatible_voices(config: GeneralConfig) -> list[dict]:
    endpoint = resolve_endpoint(config)
    suggestions = get_openai_supported_voices()
    if not endpoint.official:
        headers = {}
        if endpoint.discovery_key:
            headers["Authorization"] = f"Bearer {endpoint.discovery_key}"
        try:
            with httpx.stream("GET", endpoint.url + "/audio/voices", headers=headers,
                              timeout=10, follow_redirects=False) as response:
                response.raise_for_status()
                body = bytearray()
                for block in response.iter_bytes(65536):
                    if len(body) + len(block) > 2 * 1024 * 1024:
                        raise ValueError("Voice response exceeds 2 MiB")
                    body.extend(block)
            items = json.loads(body)["voices"]
            if not isinstance(items, list) or not items:
                raise ValueError("Expected a non-empty voices list")
            voices = []
            for item in items:
                if isinstance(item, str):
                    item = {"id": item, "name": item}
                if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                    raise ValueError("Invalid voice identifier")
                voices.append(item)
            return voices
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            logger.warning("Voice discovery failed (%s). Showing suggestions. Use --voice_name to override.", exc)
            if config.openai_preset == "kokoro":
                suggestions = ["af_bella"]
    return [{"id": name, "name": name} for name in suggestions]


def _is_mini_tts_model(model: str) -> bool:
    return model == "gpt-4o-mini-tts" or model.startswith("gpt-4o-mini-tts-")


def get_price(model):
    # https://platform.openai.com/docs/pricing#transcription-and-speech-generation
    if model == "tts-1": # $15 per 1 mil chars
        return 0.015
    elif model == "tts-1-hd": # $30 per 1 mil chars
        return 0.03
    elif _is_mini_tts_model(model):
        # Rough character-based estimate. Actual cost depends on token usage,
        # including generated audio, and varies by language and speech duration.
        return 0.003
    else:
        logger.warning(f"OpenAI: Unsupported model name: {model}, unable to retrieve the price")
        return 0.0


class OpenAITTSProvider(BaseTTSProvider):
    def __init__(self, config: GeneralConfig):
        self.endpoint = resolve_endpoint(config)
        preset = PRESETS.get(config.openai_preset)
        config.model_name = config.model_name or (preset.model if preset else "gpt-4o-mini-tts")
        config.voice_name = config.voice_name or (preset.voice if preset else "alloy")
        config.speed = 1.0 if config.speed is None else config.speed
        config.output_format = config.output_format or "mp3"
        self._client = None
        super().__init__(config)
        if (self.endpoint.official and not self.endpoint.key
                and config.openai_base_url is None and not preset):
            raise OpenAIError("Set OPENAI_API_KEY for OpenAI synthesis")

    def prepare_worker_config(self, config):
        # Pin the inspected authority and credentials even if the environment changes.
        config._openai_endpoint = self.endpoint

    @property
    def client(self):
        if self._client is None:
            if not self.endpoint.key:
                raise ValueError("Set OPENAI_COMPATIBLE_API_KEY for this endpoint")
            options = {} if self.endpoint.official else {"organization": "", "project": ""}
            transport = httpx.Client(follow_redirects=False)
            try:
                self._client = OpenAI(
                    base_url=self.endpoint.url, api_key=self.endpoint.key, max_retries=4,
                    http_client=transport, **options,
                )
            except BaseException:
                transport.close()
                raise
        return self._client

    def close(self):
        if self._client is not None:
            self._client.close()
            self._client = None

    def text_to_speech(self, text: str, output_file: str, audio_tags: AudioTags):
        # Reason: The max num of input tokens is 2000 for gpt-4o-mini-tts https://platform.openai.com/docs/models/gpt-4o-mini-tts. One token is ~4 chars in English but ~1 word/char in Chinese.
        # So we reduce the max num of chars from 4000 to 1800 to avoid the input tokens limit.
        # TODO: detect the language and set the max num of chars accordingly.
        max_chars = 1800

        text = punctuate_paragraphs(text, self.config.language)
        text_chunks = split_text(text, max_chars, self.config.language)
        cancel_event = getattr(self.config, "_cancel_event", None)

        audio_segments = []
        chunk_ids = []

        for i, chunk in enumerate(text_chunks, 1):
            chunk_id = f"chapter-{audio_tags.idx}_{audio_tags.title}_chunk_{i}_of_{len(text_chunks)}"
            logger.info(
                f"Processing {chunk_id}, length={len(chunk)}"
            )
            logger.debug(
                f"Processing {chunk_id}, length={len(chunk)}, text=[{chunk}]"
            )

            # NO retry for OpenAI TTS because SDK has built-in retry logic
            speech_kwargs = dict(
                model=self.config.model_name,
                voice=self.config.voice_name,
                speed=self.config.speed,
                input=chunk,
                response_format=self.config.output_format,
            )
            if self.config.instructions:
                speech_kwargs["instructions"] = self.config.instructions
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Conversion cancelled")
            response = self.client.audio.speech.create(**speech_kwargs)

            # Log response details
            logger.debug(f"Remote server response: status_code={response.response.status_code}, "
                         f"size={len(response.content)} bytes, "
                         f"content={response.content[:128]}...")

            if not response.content:
                raise ValueError("Empty audio response")
            audio_segments.append(io.BytesIO(response.content))
            chunk_ids.append(chunk_id)

        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Conversion cancelled")
        extension = self.get_output_file_extension()
        merge_audio_segments(audio_segments, output_file, extension, chunk_ids,
                             force_decode_merge=self.config.use_pydub_merge, cancel_event=cancel_event)
        set_audio_tags(output_file, audio_tags)

    def get_break_string(self):
        return "   "

    def get_output_file_extension(self):
        return self.config.output_format

    def validate_config(self):
        if not self.config.model_name:
            raise ValueError(f"{self.config.openai_preset} requires --model_name")
        if not self.config.voice_name:
            raise ValueError(f"{self.config.openai_preset} requires --voice_name")
        if self.config.output_format not in get_openai_supported_output_formats():
            raise ValueError(f"OpenAI: Unsupported output format: {self.config.output_format}")
        if self.config.speed < 0.25 or self.config.speed > 4.0:
            raise ValueError(f"OpenAI: Unsupported speed: {self.config.speed}")
        if (
            self.config.instructions
            and (self.endpoint.official or self.config.openai_preset)
            and not _is_mini_tts_model(self.config.model_name)
        ):
            raise ValueError("OpenAI: Instructions are only supported for 'gpt-4o-mini-tts' models")

    def is_free(self) -> bool:
        return self.endpoint.local_preset

    def get_cost_estimate(self, total_chars):
        if self.is_free():
            return CostEstimate("free", 0.0, "Local OpenAI-compatible preset")
        if not self.endpoint.official:
            return CostEstimate("unknown", note="Check pricing with the configured endpoint operator.")
        model = self.config.model_name
        price = get_price(model)
        if not price:
            return CostEstimate("unknown", note=f"No price available for {model}.")
        note = "Rough estimate. Actual cost depends on audio tokens." if _is_mini_tts_model(model) else ""
        return CostEstimate("estimated", math.ceil(total_chars / 1000) * price, note)

    def estimate_cost(self, total_chars):
        return self.get_cost_estimate(total_chars).amount
