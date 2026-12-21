"""Local audio tool checks for diagnostics and planned conversions."""

import io
import json
import subprocess
import wave
from pathlib import Path

from audiobook_generator.core.audio_io import (
    HEADERLESS_FORMATS,
    RAW_FORMATS,
    check_cancelled,
    probe_command,
)

TOOLS = ("ffmpeg", "ffprobe")
INSTALL_HINT = "Install FFmpeg (including ffprobe) and add its bin directory to PATH."

_wav = io.BytesIO()
with wave.open(_wav, "wb") as _writer:
    _writer.setnchannels(1)
    _writer.setsampwidth(2)
    _writer.setframerate(8000)
    _writer.writeframes(b"\0\0" * 8)
_PROBE_WAV = _wav.getvalue()


class AudioToolsUnavailable(RuntimeError):
    pass


def available(tool: str) -> bool:
    try:
        if tool == "ffprobe":
            result = subprocess.run(
                probe_command("pipe:0", include_packet_side_data=False), input=_PROBE_WAV,
                timeout=5, shell=False, capture_output=True,
            )
            if result.returncode != 0:
                return False
            if not isinstance(result.stdout, (str, bytes, bytearray)):
                return False
            info = json.loads(result.stdout)
            return bool(info.get("streams"))
        result = subprocess.run(
            [tool, "-version"], timeout=5, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def checked_available(tool, cancel_event):
    check_cancelled(cancel_event)
    ready = available(tool)
    check_cancelled(cancel_event)
    return ready


def require_tools(job, chapters):
    config = job.config
    if config.preview or not job.indices:
        return
    package = config.output_m4b and not job.standalone
    extension = Path(job.expected[str(job.indices[0])]["filename"]).suffix[1:]
    if not package and (len(job.skips) == len(job.indices) or extension in HEADERLESS_FORMATS):
        return
    if not job.ffmpeg_available:
        raise AudioToolsUnavailable(f"ffmpeg unavailable. {INSTALL_HINT}")

    if not package and (config.tts not in ("azure", "openai") or extension in RAW_FORMATS):
        return
    if not checked_available("ffprobe", job.cancel_event) and (package or _needs_merge(job, chapters)):
        raise AudioToolsUnavailable(
            f"ffprobe unavailable or incompatible. {INSTALL_HINT} "
            "A build supporting audio-stream JSON probing is required."
        )


def _needs_merge(job, chapters):
    """Only repeat provider splitting when ffprobe is missing."""
    pending = set(job.indices).difference(job.skips)
    for chapter in chapters:
        if chapter.idx not in pending:
            continue
        check_cancelled(job.cancel_event)
        if job.config.tts == "azure":
            from audiobook_generator.tts_providers import azure_tts_provider

            chunks, _ = azure_tts_provider.synthesis_chunks(chapter.text, job.config.language)
        else:
            from audiobook_generator.tts_providers import openai_tts_provider

            chunks = openai_tts_provider.synthesis_chunks(chapter.text, job.config.language)
        check_cancelled(job.cancel_event)
        if len(chunks) > 1:
            return True
    return False
