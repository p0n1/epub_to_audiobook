"""Package chapter audio and book metadata into a single M4B file."""

import logging
import subprocess
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path
from threading import Event
from time import monotonic

from audiobook_generator.config.general_config import normalize_m4b_bitrate
from audiobook_generator.core import audio_io
from audiobook_generator.core.audio_io import build_concat_list as build_concat_list
from audiobook_generator.core.synthesis_log import progress, stage

logger = logging.getLogger(__name__)


def escape_ffmetadata(value: str) -> str:
    """Escape a value for FFmpeg's FFMETADATA1 format."""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    return value.translate({ord(char): "\\" + char for char in "\\=;#\n"})


def probe_audio_duration_ms(file_path: str) -> int:
    """Read a chapter file's container duration in milliseconds."""
    duration = audio_io.probe_audio_stream(file_path)["duration_ms"]
    if duration is None:
        raise ValueError(f"Missing audio duration: {file_path}")
    return duration


def build_ffmetadata(
    chapter_durations: Sequence[tuple[str, int | Fraction]], book_title: str, book_author: str,
) -> str:
    """Format book tags and a chapter timeline in milliseconds."""
    title = escape_ffmetadata(book_title)
    lines = [";FFMETADATA1", f"title={title}", f"artist={escape_ffmetadata(book_author)}", f"album={title}"]
    elapsed = 0
    start = 0
    for chapter_title, duration in chapter_durations:
        elapsed += duration
        end = round(elapsed)
        lines.extend(("[CHAPTER]", "TIMEBASE=1/1000", f"START={start}", f"END={end}",
                      f"title={escape_ffmetadata(chapter_title)}"))
        start = end
    return "\n".join(lines) + "\n"


def _prepare_cover(cover_path, directory, cancel_event):
    if not cover_path:
        return None
    cover = Path(cover_path).absolute()
    if not cover.is_file():
        return None
    suffix = cover.suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png"}:
        # Stream copy alone may accept a truncated image with readable dimensions.
        demuxer = "png_pipe" if suffix == ".png" else "jpeg_pipe"
        audio_io.run_ffmpeg(audio_io.FFMPEG + [
            "-max_pixels", "40000000", "-err_detect", "explode", "-f", demuxer, "-i", str(cover),
            "-frames:v", "1", "-abort_on", "empty_output", "-f", "null", "-",
        ], cancel_event, timeout=30)
        return cover
    if suffix not in {".webp", ".gif"}:
        return None

    # Premultiplication composites transparent pixels onto black before dropping alpha.
    jpeg = directory / "cover.jpg"
    command = audio_io.FFMPEG + [
        "-max_pixels", "40000000", "-f", "gif" if suffix == ".gif" else "webp_pipe",
        "-i", str(cover), "-frames:v", "1", "-vf",
        "scale=w='min(4096,iw)':h='min(4096,ih)':force_original_aspect_ratio=decrease,"
        "format=gbrap,premultiply=inplace=1,format=yuvj444p",
        "-abort_on", "empty_output", "-q:v", "2", str(jpeg),
    ]
    try:
        audio_io.run_ffmpeg(command, cancel_event, timeout=30)
        return jpeg
    except subprocess.SubprocessError as error:
        logger.warning("Omitting cover %s: %s", cover, getattr(error, "stderr", None) or error)
        return None


def _check_m4b_size(path: Path) -> None:
    # Our seekable FFmpeg output has explicit top-level box sizes. Decoding
    # alone can miss a truncated mdat when EOF falls between AAC packets.
    end = path.stat().st_size
    has_media = False
    with path.open("rb") as stream:
        while (offset := stream.tell()) < end:
            header = stream.read(8)
            size = int.from_bytes(header[:4], "big")
            header_size = 16 if size == 1 else 8
            if size == 1:
                size = int.from_bytes(stream.read(8), "big")
            if size < header_size or offset + size > end:
                raise ValueError("Invalid or truncated M4B box")
            if header[4:] == b"mdat" and size > header_size:
                has_media = True
            stream.seek(offset + size)
    if not has_media:
        raise ValueError("M4B has no media data")


def package_m4b(
    chapters: Sequence[tuple[int, str, str]],
    output_path: str,
    book_title: str,
    book_author: str,
    cover_path: str | None = None,
    cancel_event: Event | None = None,
    bitrate: str = "64k",
) -> str | None:
    """Package chapters in index order and publish atomically, or return None if cancelled."""
    try:
        audio_io.check_cancelled(cancel_event)
        if not chapters:
            raise ValueError("At least one chapter is required to package an M4B.")
        bitrate = normalize_m4b_bitrate(bitrate)
        started = monotonic()
        progress.info("FFmpeg packaging M4B chapters=%d", len(chapters))
        with audio_io.stage_atomic_output(output_path) as staged:
            _encode_book(chapters, staged, book_title, book_author, cover_path, cancel_event, bitrate)
            with stage("validation"):
                audio_io.validate_playable_audio(staged, cancel_event)
            progress.info("M4B audio validated")
            _check_m4b_size(staged)
            audio_io.check_cancelled(cancel_event)
    except InterruptedError:
        if cancel_event is not None and cancel_event.is_set():
            return None
        raise
    except subprocess.CalledProcessError as error:
        logger.error("FFmpeg failed: %s", error.stderr)
        raise
    progress.info("M4B packaged chapters=%d elapsed=%.3fs", len(chapters), monotonic() - started)
    return str(output_path)


def _encode_book(chapters, staged, book_title, book_author, cover_path, cancel_event, bitrate):
    sources = []
    names = []
    parameters = set()
    for _, name, source in sorted(chapters, key=lambda chapter: chapter[0]):
        path = Path(source).absolute()
        if not path.is_file():
            raise FileNotFoundError(f"Chapter audio file not found: {path}")
        stream = audio_io.probe_audio_stream(path, cancel_event)
        parameters.add((int(stream["sample_rate"]), stream["channels"]))
        sources.append((path, stream))
        names.append(name)

    rate, channels = parameters.pop() if len(parameters) == 1 else (44100, 2)
    pcm = staged.parent / "book.pcm"
    frames = audio_io.decode_chapters(sources, pcm, rate, channels, cancel_event)
    durations = [(name, Fraction(count * 1000, rate)) for name, count in zip(names, frames, strict=True)]
    metadata_options = []

    def metadata_value(value: str, *keys: str, specifier: str = "") -> str:
        # FFmpeg treats even an escaped trailing backslash as line continuation.
        # Pass these values directly so the following FFMETADATA record survives.
        if value.endswith("\\"):
            value = value.replace("\r\n", "\n").replace("\r", "\n")
            for key in keys:
                metadata_options.extend([f"-metadata{specifier}", f"{key}={value}"])
            return ""
        return value

    title = metadata_value(book_title, "title", "album")
    author = metadata_value(book_author, "artist")
    durations = [
        (metadata_value(name, "title", specifier=f":c:{idx}"), ms)
        for idx, (name, ms) in enumerate(durations)
    ]
    metadata_path = staged.parent / "metadata.txt"
    metadata_path.write_text(build_ffmetadata(durations, title, author), encoding="utf-8", newline="\n")
    cover = _prepare_cover(cover_path, staged.parent, cancel_event)
    command = audio_io.FFMPEG + audio_io.pcm_input(pcm, rate, channels)
    command.extend(["-f", "ffmetadata", "-i", str(metadata_path)])
    if cover:
        image_format = "png_pipe" if cover.suffix.lower() == ".png" else "jpeg_pipe"
        command.extend(["-f", image_format, "-i", str(cover)])
    command.extend(["-map", "0:a:0", "-map_metadata", "1", "-map_chapters", "1",
                    "-c:a", "aac", "-b:a", bitrate])
    if cover:
        command.extend(["-map", "2:v", "-c:v", "copy", "-disposition:v:0", "attached_pic",
                        "-abort_on", "empty_output_stream"])
    command.extend(metadata_options)
    command.extend(["-movflags", "+faststart", "-f", "mp4", str(staged)])
    audio_io.run_ffmpeg(command, cancel_event)
