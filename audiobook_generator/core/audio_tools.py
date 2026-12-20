"""Local audio tool checks for diagnostics and planned conversions."""

import subprocess
from pathlib import Path

from audiobook_generator.core.audio_io import (
    AUDIO_PROBE_ENTRIES,
    HEADERLESS_FORMATS,
    RAW_FORMATS,
    check_cancelled,
)

TOOLS = ("ffmpeg", "ffprobe")
INSTALL_HINT = "Install FFmpeg (including ffprobe) and add its bin directory to PATH."
FFPROBE_HINT = "If ffprobe is already installed, use an FFmpeg build with packet_side_data support."


class AudioToolsUnavailable(RuntimeError):
    pass


def available(tool: str) -> bool:
    args = ["-show_entries", AUDIO_PROBE_ENTRIES] if tool == "ffprobe" else []
    try:
        result = subprocess.run(
            [tool, *args, "-version"], timeout=5, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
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
        raise AudioToolsUnavailable(f"ffprobe unavailable or incompatible. {INSTALL_HINT} {FFPROBE_HINT}")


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
