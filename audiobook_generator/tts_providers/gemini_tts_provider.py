"""Single-speaker Gemini generateContent speech synthesis."""

import base64
import io
import json
import logging
import os
import random
import re
import shutil
import struct
import sys
import tempfile
import time
import wave
from array import array
from email.message import Message
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Event

import requests

from audiobook_generator.core import audio_io
from audiobook_generator.core.diagnostics import (
    NoAudioError,
    ProviderHTTPError,
    synthesis_diagnostic,
)
from audiobook_generator.core.synthesis_log import (
    progress,
    report_chapter_progress,
    stage,
    with_chapter,
)
from audiobook_generator.utils.pauses import BREAK_MARKER, punctuate_paragraphs
from audiobook_generator.utils.utils import set_audio_tags, split_text

from .base_tts_provider import BaseTTSProvider, CostEstimate
from .registry import BUILTINS

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-3.8-flash-tts"
MODELS = (
    DEFAULT_MODEL,
    "gemini-3.8-flash-lite-tts",
    "gemini-3.1-flash-tts-preview",
    "gemini-2.5-flash-preview-tts",
    "gemini-2.5-pro-preview-tts",
)
MAX_RETRIES = 5
MAX_DEPTH = 5
CHUNK_TIMEOUT = 300
VOICES = """Zephyr Puck Charon Kore Fenrir Leda Orus Aoede Callirrhoe Autonoe
Enceladus Iapetus Umbriel Algieba Despina Erinome Algenib Rasalgethi Laomedeia
Achernar Alnilam Schedar Gacrux Pulcherrima Achird Zubenelgenubi Vindemiatrix
Sadachbia Sadaltager Sulafat""".split()


def get_gemini_supported_models() -> list[str]:
    return list(MODELS)


def get_gemini_supported_voices():
    return VOICES.copy()


def get_gemini_supported_output_formats():
    return list(BUILTINS["gemini"].capabilities.output_formats)


def chunk_budget(language, instructions):
    limit = 300 if (language or "").lower().startswith(("zh", "ja", "ko")) else 1000
    return limit - len(instructions or "")


class _MissingGeminiAudio(NoAudioError, ValueError):
    """Keep missing audio catchable as a Gemini response ValueError."""


class _Truncated(Exception):
    """Discard this candidate and synthesize shorter pieces."""


def _wav_frames(data):
    if len(data) < 12 or int.from_bytes(data[4:8], "little") + 8 != len(data):
        raise ValueError("Invalid or truncated RIFF audio")
    # wave rounds bit depth up to whole bytes and frame count down to whole
    # frames. Check the declared widths before those conversions lose detail.
    offset = 12
    while offset + 8 <= len(data):
        tag, size = struct.unpack_from("<4sI", data, offset)
        offset += 8
        if offset + size > len(data):
            raise ValueError("Truncated WAV chunk")
        if tag == b"fmt ":
            if size < 16 or struct.unpack_from("<HH", data, offset + 12) != (2, 16):
                raise ValueError("Expected mono 16-bit WAV frames")
        if tag == b"data":
            if size % 2:
                raise ValueError("Incomplete WAV frame")
            break
        offset += size + size % 2
    try:
        with wave.open(io.BytesIO(data), "rb") as source:
            if source.getparams()[:3] != (1, 2, 24000) or source.getcomptype() != "NONE":
                raise ValueError("Expected 24 kHz mono 16-bit PCM WAV")
            count = source.getnframes()
            frames = source.readframes(count + 1)
            if len(frames) != count * 2:
                raise ValueError("Truncated WAV frames")
            return frames
    except (wave.Error, EOFError) as exc:
        raise ValueError("Invalid WAV audio") from exc


def _decode_audio(inline, model):
    mime, encoded = inline.get("mimeType"), inline.get("data")
    if not isinstance(mime, str) or not isinstance(encoded, str) or not encoded:
        raise ValueError("Missing Gemini audio data or MIME type")
    data = base64.b64decode(encoded, validate=True)
    message = Message()
    message["Content-Type"] = mime
    kind = message.get_content_type()
    params = dict(message.get_params()[1:])
    if kind in ("audio/wav", "audio/x-wav"):
        data = _wav_frames(data)
        swap = sys.byteorder == "big"  # wave returns native order
    elif kind in ("audio/l16", "audio/pcm"):
        rate = params.get("rate", "24000" if model == DEFAULT_MODEL else None)
        if (rate != "24000" or params.get("channels", "1") != "1"
                or params.get("bits", "16") != "16"):
            raise ValueError("Expected 24 kHz mono 16-bit Gemini PCM")
        # RFC 2586 L16 uses network order. Gemini's codec=pcm denotes raw s16le.
        codec = params.get("codec", "").lower()
        if codec not in ("", "pcm", "pcm_s16le", "pcm_s16be"):
            raise ValueError("Unsupported PCM codec")
        default = "big" if codec == "pcm_s16be" or (kind == "audio/l16" and not codec) else "little"
        order = params.get("endianness", params.get("endian", default)).lower()
        if order not in ("big", "be", "little", "le"):
            raise ValueError("Unknown PCM byte order")
        swap = order in ("big", "be")
    else:
        raise ValueError(f"Unsupported Gemini audio type: {kind}")
    if not data or len(data) % 2:
        raise ValueError("Empty or incomplete Gemini PCM frames")
    if swap:
        samples = array("h", data)
        samples.byteswap()
        return samples.tobytes()
    return data


def _write_candidate(payload, model, output):
    if not isinstance(payload, dict):
        raise ValueError("Invalid Gemini response")
    try:
        block = payload.get("promptFeedback", {}).get("blockReason")
        if block:
            raise ValueError(f"Gemini blocked prompt: {block}")
        candidates = payload["candidates"]
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("Missing Gemini candidates")
        candidate = candidates[0]
        reason = candidate.get("finishReason")
        if reason == "MAX_TOKENS":
            raise _Truncated
        if reason != "STOP":
            raise ValueError(f"Gemini did not finish: {reason}")
        parts = candidate["content"]["parts"]
        if not isinstance(parts, list):
            raise ValueError("Invalid Gemini parts")
        for part in parts:
            if not isinstance(part, dict):
                raise ValueError("Invalid Gemini content part")
            if "inlineData" in part:
                output.write(_decode_audio(part["inlineData"], model))
        if not output.tell():
            raise _MissingGeminiAudio("Missing Gemini audio")
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError("Malformed Gemini audio response") from exc


def _retry_delay(retry, header):
    if header:
        try:
            if header.strip().isdigit():
                return int(header)
            return max(0, parsedate_to_datetime(header).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            pass
    return min(60, 2 ** retry + random.random())


class GeminiTTSProvider(BaseTTSProvider):
    def __init__(self, config):
        config.model_name = config.model_name or DEFAULT_MODEL
        config.voice_name = config.voice_name or "Kore"
        config.output_format = config.output_format or "mp3"
        self._key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
        self.cancel = getattr(config, "_cancel_event", None) or Event()
        self._session = None
        super().__init__(config)

    def validate_config(self):
        model = self.config.model_name
        if model in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._-]+", model):
            raise ValueError("Invalid Gemini model name")
        if self.config.output_format not in get_gemini_supported_output_formats():
            raise ValueError("Unsupported Gemini output format")
        self._budget = chunk_budget(self.config.language, self.config.instructions)
        if self._budget <= 0:
            raise ValueError("Gemini instructions exceed the chunk budget")
        if self.config.voice_name not in VOICES:
            logger.warning("Unrecognized Gemini voice. Trying it as supplied.")
        if not self.config.preview and not self._key:
            raise ValueError("Set GOOGLE_API_KEY or GEMINI_API_KEY for Gemini TTS")

    @property
    def session(self):
        if self._session is None:
            self._session = requests.Session()
        return self._session

    def close(self):
        if self._session is not None:
            self._session.close()
            self._session = None

    def get_break_string(self):
        return "   "

    def get_output_file_extension(self):
        return self.config.output_format

    def get_cost_estimate(self, total_chars):
        return CostEstimate("unknown", note="Gemini TTS pricing depends on audio token output; check current Google AI pricing.")

    def estimate_cost(self, total_chars):
        return None

    def _body(self, text):
        part = {"text": text}
        if self.config.instructions:
            part["speechMetadata"] = {"style": self.config.instructions}
        return {
            "contents": [{"role": "user", "parts": [part]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.config.voice_name}}},
            },
        }

    def _request(self, text, deadline):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.config.model_name}:generateContent"
        for retry in range(MAX_RETRIES + 1):
            audio_io.check_cancelled(self.cancel)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Gemini chunk time budget exhausted")
            header = None
            try:
                with self.session.post(
                    url, json=self._body(text), headers={"x-goog-api-key": self._key},
                    timeout=(min(10, remaining), min(120, remaining)), allow_redirects=False, stream=True,
                ) as response:
                    audio_io.check_cancelled(self.cancel)
                    status = response.status_code
                    if status == 200:
                        body = bytearray()
                        for block in response.iter_content(65536):
                            audio_io.check_cancelled(self.cancel)
                            if time.monotonic() >= deadline:
                                raise TimeoutError("Gemini chunk time budget exhausted")
                            if len(body) + len(block) > 64 * 1024 * 1024:
                                raise ValueError("Gemini audio response exceeds 64 MiB")
                            body.extend(block)
                        return json.loads(body)
                    if status not in (408, 429, 500, 502, 503, 504) or retry == MAX_RETRIES:
                        raise ProviderHTTPError(status)
                    header = response.headers.get("Retry-After")
                    code = synthesis_diagnostic(ProviderHTTPError(status))["code"]
            except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as exc:
                audio_io.check_cancelled(self.cancel)
                if retry == MAX_RETRIES:
                    raise
                code = synthesis_diagnostic(exc)["code"]
            delay = _retry_delay(retry, header)
            if delay > 60 or delay >= deadline - time.monotonic():
                if code == "rate_limited":
                    raise ProviderHTTPError(429)
                raise TimeoutError("Gemini retry exceeds time budget")
            progress.warning("Gemini retry=%d/%d wait=%gs code=%s. A repeated request may incur charges.",
                             retry + 1, MAX_RETRIES, delay, code)
            with stage("retry"):
                if self.cancel.wait(delay):
                    raise InterruptedError("Conversion cancelled")

    def _synthesize(self, text, chapter, deadline, depth=0):
        try:
            payload = self._request(text, deadline)
            audio_io.check_cancelled(self.cancel)
            with tempfile.TemporaryFile() as attempt:
                _write_candidate(payload, self.config.model_name, attempt)
                attempt.seek(0)
                shutil.copyfileobj(attempt, chapter)
            report_chapter_progress(len(text.replace(BREAK_MARKER, "")))
        except _Truncated:
            if depth >= MAX_DEPTH or len(text) < 2:
                raise ValueError("Gemini MAX_TOKENS after splitting text") from None
            middle = len(text) // 2
            progress.warning("Gemini MAX_TOKENS splitting chars=%d depth=%d. Additional requests may incur charges.",
                             len(text), depth + 1)
            for half in (text[:middle], text[middle:]):
                if half.strip():
                    self._synthesize(half, chapter, deadline, depth + 1)

    @with_chapter
    def text_to_speech(self, text, output_file, audio_tags):
        audio_io.check_cancelled(self.cancel)
        language = self.config.language or "en-US"
        chunks = split_text(punctuate_paragraphs(text, language), self._budget, language)
        if not chunks:
            raise ValueError("Empty Gemini input")
        progress.debug("Gemini split chunks=%d max_chars=%d", len(chunks), self._budget)
        with tempfile.TemporaryDirectory() as directory:
            pcm = Path(directory) / "chapter.pcm"
            with pcm.open("wb") as chapter:
                for i, chunk in enumerate(chunks, 1):
                    progress.info("Gemini chunk=%d/%d chars=%d", i, len(chunks), len(chunk))
                    self._synthesize(chunk, chapter, time.monotonic() + CHUNK_TIMEOUT)
            audio_io.check_cancelled(self.cancel)
            with audio_io.stage_atomic_output(output_file) as staged:
                audio_io.export_pcm_file_to_audio(str(pcm), str(staged), self.config.output_format,
                                                  cancel_event=self.cancel)
                audio_io.check_cancelled(self.cancel)
                set_audio_tags(str(staged), audio_tags)
                audio_io.check_cancelled(self.cancel)
