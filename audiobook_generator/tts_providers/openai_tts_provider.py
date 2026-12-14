import io
import logging
import math
import os
from httpx import URL

from openai import OpenAI

from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.utils.pauses import punctuate_paragraphs
from audiobook_generator.utils.utils import split_text, set_audio_tags
from audiobook_generator.core.audio_io import merge_audio_segments
from audiobook_generator.tts_providers.base_tts_provider import BaseTTSProvider


logger = logging.getLogger(__name__)


def get_openai_supported_output_formats():
    return ["mp3", "aac", "flac", "opus", "wav"]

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


def _is_custom_base_url() -> bool:
    base_url = os.environ.get("OPENAI_BASE_URL", "").strip()
    if not base_url:
        return False
    # Use the SDK transport's hostname normalization (including IDNA).
    url = URL(base_url)
    return url.scheme != "https" or url.raw_host.removesuffix(b".") != b"api.openai.com" or url.port not in (None, 443)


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
        config.model_name = config.model_name or "gpt-4o-mini-tts" # default to this model as it's the cheapest
        config.voice_name = config.voice_name or "alloy"
        config.speed = config.speed or 1.0
        config.instructions = config.instructions or None
        config.output_format = config.output_format or "mp3"

        self._custom_base_url = _is_custom_base_url()
        self.price = 0.0 if self.is_free() else get_price(config.model_name)
        super().__init__(config)

        self.client = OpenAI(max_retries=4)  # User should set OPENAI_API_KEY environment variable

    def __str__(self) -> str:
        return super().__str__()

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
        if self.config.output_format not in get_openai_supported_output_formats():
            raise ValueError(f"OpenAI: Unsupported output format: {self.config.output_format}")
        if self.config.speed < 0.25 or self.config.speed > 4.0:
            raise ValueError(f"OpenAI: Unsupported speed: {self.config.speed}")
        if (
            self.config.instructions
            and not self.is_free()
            and not _is_mini_tts_model(self.config.model_name)
        ):
            raise ValueError("OpenAI: Instructions are only supported for 'gpt-4o-mini-tts' models")

    def is_free(self) -> bool:
        return self._custom_base_url

    def estimate_cost(self, total_chars):
        if self.is_free():
            return 0.0
        return math.ceil(total_chars / 1000) * self.price
