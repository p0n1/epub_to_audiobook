"""Package chapter audio and book metadata into a single M4B file."""

import json
import logging
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Event
from typing import Optional, Sequence


logger = logging.getLogger(__name__)


def escape_ffmetadata(value: str) -> str:
    """Escape a value for FFmpeg's FFMETADATA1 format."""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    return value.translate({ord(char): "\\" + char for char in "\\=;#\n"})


def probe_audio_duration_ms(file_path: str) -> int:
    """Read a chapter file's container duration in milliseconds."""
    duration, *_ = _probe_audio_stream(file_path)
    return duration


def _probe_audio_stream(file_path: str) -> tuple[int, str, str, str]:
    """Read the duration and concat parameters of the first audio stream."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "format=duration:stream=codec_name,sample_rate,channels",
         "-of", "json", "-i", str(Path(file_path).absolute())],
        capture_output=True, text=True, check=True, timeout=60,
    )
    info = json.loads(result.stdout)
    duration = max(1, int(round(float(info["format"]["duration"]) * 1000)))
    stream = next(iter(info.get("streams", [])), {})
    return duration, stream.get("codec_name", ""), stream.get("sample_rate", ""), str(stream.get("channels", ""))


def build_ffmetadata(
    chapter_durations: Sequence[tuple[str, int]], book_title: str, book_author: str,
) -> str:
    """Format book tags and a chapter timeline in milliseconds."""
    title = escape_ffmetadata(book_title)
    lines = [";FFMETADATA1", f"title={title}", f"artist={escape_ffmetadata(book_author)}", f"album={title}"]
    start = 0
    for chapter_title, duration in chapter_durations:
        end = start + duration
        lines.extend(("[CHAPTER]", "TIMEBASE=1/1000", f"START={start}", f"END={end}",
                      f"title={escape_ffmetadata(chapter_title)}"))
        start = end
    return "\n".join(lines) + "\n"


def build_concat_list(file_paths: Sequence[str]) -> str:
    """Quote absolute paths for FFmpeg's line-based concat demuxer."""
    lines = []
    for file_path in file_paths:
        path = Path(file_path).absolute().as_posix()
        if "\n" in path or "\r" in path:
            raise ValueError(f"FFmpeg concat cannot use a path containing a line break: {path!r}")
        escaped = path.replace("'", "'\\''")
        lines.append(f"file '{escaped}'\n")
    return "".join(lines)


def _run_ffmpeg(command: list[str], cancel_event: Optional[Event]) -> bool:
    """Run FFmpeg, returning False if cancelled."""
    if cancel_event is not None and cancel_event.is_set():
        return False
    # FFmpeg can keep writing while we wait for it or poll for cancellation.
    with TemporaryFile() as stderr_file, subprocess.Popen(command, stderr=stderr_file) as process:
        try:
            while cancel_event is None or not cancel_event.is_set():
                try:
                    returncode = process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
                if cancel_event is not None and cancel_event.is_set():
                    return False
                if returncode:
                    stderr_file.seek(0)
                    stderr = stderr_file.read().decode("utf-8", errors="replace")
                    logger.error("FFmpeg exited with code %s: %s", returncode, stderr.strip())
                    raise subprocess.CalledProcessError(returncode, command, stderr=stderr)
                return True
            return False
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def package_m4b(
    chapters: Sequence[tuple[int, str, str]],
    output_path: str,
    book_title: str,
    book_author: str,
    cover_path: Optional[str] = None,
    cancel_event: Optional[Event] = None,
) -> Optional[str]:
    """Package chapters in index order and publish atomically, or return None if cancelled."""
    def cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    if cancelled():
        return None
    if not chapters:
        raise ValueError("At least one chapter is required to package an M4B.")
    files = []
    durations = []
    stream_parameters = set()
    for _, chapter_title, source in sorted(chapters, key=lambda chapter: chapter[0]):
        if cancelled():
            return None
        path = Path(source).absolute()
        if not path.is_file():
            raise FileNotFoundError(f"Chapter audio file not found: {path}")
        duration, codec, rate, channels = _probe_audio_stream(str(path))
        files.append(str(path))
        durations.append((chapter_title, duration))
        stream_parameters.add((codec, rate, channels))
    homogeneous = len(stream_parameters) == 1 and all(next(iter(stream_parameters)))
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
    cover = Path(cover_path).absolute() if cover_path else None
    has_cover = cover is not None and cover.suffix.lower() in {".jpg", ".jpeg", ".png"} and cover.is_file()
    ffmpeg = ["ffmpeg", "-nostdin", "-y", "-xerror", "-v", "error"]

    with TemporaryDirectory(dir=Path(output_path).parent) as staging_dir:
        staging_path = Path(staging_dir).absolute()
        concat_path = staging_path / "concat.txt"
        metadata_path = staging_path / "metadata.txt"
        staged_m4b = staging_path / "audiobook.m4b"
        if not homogeneous:
            for idx, source in enumerate(files):
                if cancelled():
                    return None
                normalized = str(staging_path / f"norm_{idx:04d}.flac")
                command = ffmpeg + ["-i", source, "-map", "0:a:0", "-c:a", "flac",
                                    "-sample_fmt", "s16", "-ar", "44100", "-ac", "2", normalized]
                if not _run_ffmpeg(command, cancel_event) or cancelled():
                    return None
                files[idx] = normalized
                # Decoding can remove encoder padding from the container duration.
                chapter_title, _ = durations[idx]
                durations[idx] = (chapter_title, probe_audio_duration_ms(normalized))
        concat_path.write_text(build_concat_list(files), encoding="utf-8", newline="\n")
        metadata = build_ffmetadata(durations, title, author)
        metadata_path.write_text(metadata, encoding="utf-8", newline="\n")

        command = ffmpeg + ["-f", "concat", "-safe", "0", "-i", str(concat_path),
                            "-f", "ffmetadata", "-i", str(metadata_path)]
        if has_cover:
            image_format = "png_pipe" if cover.suffix.lower() == ".png" else "jpeg_pipe"
            command.extend(["-f", image_format, "-i", str(cover)])
        command.extend(["-map", "0:a:0"])
        if has_cover:
            command.extend(["-map", "2:v"])
        command.extend(["-map_metadata", "1", "-map_chapters", "1", "-c:a", "aac", "-b:a", "64k"])
        if has_cover:
            command.extend(["-c:v", "copy", "-disposition:v:0", "attached_pic"])
        command.extend(metadata_options)
        command.extend(["-movflags", "+faststart", "-f", "mp4", str(staged_m4b)])
        if not _run_ffmpeg(command, cancel_event) or cancelled():
            return None
        os.replace(staged_m4b, output_path)
    return str(output_path)
