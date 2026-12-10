"""Package chapter audio and book metadata into a single M4B file."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional, Sequence


def escape_ffmetadata(value: str) -> str:
    """Escape a value for FFmpeg's FFMETADATA1 format."""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    return value.translate({ord(char): "\\" + char for char in "\\=;#\n"})


def probe_audio_duration_ms(file_path: str) -> int:
    """Read a chapter file's container duration in milliseconds."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(file_path)],
        capture_output=True, text=True, check=True,
    )
    return max(1, int(round(float(result.stdout) * 1000)))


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


def package_m4b(
    chapters: Sequence[tuple[int, str, str]],
    output_path: str,
    book_title: str,
    book_author: str,
    cover_path: Optional[str] = None,
) -> str:
    """Package chapters in index order and publish the M4B atomically."""
    if not chapters:
        raise ValueError("At least one chapter is required to package an M4B.")
    ordered_chapters = sorted(chapters, key=lambda chapter: chapter[0])
    sources = [(title, Path(path).absolute()) for _, title, path in ordered_chapters]
    for _, path in sources:
        if not path.is_file():
            raise FileNotFoundError(f"Chapter audio file not found: {path}")

    concat_list = build_concat_list([str(path) for _, path in sources])
    durations = [(title, probe_audio_duration_ms(str(path))) for title, path in sources]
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
    metadata = build_ffmetadata(durations, title, author)
    cover = Path(cover_path).absolute() if cover_path else None
    has_cover = cover is not None and cover.suffix.lower() in {".jpg", ".jpeg", ".png"} and cover.is_file()

    with TemporaryDirectory(dir=Path(output_path).parent) as staging_dir:
        staging_path = Path(staging_dir).absolute()
        concat_path = staging_path / "concat.txt"
        metadata_path = staging_path / "metadata.txt"
        staged_m4b = staging_path / "audiobook.m4b"
        concat_path.write_text(concat_list, encoding="utf-8", newline="\n")
        metadata_path.write_text(metadata, encoding="utf-8", newline="\n")

        command = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                   "-i", str(concat_path), "-i", str(metadata_path)]
        if has_cover:
            image_format = "png_pipe" if cover.suffix.lower() == ".png" else "jpeg_pipe"
            command.extend(["-f", image_format, "-i", str(cover)])
        command.extend(["-map", "0:a"])
        if has_cover:
            command.extend(["-map", "2:v"])
        command.extend(["-map_metadata", "1", "-map_chapters", "1", "-c:a", "aac", "-b:a", "64k"])
        if has_cover:
            command.extend(["-c:v", "copy", "-disposition:v:0", "attached_pic"])
        command.extend(metadata_options)
        command.extend(["-movflags", "+faststart", "-f", "mp4", str(staged_m4b)])
        subprocess.run(command, check=True)
        os.replace(staged_m4b, output_path)
    return str(output_path)
